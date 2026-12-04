#!/usr/bin/env python3
"""naija-data-saver: a local caching/compression HTTP proxy.

Runs on 127.0.0.1:8899 by default. Point your browser at it and it will:
  - cache GET responses in SQLite (per-URL TTL) so repeat visits cost no data
  - gzip text responses to shrink them before they reach your browser
  - block known ad/tracker domains from a bundled blocklist
  - record bytes saved per domain and show them on a web dashboard

HTTPS traffic is tunnelled with CONNECT (pass-through, never cached or
inspected) so secure sites keep working. See README.md for honest limits.

Python standard library only. No pip dependencies, no API keys.
"""

import gzip
import http.client
import json
import logging
import os
import select
import socket
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent

logger = logging.getLogger("naija-data-saver")

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------


def load_dotenv(path):
    """Tiny .env parser (stdlib only). Existing environment wins."""
    values = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8899
    cache_ttl_seconds: int = 3600
    blocklist_enabled: bool = True
    max_cache_mb: int = 200
    cache_db: str = str(ROOT / "cache.sqlite3")
    blocklist_file: str = str(ROOT / "blocklist.txt")
    web_dir: str = str(ROOT / "web")

    @classmethod
    def from_env(cls, env_file=None):
        env = load_dotenv(env_file or (ROOT / ".env"))

        def get(name, default):
            return os.environ.get(name, env.get(name, default))

        def as_bool(value):
            return str(value).strip().lower() in ("1", "true", "yes", "on")

        return cls(
            host=get("HOST", cls.host),
            port=int(get("PORT", cls.port)),
            cache_ttl_seconds=int(get("CACHE_TTL_SECONDS", cls.cache_ttl_seconds)),
            blocklist_enabled=as_bool(get("BLOCKLIST_ENABLED", "true")),
            max_cache_mb=int(get("MAX_CACHE_MB", cls.max_cache_mb)),
            cache_db=get("CACHE_DB", cls.cache_db),
            blocklist_file=get("BLOCKLIST_FILE", cls.blocklist_file),
            web_dir=get("WEB_DIR", cls.web_dir),
        )


# --------------------------------------------------------------------------
# URL helpers (privacy: query strings are NEVER logged)
# --------------------------------------------------------------------------


def strip_query(url):
    """Return scheme://host/path with query and fragment removed.

    Used for every log line so tokens/secrets in query strings never
    end up in logs. The cache key keeps the full URL (needed for
    correctness), but logs never see the query part.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable-url>"
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}{parts.path or '/'}"
    return parts.path or "/"


def host_of(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


# --------------------------------------------------------------------------
# Blocklist
# --------------------------------------------------------------------------


class Blocklist:
    def __init__(self, path, enabled=True):
        self.enabled = enabled
        self.domains = set()
        if enabled:
            try:
                for line in Path(path).read_text(encoding="utf-8").splitlines():
                    line = line.strip().lower()
                    if line and not line.startswith("#"):
                        self.domains.add(line.lstrip("."))
            except OSError:
                logger.warning("blocklist file not found: %s", path)

    def is_blocked(self, host):
        if not self.enabled or not host:
            return False
        host = host.lower()
        if host in self.domains:
            return True
        # subdomain match: ads.example.com blocked if example.com listed
        parts = host.split(".")
        for i in range(1, len(parts)):
            if ".".join(parts[i:]) in self.domains:
                return True
        return False


# --------------------------------------------------------------------------
# Cache (SQLite)
# --------------------------------------------------------------------------


class Cache:
    def __init__(self, db_path, max_bytes):
        self.db_path = db_path
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cache (
                url TEXT PRIMARY KEY,
                status INTEGER NOT NULL,
                headers TEXT NOT NULL,
                body BLOB NOT NULL,
                stored_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS domain_stats (
                domain TEXT PRIMARY KEY,
                requests INTEGER NOT NULL DEFAULT 0,
                hits INTEGER NOT NULL DEFAULT 0,
                misses INTEGER NOT NULL DEFAULT 0,
                blocked INTEGER NOT NULL DEFAULT 0,
                bytes_served INTEGER NOT NULL DEFAULT 0,
                bytes_saved INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self.conn.commit()

    # -- cache entries -----------------------------------------------------
    def get(self, url):
        with self.lock:
            row = self.conn.execute(
                "SELECT status, headers, body, expires_at FROM cache WHERE url = ?",
                (url,),
            ).fetchone()
        if row is None:
            return None
        status, headers_json, body, expires_at = row
        if time.time() > expires_at:
            self.delete(url)
            return None
        return status, json.loads(headers_json), bytes(body)

    def put(self, url, status, headers, body, ttl_seconds):
        now = time.time()
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO cache VALUES (?, ?, ?, ?, ?, ?)",
                (url, status, json.dumps(headers), body, now, now + ttl_seconds),
            )
            self.conn.commit()
            self._evict_locked()

    def delete(self, url):
        with self.lock:
            self.conn.execute("DELETE FROM cache WHERE url = ?", (url,))
            self.conn.commit()

    def clear(self):
        with self.lock:
            self.conn.execute("DELETE FROM cache")
            self.conn.commit()

    def total_bytes(self):
        with self.lock:
            row = self.conn.execute(
                "SELECT COALESCE(SUM(LENGTH(body)), 0) FROM cache"
            ).fetchone()
        return int(row[0])

    def _evict_locked(self):
        # Caller must hold self.lock.
        while True:
            row = self.conn.execute(
                "SELECT COALESCE(SUM(LENGTH(body)), 0) FROM cache"
            ).fetchone()
            if int(row[0]) <= self.max_bytes:
                return
            oldest = self.conn.execute(
                "SELECT url FROM cache ORDER BY stored_at ASC LIMIT 1"
            ).fetchone()
            if oldest is None:
                return
            self.conn.execute("DELETE FROM cache WHERE url = ?", (oldest[0],))
            self.conn.commit()

    # -- stats --------------------------------------------------------------
    def record(self, domain, *, hit=False, miss=False, blocked=False,
               bytes_served=0, bytes_saved=0):
        if not domain:
            return
        with self.lock:
            self.conn.execute(
                """
                INSERT INTO domain_stats
                    (domain, requests, hits, misses, blocked, bytes_served, bytes_saved)
                VALUES (?, 1, ?, ?, ?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    requests = requests + 1,
                    hits = hits + excluded.hits,
                    misses = misses + excluded.misses,
                    blocked = blocked + excluded.blocked,
                    bytes_served = bytes_served + excluded.bytes_served,
                    bytes_saved = bytes_saved + excluded.bytes_saved
                """,
                (domain, 1 if hit else 0, 1 if miss else 0,
                 1 if blocked else 0, bytes_served, bytes_saved),
            )
            self.conn.commit()

    def stats(self):
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT domain, requests, hits, misses, blocked,
                       bytes_served, bytes_saved
                FROM domain_stats ORDER BY bytes_saved DESC, domain ASC
                """
            ).fetchall()
            cache_row = self.conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(body)), 0) FROM cache"
            ).fetchone()
        domains = [
            {
                "domain": r[0],
                "requests": r[1],
                "hits": r[2],
                "misses": r[3],
                "blocked": r[4],
                "bytes_served": r[5],
                "bytes_saved": r[6],
            }
            for r in rows
        ]
        total_hits = sum(d["hits"] for d in domains)
        total_misses = sum(d["misses"] for d in domains)
        total_saved = sum(d["bytes_saved"] for d in domains)
        total_served = sum(d["bytes_served"] for d in domains)
        total_blocked = sum(d["blocked"] for d in domains)
        cacheable = total_hits + total_misses
        return {
            "total_saved_bytes": total_saved,
            "total_saved_mb": round(total_saved / (1024 * 1024), 4),
            "total_served_bytes": total_served,
            "total_blocked_requests": total_blocked,
            "cache_hits": total_hits,
            "cache_misses": total_misses,
            "cache_hit_rate": round(total_hits / cacheable, 4) if cacheable else 0.0,
            "cache_entries": int(cache_row[0]),
            "cache_bytes": int(cache_row[1]),
            "domains": domains,
        }

    def close(self):
        with self.lock:
            self.conn.close()


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

TEXT_TYPES = (
    "text/",
    "application/json",
    "application/javascript",
    "application/x-javascript",
    "application/xml",
    "application/xhtml+xml",
    "image/svg+xml",
)

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-connection", "te", "trailer",
    "transfer-encoding", "upgrade", "proxy-authorization", "proxy-authenticate",
}


def is_text_type(content_type):
    ct = (content_type or "").split(";")[0].strip().lower()
    return any(ct.startswith(prefix) for prefix in TEXT_TYPES)


def parse_max_age(cache_control):
    if not cache_control:
        return None
    for part in cache_control.split(","):
        part = part.strip().lower()
        if part.startswith("max-age="):
            try:
                return int(part.split("=", 1)[1])
            except ValueError:
                return None
    return None


def cache_control_has(cache_control, directive):
    if not cache_control:
        return False
    return directive in [p.strip().lower().split("=")[0]
                         for p in cache_control.split(",")]


# --------------------------------------------------------------------------
# Proxy handler
# --------------------------------------------------------------------------


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "naija-data-saver/1.0"

    # -- plumbing -----------------------------------------------------------
    @property
    def cfg(self):
        return self.server.cfg

    @property
    def cache(self):
        return self.server.cache

    @property
    def blocklist(self):
        return self.server.blocklist

    def log_message(self, fmt, *args):
        # Route through our logger. The default access log includes the raw
        # request line, which can contain query strings (tokens, secrets) —
        # strip the query part before anything reaches the log.
        msg = fmt % args
        if self.path:
            msg = msg.replace(self.path, strip_query(self.path))
        logger.debug("%s - %s", self.client_address[0], msg)

    def _send(self, status, body, headers=None, content_type="text/plain; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        sent = set()
        for name, value in (headers or {}).items():
            if name.lower() in HOP_BY_HOP or name.lower() == "content-length":
                continue
            self.send_header(name, value)
            sent.add(name.lower())
        if "content-type" not in sent:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD":
            self.wfile.write(body)
        return len(body)

    def _send_json(self, status, payload):
        return self._send(status, json.dumps(payload),
                          content_type="application/json")

    # -- routing --------------------------------------------------------------
    def do_GET(self):
        if self.path.startswith("http://") or self.path.startswith("https://"):
            self._proxy_request()
        else:
            self._local_request()

    def do_HEAD(self):
        if self.path.startswith("http://") or self.path.startswith("https://"):
            self._proxy_request()
        else:
            self._send(405, "Method not allowed")

    def do_POST(self):
        if self.path.startswith("http://") or self.path.startswith("https://"):
            self._proxy_request()
        else:
            self._local_request()

    def do_PUT(self):
        self._proxy_or_405()

    def do_DELETE(self):
        self._proxy_or_405()

    def do_PATCH(self):
        self._proxy_or_405()

    def _proxy_or_405(self):
        if self.path.startswith("http://") or self.path.startswith("https://"):
            self._proxy_request()
        else:
            self._send(405, "Method not allowed")

    def do_CONNECT(self):
        self._connect_tunnel()

    # -- local API + dashboard --------------------------------------------------
    def _local_request(self):
        path = urlsplit(self.path).path
        if self.command == "GET" and path == "/healthz":
            self._send_json(200, {"status": "ok", "service": "naija-data-saver"})
        elif self.command == "GET" and path == "/stats":
            self._send_json(200, self.cache.stats())
        elif self.command == "POST" and path == "/cache/clear":
            self.cache.clear()
            logger.info("cache cleared via API")
            self._send_json(200, {"cleared": True})
        elif self.command == "GET" and path in ("/", "/index.html"):
            index = Path(self.cfg.web_dir) / "index.html"
            try:
                html = index.read_bytes()
            except OSError:
                self._send(404, "Dashboard not found")
                return
            self._send(200, html, content_type="text/html; charset=utf-8")
        else:
            self._send_json(404, {"error": "not found"})

    # -- proxying ---------------------------------------------------------------
    def _proxy_request(self):
        url = self.path
        domain = host_of(url)
        safe_url = strip_query(url)

        if self.blocklist.is_blocked(domain):
            logger.info("BLOCKED %s %s", self.command, safe_url)
            self.cache.record(domain, blocked=True)
            self._send(403, "Blocked by naija-data-saver blocklist")
            return

        # Read request body (for POST/PUT/etc.)
        body = b""
        length = self.headers.get("Content-Length")
        if length:
            try:
                body = self.rfile.read(int(length))
            except (ValueError, OSError):
                body = b""

        cacheable = (
            self.command == "GET"
            and "authorization" not in self.headers
            and not cache_control_has(self.headers.get("Cache-Control"), "no-store")
            and not cache_control_has(self.headers.get("Cache-Control"), "no-cache")
        )

        if cacheable:
            cached = self.cache.get(url)
            if cached is not None:
                status, headers, cached_body = cached
                served, saved = self._serve_body(headers, cached_body, from_cache=True)
                logger.info("HIT %s %s (%d bytes served, %d saved)",
                            self.command, safe_url, served, saved)
                self.cache.record(domain, hit=True,
                                  bytes_served=served, bytes_saved=saved)
                return

        # Fetch from origin
        try:
            status, headers, resp_body = self._fetch(url, body)
        except Exception as exc:  # noqa: BLE001 - report as 502, keep serving
            logger.warning("FETCH FAILED %s %s: %s", self.command, safe_url, exc)
            self._send(502, f"Bad gateway: could not fetch origin ({exc})")
            return

        headers_l = {k.lower(): v for k, v in headers.items()}
        stored = False
        if cacheable and status == 200:
            resp_cc = headers_l.get("cache-control", "")
            if (
                "set-cookie" not in headers_l
                and not cache_control_has(resp_cc, "no-store")
                and not cache_control_has(resp_cc, "no-cache")
                and not cache_control_has(resp_cc, "private")
            ):
                ttl = parse_max_age(resp_cc)
                if ttl is None:
                    ttl = self.cfg.cache_ttl_seconds
                if ttl > 0:
                    self.cache.put(url, status, headers, resp_body, ttl)
                    stored = True

        served, saved = self._serve_body(headers, resp_body, from_cache=False)
        logger.info("MISS %s %s -> %d (%d bytes served, %d saved%s)",
                    self.command, safe_url, status, served, saved,
                    ", stored" if stored else "")
        if self.command == "GET":
            self.cache.record(domain, miss=True,
                              bytes_served=served, bytes_saved=saved)
        else:
            self.cache.record(domain, bytes_served=served, bytes_saved=saved)

    def _serve_body(self, headers, body, from_cache):
        """Send a response body, gzipping text when the client accepts it.

        Returns (bytes_served, bytes_saved). Saved bytes =
          - cache hit: the full body size we did not re-download
          - plus gzip saving (original - compressed) whenever gzip applies
        """
        headers = dict(headers)
        headers_l = {k.lower(): v for k, v in headers.items()}
        accept_gzip = "gzip" in (self.headers.get("Accept-Encoding") or "")
        already_encoded = "content-encoding" in headers_l
        saved = len(body) if from_cache else 0

        out_body = body
        if (
            accept_gzip
            and not already_encoded
            and is_text_type(headers_l.get("content-type"))
            and len(body) > 0
        ):
            out_body = gzip.compress(body)
            if len(out_body) < len(body):
                saved += len(body) - len(out_body)
                headers["Content-Encoding"] = "gzip"
            else:
                out_body = body  # gzip did not help; send plain

        status = 200
        # Preserve original status when caller stored it in headers dict.
        status = int(headers.pop("__status__", status)) if "__status__" in headers else status
        served = self._send(status, out_body, headers=headers)
        return served, saved

    def _fetch(self, url, body):
        parts = urlsplit(url)
        host = parts.hostname
        if not host:
            raise ValueError("URL has no host")
        port = parts.port
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query

        headers = {}
        for name, value in self.headers.items():
            if name.lower() in HOP_BY_HOP or name.lower() == "host":
                continue
            headers[name] = value
        headers["Host"] = parts.netloc
        headers["Connection"] = "close"
        # Ask origin for identity so we can cache/gzip ourselves.
        headers["Accept-Encoding"] = "identity"

        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(host, port or 443, timeout=30)
        else:
            conn = http.client.HTTPConnection(host, port or 80, timeout=30)
        try:
            conn.request(self.command, path, body=body if body else None,
                         headers=headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            resp_headers = {k: v for k, v in resp.getheaders()}
            resp_headers["__status__"] = resp.status
            return resp.status, resp_headers, resp_body
        finally:
            conn.close()

    # -- CONNECT tunnel (HTTPS pass-through, never cached) ----------------------
    def _connect_tunnel(self):
        target = self.path  # host:port
        host, _, port_str = target.rpartition(":")
        host = host.strip("[]")
        try:
            port = int(port_str)
        except ValueError:
            self._send(400, "Bad CONNECT target")
            return

        if self.blocklist.is_blocked(host):
            logger.info("BLOCKED CONNECT %s", host)
            self.cache.record(host.lower(), blocked=True)
            self._send(403, "Blocked by naija-data-saver blocklist")
            return

        try:
            upstream = socket.create_connection((host, port), timeout=30)
        except OSError as exc:
            logger.warning("CONNECT FAILED %s: %s", host, exc)
            self._send(502, f"Bad gateway: could not connect to {host}")
            return

        logger.info("TUNNEL %s (pass-through, not cached)", host)
        self.send_response(200, "Connection Established")
        self.send_header("Connection", "close")
        self.end_headers()

        client = self.connection
        sockets = [client, upstream]
        try:
            while True:
                readable, _, exceptional = select.select(sockets, [], sockets, 60)
                if exceptional or not readable:
                    break
                for sock in readable:
                    data = sock.recv(65536)
                    if not data:
                        return
                    other = upstream if sock is client else client
                    other.sendall(data)
        except OSError:
            pass
        finally:
            self.close_connection = True
            try:
                upstream.close()
            except OSError:
                pass


# --------------------------------------------------------------------------
# Server bootstrap
# --------------------------------------------------------------------------


def create_server(cfg):
    blocklist = Blocklist(cfg.blocklist_file, enabled=cfg.blocklist_enabled)
    cache = Cache(cfg.cache_db, max_bytes=cfg.max_cache_mb * 1024 * 1024)
    server = ThreadingHTTPServer((cfg.host, cfg.port), ProxyHandler)
    server.cfg = cfg
    server.cache = cache
    server.blocklist = blocklist
    server.daemon_threads = True
    return server


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    cfg = Config.from_env()
    server = create_server(cfg)
    logger.info("naija-data-saver listening on http://%s:%d", cfg.host, cfg.port)
    logger.info("dashboard: http://%s:%d/  (point your browser proxy here too)",
                cfg.host, cfg.port)
    logger.info("blocklist: %s (%d domains), cache TTL %ds, max cache %d MB",
                "on" if cfg.blocklist_enabled else "off",
                len(server.blocklist.domains), cfg.cache_ttl_seconds,
                cfg.max_cache_mb)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("shutting down")
    finally:
        server.shutdown()
        server.cache.close()


if __name__ == "__main__":
    main()
