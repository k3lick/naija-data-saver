# naija-data-saver

A local caching/compression HTTP proxy that reduces mobile data usage,
with a web dashboard showing exactly how much data was saved.

**Product page:** <https://naija-data-saver.100kelick.workers.dev> — the dashboard UI preview with clearly-labelled **sample data** (the real proxy runs on your own device; install it to see your own numbers).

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

---

## Quick start (5 minutes)

1. Install it (see your platform below).
2. Start it: `bash install.sh` (Termux/Linux/macOS) or `.\install.ps1`
   (Windows).
3. Open the dashboard: <http://127.0.0.1:8899/>
4. Point your browser at the proxy `127.0.0.1` port `8899`
   (step-by-step below).
5. Browse normally. Refresh the dashboard to watch the saved bytes
   and blocked trackers add up.

That's it. Everything below is detail.

---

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

### Linux (bash)

```bash
git clone https://github.com/k3lick/naija-data-saver.git
cd naija-data-saver
bash install.sh
```

If Python 3 is missing, the script installs it via apt-get.
`bash install.sh --foreground` runs it in the terminal instead.

### macOS

```bash
git clone https://github.com/k3lick/naija-data-saver.git
cd naija-data-saver
bash install.sh
```

If Python 3 is missing, the script installs it via Homebrew (or run
`xcode-select --install` first). `bash install.sh --foreground` runs it in
the terminal instead.

### Windows (PowerShell)

```powershell
git clone https://github.com/k3lick/naija-data-saver.git
cd naija-data-saver
.\install.ps1
```

Stop with `.\install.ps1 -Stop`. If PowerShell complains about script
execution policy, run:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

---

## User guide

### 1. Start and stop

| Action | Termux / Linux / macOS | Windows |
|---|---|---|
| Start (background) | `bash install.sh` | `.\install.ps1` |
| Start (foreground) | `bash install.sh --foreground` | — |
| Restart | `bash install.sh --start-only` | `.\install.ps1` |
| Stop | `bash stop.sh` | `.\install.ps1 -Stop` |

The proxy listens on **127.0.0.1 port 8899** by default. The dashboard
is at <http://127.0.0.1:8899/>.

### 2. Point your browser at the proxy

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

When you stop the proxy, remember to remove the proxy setting from
your browser, or pages won't load.

### 3. Reading the dashboard

Open <http://127.0.0.1:8899/>. It refreshes itself every 5 seconds.

- **Total data saved** (big green number) — bytes you did *not*
  download again, from cache hits + gzip (see the maths below).
- **Cache hit rate** — hits ÷ (hits + misses) over cacheable GETs.
  Higher is better; it climbs as you revisit pages.
- **Cache hits / misses** — hits were served from disk (free);
  misses were fetched from the internet and stored for next time.
- **Ads/trackers blocked** — requests refused because the domain is
  on the blocklist. Counted as requests, never as invented bytes.
- **Cache size** — how much disk the cache is using, and how many
  pages it holds. Capped by `MAX_CACHE_MB` (default 200 MB); oldest
  pages are evicted beyond the cap.
- **Data served to you** — total bytes delivered to your browser.
- **Per-domain table** — requests, hits, blocked and saved bytes for
  each site, so you can see where your data goes.
- **Clear cache** button — empties the cache immediately (stats for
  hits/misses keep counting; use it if a site looks stale).

### 4. Configuration

Copy `.env.example` to `.env` (the installer does this for you) and edit:

| Setting | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1` | Listen address (keep local-only) |
| `PORT` | `8899` | Listen port |
| `CACHE_TTL_SECONDS` | `3600` | Freshness lifetime when the origin sends no `max-age` |
| `BLOCKLIST_ENABLED` | `true` | Block ad/tracker domains |
| `MAX_CACHE_MB` | `200` | Cache size cap; oldest pages evicted beyond it |

Per-URL TTL: if an origin sends `Cache-Control: max-age=N`, that value
wins over the default. Restart the proxy after editing `.env`.

### 5. Editing the blocklist

`blocklist.txt` holds one domain per line (~120 bundled ad/tracker
domains). Subdomains match automatically — listing `doubleclick.net`
also blocks `ads.doubleclick.net`. Add or remove lines freely, then
restart. Set `BLOCKLIST_ENABLED=false` in `.env` to turn blocking off
entirely.

### 6. API (for scripts and other tools)

| Endpoint | Method | Returns |
|---|---|---|
| `/` | GET | The dashboard |
| `/healthz` | GET | `{"status": "ok", ...}` |
| `/stats` | GET | JSON: total saved MB, per-domain table, cache hit rate |
| `/cache/clear` | POST | Empties the cache |

Example: `curl http://127.0.0.1:8899/stats`

---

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

---

## Troubleshooting

**Pages won't load at all.**
The proxy isn't running, or the browser proxy setting is wrong. Start
the proxy (`bash install.sh`), confirm <http://127.0.0.1:8899/healthz>
answers, and check the browser is set to `127.0.0.1` port `8899`.
If you stopped the proxy, remove the browser's proxy setting.

**"Address already in use" / port busy.**
Something else is on port 8899 (maybe an old copy still running).
Stop it with `bash stop.sh`, or change `PORT` in `.env` and restart
(and update the browser setting to match).

**Dashboard shows zeros.**
No traffic has gone through the proxy yet. Make sure the browser
proxy setting is actually applied — on Android, Wi-Fi proxy settings
only apply to that Wi-Fi network, and mobile-data APN proxies are
often ignored. Firefox's own proxy setting is the most reliable test.

**A site looks stale or broken.**
Hit **Clear cache** on the dashboard, or `POST /cache/clear`. If a
site still misbehaves, it may need WebSockets or HTTP/2 — bypass the
proxy for that site in your browser settings.

**On Termux, the proxy dies when I close the app.**
Run `termux-wake-lock` before starting, and keep Termux in the
recent-apps list. Android battery optimisation can also kill it —
set Termux to "Unrestricted" battery use in Android Settings.

**PowerShell refuses to run install.ps1.**
Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then
try again.

---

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

## Licence

MIT — do what you like, no warranty.
