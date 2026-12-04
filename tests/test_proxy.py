"""Tests for naija-data-saver.

Everything runs locally: a throwaway origin server and the proxy both
bind ephemeral ports on 127.0.0.1. No external network access needed.

Run from the repo root:  python3 -m unittest discover -s tests -v
"""

import gzip
import http.client
import json
import logging
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server as nds  # noqa: E402

TEXT_BODY = ("Hello from the test origin. " * 40).encode("utf-8")  # ~1120 bytes


class OriginHandler(BaseHTTPRequestHandler):
    """Tiny origin server. Counts hits per path."""

    protocol_version = "HTTP/1.1"
    hits = {}

    def log_message(self, *args):  # keep test output clean
        pass

    def _count(self, path):
        OriginHandler.hits[path] = OriginHandler.hits.get(path, 0) + 1

    def _send(self, body, content_type="text/plain", extra=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        self._count(path)
        if path == "/page":
            self._send(TEXT_BODY)
        elif path == "/nostore":
            self._send(b"do not store me", extra={"Cache-Control": "no-store"})
        elif path == "/cookie":
            self._send(b"cookie page", extra={"Set-Cookie": "session=abc; Path=/"})
        elif path == "/hello":
            self._send(b"hello through tunnel")
        else:
            self._send(b"not found", content_type="text/plain")


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record.getMessage())


class ProxyTestCase(unittest.TestCase):
    def setUp(self):
        OriginHandler.hits = {}
        self.origin = ThreadingHTTPServer(("127.0.0.1", 0), OriginHandler)
        self.origin.daemon_threads = True
        self.origin_port = self.origin.server_address[1]
        threading.Thread(target=self.origin.serve_forever, daemon=True).start()

        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        blocklist = tmp / "blocklist.txt"
        blocklist.write_text("doubleclick.net\ntracker.example\n", encoding="utf-8")

        cfg = nds.Config(
            host="127.0.0.1",
            port=0,
            cache_ttl_seconds=3600,
            blocklist_enabled=True,
            max_cache_mb=10,
            cache_db=str(tmp / "cache.sqlite3"),
            blocklist_file=str(blocklist),
            web_dir=str(Path(__file__).resolve().parent.parent / "web"),
        )
        self.proxy = nds.create_server(cfg)
        self.proxy_port = self.proxy.server_address[1]
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()

        # Capture proxy logs for the query-string test.
        self.log_capture = LogCapture()
        self.log_capture.setLevel(logging.DEBUG)
        self.logger = logging.getLogger("naija-data-saver")
        self.logger.addHandler(self.log_capture)
        self.logger.setLevel(logging.DEBUG)

    def tearDown(self):
        self.logger.removeHandler(self.log_capture)
        self.proxy.shutdown()
        self.proxy.server_close()
        self.proxy.cache.close()
        self.origin.shutdown()
        self.origin.server_close()
        self.tmp.cleanup()

    # -- helpers -------------------------------------------------------------
    def origin_url(self, path):
        return f"http://127.0.0.1:{self.origin_port}{path}"

    def via_proxy(self, url, headers=None, method="GET", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.proxy_port, timeout=10)
        try:
            conn.request(method, url, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def local(self, path, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", self.proxy_port, timeout=10)
        try:
            conn.request(method, path)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    # -- tests -----------------------------------------------------------------
    def test_healthz(self):
        status, body = self.local("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_dashboard_served(self):
        status, body = self.local("/")
        self.assertEqual(status, 200)
        self.assertIn(b"naija-data-saver", body)

    def test_cache_hit_serves_without_network(self):
        url = self.origin_url("/page")
        status, _, body1 = self.via_proxy(url)
        self.assertEqual(status, 200)
        self.assertEqual(body1, TEXT_BODY)
        self.assertEqual(OriginHandler.hits.get("/page"), 1)

        # Kill the origin: a second fetch must come from cache alone.
        self.origin.shutdown()
        status, _, body2 = self.via_proxy(url)
        self.assertEqual(status, 200)
        self.assertEqual(body2, TEXT_BODY)
        self.assertEqual(OriginHandler.hits.get("/page"), 1)

    def test_gzip_applied_to_text(self):
        url = self.origin_url("/page")
        status, headers, body = self.via_proxy(
            url, headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        headers_l = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(headers_l.get("content-encoding"), "gzip")
        self.assertLess(len(body), len(TEXT_BODY))
        self.assertEqual(gzip.decompress(body), TEXT_BODY)

    def test_blocklist_domain_refused(self):
        status, _, _ = self.via_proxy("http://doubleclick.net/ads.js")
        self.assertEqual(status, 403)
        # Subdomains of a listed domain are refused too.
        status, _, _ = self.via_proxy("http://ads.doubleclick.net/banner")
        self.assertEqual(status, 403)
        # And via CONNECT.
        status, _, _ = self.via_proxy("http://tracker.example/pixel.gif")
        self.assertEqual(status, 403)

    def test_stats_maths(self):
        url = self.origin_url("/page")
        # No Accept-Encoding -> no gzip, so the maths is exact.
        self.via_proxy(url)  # miss: served len(TEXT_BODY), saved 0
        self.via_proxy(url)  # hit: served len(TEXT_BODY), saved len(TEXT_BODY)

        status, body = self.local("/stats")
        self.assertEqual(status, 200)
        stats = json.loads(body)
        self.assertEqual(stats["cache_hits"], 1)
        self.assertEqual(stats["cache_misses"], 1)
        self.assertEqual(stats["cache_hit_rate"], 0.5)
        self.assertEqual(stats["total_saved_bytes"], len(TEXT_BODY))
        self.assertEqual(stats["total_served_bytes"], 2 * len(TEXT_BODY))
        self.assertEqual(stats["cache_entries"], 1)

        domain = stats["domains"][0]
        self.assertEqual(domain["domain"], "127.0.0.1")
        self.assertEqual(domain["requests"], 2)
        self.assertEqual(domain["hits"], 1)
        self.assertEqual(domain["bytes_saved"], len(TEXT_BODY))

    def test_no_store_respected(self):
        url = self.origin_url("/nostore")
        self.via_proxy(url)
        self.via_proxy(url)
        self.assertEqual(OriginHandler.hits.get("/nostore"), 2)

    def test_set_cookie_never_cached(self):
        url = self.origin_url("/cookie")
        self.via_proxy(url)
        self.via_proxy(url)
        self.assertEqual(OriginHandler.hits.get("/cookie"), 2)

    def test_authorization_never_cached(self):
        url = self.origin_url("/page")
        self.via_proxy(url, headers={"Authorization": "Bearer secret-token"})
        self.via_proxy(url, headers={"Authorization": "Bearer secret-token"})
        self.assertEqual(OriginHandler.hits.get("/page"), 2)

    def test_query_strings_stripped_in_logs(self):
        url = self.origin_url("/page?token=SUPERSECRET123&next=/home")
        self.via_proxy(url)
        logs = "\n".join(self.log_capture.records)
        self.assertNotIn("SUPERSECRET123", logs)
        self.assertNotIn("token=", logs)
        # The path itself is still logged (useful, not sensitive).
        self.assertIn("/page", logs)

    def test_cache_clear(self):
        url = self.origin_url("/page")
        self.via_proxy(url)
        status, body = self.local("/cache/clear", method="POST")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["cleared"])
        # After clearing, the next fetch is a miss again.
        self.via_proxy(url)
        self.assertEqual(OriginHandler.hits.get("/page"), 2)

    def test_connect_tunnel_passes_through(self):
        target = f"127.0.0.1:{self.origin_port}"
        sock = socket.create_connection(("127.0.0.1", self.proxy_port), timeout=10)
        try:
            sock.sendall(
                f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            # Read the CONNECT response headers.
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                self.assertTrue(chunk, "proxy closed during CONNECT")
                buf += chunk
            self.assertIn(b"200", buf.split(b"\r\n")[0])
            # Now speak plain HTTP through the tunnel to the origin.
            sock.sendall(b"GET /hello HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            data = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
            self.assertIn(b"hello through tunnel", data)
        finally:
            sock.close()

    def test_connect_to_blocked_host_refused(self):
        sock = socket.create_connection(("127.0.0.1", self.proxy_port), timeout=10)
        try:
            sock.sendall(b"CONNECT doubleclick.net:443 HTTP/1.1\r\n"
                         b"Host: doubleclick.net:443\r\n\r\n")
            data = sock.recv(4096)
            self.assertIn(b"403", data.split(b"\r\n")[0])
        finally:
            sock.close()


if __name__ == "__main__":
    unittest.main()
