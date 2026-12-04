# naija-data-saver

A local caching/compression HTTP proxy that reduces mobile data usage,
with a web dashboard showing exactly how much data was saved.

Point your browser at it and it will:

- **Cache** GET responses in SQLite (per-URL TTL) — repeat visits to the
  same page cost zero data.
- **Gzip** text responses (HTML, CSS, JS, JSON…) before they reach your
  browser.
- **Block** known ad/tracker domains from a bundled blocklist
  (`blocklist.txt`, ~120 domains; edit it freely).
- **Count** the bytes saved per domain and show them on a dashboard.

Pure Python standard library. No pip packages, no API keys, no AI
features, nothing phones home. It runs entirely on your own device.

## Install

### Termux (Android)

```bash
pkg update -y && pkg install -y git python
git clone https://github.com/k3lick/naija-data-saver.git
cd naija-data-saver
bash install.sh
```

Stop it later with `bash stop.sh`. To restart: `bash install.sh --start-only`.

> Tip: run `termux-wake-lock` first so Android doesn't kill Termux in
> the background.

### Linux / macOS (bash)

```bash
git clone https://github.com/k3lick/naija-data-saver.git
cd naija-data-saver
bash install.sh
```

If Python 3 is missing, the script installs it (apt-get / Homebrew).
`bash install.sh --foreground` runs it in the terminal instead.

### Windows (PowerShell)

```powershell
git clone https://github.com/k3lick/naija-data-saver.git
cd naija-data-saver
.\install.ps1
```

Stop with `.\install.ps1 -Stop`. If PowerShell complains about script
execution policy, run:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

## Point your browser at the proxy

The proxy listens on **127.0.0.1 port 8899** by default, and the
dashboard is at <http://127.0.0.1:8899/>.

- **Firefox (desktop/Android):** Settings → General → Network Settings
  → Manual proxy configuration → HTTP Proxy `127.0.0.1`, Port `8899`.
  Tick "Also use this proxy for HTTPS" so CONNECT tunnelling is used.
- **Chrome/Edge (desktop):** they use the OS proxy settings —
  Windows: Settings → Network & internet → Proxy → Manual proxy setup →
  `127.0.0.1` : `8899`. macOS: System Settings → Network → your
  connection → Details → Proxies → Web Proxy (HTTP) + Secure Web Proxy
  (HTTPS), both `127.0.0.1` : `8899`.
- **Android (system-wide, Wi-Fi):** Settings → Network → Wi-Fi → your
  network → Edit → Advanced → Proxy → Manual → hostname `127.0.0.1`,
  port `8899`. (Mobile-data APN proxy settings vary by phone/carrier;
  some ignore them.)
- **curl:** `curl -x http://127.0.0.1:8899 https://example.com/`
  (add `--noproxy ''` if your shell has a `no_proxy` variable that
  bypasses localhost).

## Configuration

Copy `.env.example` to `.env` (the installer does this for you) and edit:

| Setting | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1` | Listen address (keep local-only) |
| `PORT` | `8899` | Listen port |
| `CACHE_TTL_SECONDS` | `3600` | Freshness lifetime when the origin sends no `max-age` |
| `BLOCKLIST_ENABLED` | `true` | Block ad/tracker domains |
| `MAX_CACHE_MB` | `200` | Cache size cap; oldest pages evicted beyond it |

Per-URL TTL: if an origin sends `Cache-Control: max-age=N`, that value
wins over the default.

## API

| Endpoint | Method | Returns |
|---|---|---|
| `/` | GET | The dashboard |
| `/healthz` | GET | `{"status": "ok", ...}` |
| `/stats` | GET | JSON: total saved MB, per-domain table, cache hit rate |
| `/cache/clear` | POST | Empties the cache |

## How the savings number is calculated

Honest accounting, no invented figures:

- **Cache hit:** saved += the full body size that was *not* downloaded
  again.
- **Gzip:** whenever a text response is compressed for your browser,
  saved += (original size − compressed size).
- **Blocked ads/trackers:** counted as blocked requests, but **0 bytes**
  are claimed — we don't know what the ad would have weighed, so we
  don't guess.
- **Cache hit rate** = hits ÷ (hits + misses) over cacheable GETs.

## Safety & privacy

- Query strings are **never logged** (tokens/secrets in URLs stay out
  of the log file). Log lines show `scheme://host/path` only.
- Responses with `Set-Cookie` are never cached; requests with an
  `Authorization` header are never served from or stored to cache.
- `Cache-Control: no-store` (and `no-cache` / `private`) is respected.
- Everything stays on your device. The cache database is a local
  SQLite file (`cache.sqlite3`, gitignored).

## Honest limits

- **HTTPS cannot be cached.** Secure traffic goes through a CONNECT
  tunnel — pure pass-through, never inspected, never stored. That is
  by design (it's what keeps your banking/login traffic private), but
  it means the savings only apply to plain-HTTP traffic. Most big
  sites are HTTPS now, so expect modest savings, mostly from HTTP
  sites, local-network pages, and ad/tracker blocking. Ad blocking
  *does* apply to HTTPS (the domain is visible in the CONNECT request).
- The blocklist is a small bundled starter list, not a full
  uBlock-style filter set. Add your own domains to `blocklist.txt`.
- WebSocket and HTTP/2-only origins are not specially handled;
  WebSocket upgrades pass through as normal HTTP requests and will
  generally not work through the cache path (CONNECT tunnelling is
  unaffected).
- Duplicate response headers (e.g. multiple `Set-Cookie`) are
  collapsed to the last value when forwarding. Such responses are
  never cached, and this rarely matters in practice.
- The proxy binds to localhost only. Don't expose it to your LAN
  unless you understand the risks of an open proxy.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

13 tests, all local (a throwaway origin server on an ephemeral port —
no external network needed): cache hit without network, gzip,
blocklist refusal (HTTP + CONNECT), stats maths, `no-store`,
`Set-Cookie`/`Authorization` exclusion, query-string stripping in
logs, cache clear, CONNECT tunnelling, health/dashboard endpoints.

## Files

| File | Purpose |
|---|---|
| `server.py` | The proxy + API + dashboard server (stdlib only) |
| `web/index.html` | Dashboard (single page, no build step) |
| `blocklist.txt` | Bundled ad/tracker domains |
| `install.sh` / `install.ps1` | Installers/starters (bash/Termux, PowerShell) |
| `stop.sh` | Stop a background instance |
| `.env.example` | Configuration template |
| `tests/test_proxy.py` | Test suite |
