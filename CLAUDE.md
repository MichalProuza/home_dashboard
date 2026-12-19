# CLAUDE.md — home_dashboard

Personal home dashboard for Vranov u Brna (Czech Republic). Static single-page
app hosted on GitHub Pages, with data collected by Python scripts running via
GitHub Actions.

---

## Repository layout

```
home_dashboard/
├── index.html                      # Entire frontend: HTML + CSS + JS in one file
├── tasks.html                      # Task manager page (localStorage `dashboard_tasks`)
├── history.html                    # Long-term history page (linked from the Growatt section of index.html): daily FVE production + monthly table (vs. a year earlier), outdoor/indoor temperature, rain, CO2, noise, battery; reads `history.json` (home server only — not on the data branch)
├── kiosk.html                      # Simplified kiosk view for old browsers (Safari 12 / iPad Air 1): ES2017-safe JS, data-branch JSON only (incl. Microsoft To Do via server-side fetch), no localStorage Tasks, built-in night dimming; "bento" look — solid pastel rounded tiles (`.tile` + `.t-weather`/`.t-home`/`.t-solar`/… set `--tile`/`--acc`/`--chip`/`--line`), Space Grotesk numbers + system font, SVG battery ring, black tiles with coloured text at night; no blur/transparency (A7 GPU)
├── kiosk-ios27.html                # Kiosk styled after modern iOS (iOS 26/27 "Liquid Glass"), Safari 12 / iPad Air 1 compatible: same markup, layout, data logic and ES2017-safe JS as kiosk.html (bento tiles, battery ring, winter motif) — only the CSS differs: tinted translucent glass tiles (rgba `--tile` + `--gloss`/`--edge`, light -webkit-backdrop-filter), gradient background, SF Pro system font, dark glass at night; NO flex gap / clamp() / inset shorthand
├── scripts/
│   ├── fetch_growatt.py            # Solar system data from Growatt API
│   ├── fetch_tuya.py               # Tuya sensor status (gate, garage) from Tuya IoT Cloud
│   ├── fetch_netatmo.py            # Netatmo station data + noise history (rotating token)
│   ├── fetch_weather.py            # Open-Meteo forecast (server-side fallback for the browser)
│   ├── fetch_meteostanice.py       # Public weather station Vranov (meteo-pocasi.cz, station 1916) — HTML scrape, no secrets
│   ├── fetch_school_menu.py        # School lunch menu scraper
│   ├── fetch_school_calendar.py    # School (ZŠ) event plan scraper
│   ├── fetch_calendar.py           # Google Calendar events via iCal
│   ├── fetch_mstodo.py             # Microsoft To Do tasks (rotating token) — server-side so the kiosk can show them
│   ├── hd_common.py                # Shared: DATA_DIR/STATE_DIR, atomic write_json/write_bytes; HD_MODE=local loads ~/.config/home_dashboard/env (home server)
│   ├── publish_data.sh             # Publishes data/*.json to the "data" branch
│   └── local/                      # Home server (ACTIVE — the dashboard reads from it, see HOMESERVER.md)
│       ├── run.py                  # Runner: schedule copied from pickWorkflows(), per-source flock, `daemon` / `once` / `plan`
│       ├── history.py              # Long-term history: after every runner batch stores selected values of netatmo/growatt/meteostanice/tuya JSON into SQLite ($HD_HOME/history.sqlite) and rewrites daily summaries to DATA_DIR/history.json; `import-git` backfills from the data branch's git history (Jun–Dec 2026); `metrics` / `show <metric>`
│       ├── notify.py               # Push alerts (ntfy / Pushover) from the local JSON: CO2, noise, gate/garage open > N min (off by default), frost forecast, low FVE battery, school event tomorrow; state-change only + hysteresis, quiet hours; called by run.py after every slot; `test` / `check --dry-run` / `status`
│       ├── server.py               # stdlib HTTP server on 127.0.0.1: GET /data/<x>.json, POST /refresh (3 min guard), GET /healthz
│       └── status.py               # Read-only terminal overview of everything launchd runs on the Mac: all `local.*` agents (other projects too) + per-source last/next run; `--watch`
├── data/                           # Seed/fallback only — live data is on the "data" branch
│   ├── growatt.json
│   ├── tuya.json
│   ├── netatmo.json
│   ├── weather.json
│   ├── meteostanice.json
│   ├── school_menu.json
│   ├── school_calendar.json
│   ├── calendar.json
│   └── mstodo.json
├── functions/api/                  # Cloudflare Pages Functions: data/[name].js (data proxy), refresh.js (button); both switch on env DATA_SOURCE=github (default) | home
├── deploy/macos/                   # Home server on the Mac: launchd plist templates (runner, server, cloudflared), install.sh / uninstall.sh, env.example, cloudflared.yml.example, requirements.txt, import-data-branch.sh
├── workers/scheduler/              # Cloudflare Worker with Cron Trigger — runs the fetch workflows on schedule
├── garmin-watchface/               # Garmin watch face (Connect IQ, separate project)
├── README.md                       # Czech overview for people: data flow, frontends, sources, required secrets, local run
├── CLOUDFLARE.md                   # Cloudflare Pages + Access + tokens + Worker scheduler (current production setup)
├── HOMESERVER.md                   # Home server (Mac) variant: setup, tunnel + Access service token, switch-over checklist, rollback
├── Odkazy.md                        # Useful links (Tuya, etc.)
├── .claude/skills/                 # Project skills + check scripts (see "Skills" below)
└── .github/workflows/
    ├── growatt.yml                 # fetch_growatt.py (15 min daytime, hourly at night)
    ├── tuya.yml                    # fetch_tuya.py (every 30 min + manual)
    ├── netatmo.yml                 # fetch_netatmo.py (every 15 min + manual)
    ├── weather.yml                 # fetch_weather.py (every 30 min + manual)
    ├── meteostanice.yml            # fetch_meteostanice.py (every 30 min + manual)
    ├── school_menu.yml             # fetch_school_menu.py (daily 05:00 UTC)
    ├── school_calendar.yml         # fetch_school_calendar.py (daily 05:00 UTC)
    ├── calendar.yml                # fetch_calendar.py (every hour + manual)
    └── mstodo.yml                  # fetch_mstodo.py (every 30 min + manual)
```

### The `data` branch

Workflows do **not** commit generated JSON to `main` (that used to flood the
history with bot commits). Instead `scripts/publish_data.sh` pushes the files
to the root of a dedicated **`data` branch** (auto-created on first run). The
frontend reads them from
`https://raw.githubusercontent.com/MichalProuza/home_dashboard/data/<name>.json`
(or via the Cloudflare Pages Function `/api/data/`, see `CLOUDFLARE.md`).
The local `./data/<name>.json` seed files in `main` are used as a fallback
**only on localhost / `file://`** (`IS_LOCAL`) — in production a silent
fallback would show months-old seed data as if it were current.
The `data` branch is disposable — it can be deleted at any time to reset its
history and will be recreated by the next workflow run (note: deleting it also
deletes `netatmo_token.enc`, so Netatmo then needs a fresh
`NETATMO_REFRESH_TOKEN` seed).

---

## Technology stack

| Layer | Technology |
|-------|-----------|
| Frontend | Vanilla HTML5 / CSS3 / JavaScript (ES6+) — no framework, no build step |
| Backend scripts | Python 3.11 |
| Python deps | `growattServer`, `requests`, `beautifulsoup4`, `icalendar`, `recurring-ical-events`, `cryptography` |
| Hosting | GitHub Pages (static) |
| Automation | GitHub Actions |
| Data transport | JSON files committed to the repo, served as static assets |

There is **no package manager, no bundler, no transpiler**. Edit files directly
and push — GitHub Pages redeploys automatically.

---

## Dashboard sections (index.html)

The page renders these sections in order, each populated by a dedicated async
function called inside `initAll()`:

| Section | JS function | Data source |
|---------|-------------|-------------|
| Clock / date | `updateClock()` | `Date` API, runs every second |
| Weather (Počasí) | `fetchWeather()` | Open-Meteo API directly, fallback `weather.json` (data branch) — Open-Meteo blocks some ISP IP ranges |
| Weather station Vranov (Meteostanice) | `fetchMeteostanice()` | `meteostanice.json` (data branch) — own section in `index.html`; in the kiosks two `.w-cond` lines inside the weather cell (`#meteo-line`, cached in `_meteoHtml` so `fetchWeather()` re-renders keep them) |
| Netatmo weather station | `fetchNetatmo()` | `netatmo.json` (data branch) |
| Tuya sensors (gate, garage) | `fetchTuya()` | `tuya.json` (data branch) |
| Solar system (Growatt) | `fetchGrowatt()` | `growatt.json` (data branch) |
| Calendar (Kalendář) | `fetchCalendar()` | `calendar.json` (data branch) |
| Microsoft To Do | `fetchMsTodo()` | Microsoft Graph API (OAuth2 + PKCE) via browser |
| School menu (Jídelníček MŠ) | `fetchSchoolMenu()` | `school_menu.json` (data branch) |
| School events (Plán akcí ZŠ) | `fetchZsCalendar()` | `school_calendar.json` (data branch) |
| Tasks (Úkoly) | `renderTasks()` | `localStorage` (`dashboard_tasks`), managed via `tasks.html` |

The "↺ obnovit" button (header of `index.html`, top bar of both kiosks) calls
`refreshNow()`: on Cloudflare it POSTs to the Pages Function
`functions/api/refresh.js`, which triggers the netatmo/tuya/growatt/weather/
mstodo/meteostanice workflows via `workflow_dispatch` (secret `GH_ACTIONS_TOKEN`, Actions
read+write; skipped if a manual run started < 3 min ago), then re-runs
`initAll()` after 1 and 2 minutes. On `*.github.io` it only re-runs `initAll()`.
Scheduled runs are heavily throttled by GitHub (~5/day per workflow in practice),
so the workflows are actually driven by the Cloudflare Worker
`workers/scheduler/` (Cron Trigger every 10 min, `workflow_dispatch`): 05:00–07:59
Europe/Prague every 10 min for netatmo/tuya/growatt/weather/mstodo/meteostanice, otherwise
every 2 h (+ calendar), plus school_menu/school_calendar at 05:00 — schedule in
`pickWorkflows()`. The `schedule:` crons in the workflows remain only as a
fallback. The button is for current data on demand. See `CLOUDFLARE.md`.

`initAll()` first runs `handleMsTodoCallback()` (OAuth2 redirect handling),
then calls all fetch functions via `Promise.allSettled`, and finally
`renderTasks()`. It is called on page load, every 15 minutes via
`setInterval`, and when the tab becomes visible again after >5 minutes
(`visibilitychange`). A `_refreshing` flag prevents overlapping runs.

Shared helpers at the top of the script: `esc()` (HTML-escapes all external
strings before they are inserted via `innerHTML`), `fetchJson()` (fetch with
`cache: 'no-store'`, a 15 s timeout, and an HTTP status check) and
`fetchDataJson(name)` (loads workflow-generated JSON from the `data` branch,
with a fallback to local `./data/` only when `IS_LOCAL`). Use them for any new
section. Data age is shown via `updatedLabel(iso, maxMin)` in `index.html`
(`updatedHtml(iso, maxMin)` in the kiosks): "data z HH:MM", plus the date when
it is not today, and a red ⚠ with the age once older than `maxMin` minutes
(limits per section = workflow schedule + slack: Netatmo/Tuya 60, Growatt/
weather/To Do 90, meteostanice 150, calendar 180).

---

## Configuration (constants at top of `<script>` in index.html)

```js
// Source of workflow-generated data: "data" branch, fallback to local ./data/
const DATA_BRANCH_BASE = 'https://raw.githubusercontent.com/MichalProuza/home_dashboard/data/';
const GROWATT_JSON_URL     = 'growatt.json';
const TUYA_JSON_URL        = 'tuya.json';
const CALENDAR_JSON_URL    = 'calendar.json';
const SCHOOL_MENU_URL      = 'school_menu.json';
const ZS_CALENDAR_JSON_URL = 'school_calendar.json';
const NETATMO_JSON_URL     = 'netatmo.json';
const WEATHER_JSON_URL     = 'weather.json';
const METEOSTANICE_JSON_URL = 'meteostanice.json';

// Microsoft To Do (OAuth2 Authorization Code + PKCE — no client_secret needed)
// Register app at https://portal.azure.com → App registrations
// Redirect URI type must be "Single-page application (SPA)"
const MSTODO_CLIENT_ID = '...';      // Client ID from Azure portal (hardcoded)
const MSTODO_TENANT    = 'consumers'; // 'consumers' = personal MS accounts only

// Geographic coordinates for Open-Meteo
const LAT = 49.043, LON = 16.558;  // Vranov u Brna
```

`MSTODO_CLIENT_ID` is hardcoded in `index.html` — it is a public client ID
needed for the browser-based PKCE flow. No client secrets live in the
frontend (Netatmo moved server-side for exactly this reason).

Server-side credentials (API keys, passwords) live in **GitHub Secrets** and
are injected only during GitHub Actions runs.

| Secret | Used by |
|--------|---------|
| `GROWATT_API_TOKEN` | `fetch_growatt.py` (official V1 API; generate in the ShinePhone app: Me → account name → API Token) |
| `GROWATT_USER` | `fetch_growatt.py` (legacy fallback) |
| `GROWATT_PASS` | `fetch_growatt.py` (legacy fallback) |
| `TUYA_ACCESS_ID` | `fetch_tuya.py` |
| `TUYA_ACCESS_SECRET` | `fetch_tuya.py` |
| `TUYA_DEVICE_ID` | `fetch_tuya.py` |
| `TUYA_DEVICE_ID_2` | `fetch_tuya.py` (optional second device) |
| `TUYA_DEVICE_ID_3` | `fetch_tuya.py` (optional third device) |
| `TUYA_REGION` | `fetch_tuya.py` |
| `CALENDAR_ICS_URL` | `fetch_calendar.py` |
| `NETATMO_CLIENT_ID` | `fetch_netatmo.py` |
| `NETATMO_CLIENT_SECRET` | `fetch_netatmo.py` |
| `NETATMO_REFRESH_TOKEN` | `fetch_netatmo.py` (seed; generate at dev.netatmo.com → Token generator, scope `read_station`) |
| `NETATMO_TOKEN_KEY` | `fetch_netatmo.py` (any long random string; encrypts the stored rotating refresh token) |
| `MSTODO_CLIENT_ID` | `fetch_mstodo.py` (Azure app / public client ID; may be the same one as the frontend) |
| `MSTODO_REFRESH_TOKEN` | `fetch_mstodo.py` (seed; refresh token with scope `Tasks.Read offline_access`) |
| `MSTODO_TOKEN_KEY` | `fetch_mstodo.py` (any long random string; encrypts the stored rotating refresh token) |
| `MSTODO_TENANT` | `fetch_mstodo.py` (optional; defaults to `consumers`) |
| `MSTODO_LIST` | `fetch_mstodo.py` (optional; To Do list name, defaults to `Vranov`) |

Netatmo rotates its refresh token on every use, so `fetch_netatmo.py` keeps
the current one Fernet-encrypted in `netatmo_token.enc` on the `data` branch.
The `NETATMO_REFRESH_TOKEN` secret is only a bootstrap/recovery seed.

`fetch_mstodo.py` works the same way: the Microsoft refresh token rotates on
use and is kept Fernet-encrypted in `mstodo_token.enc` on the `data` branch
(`MSTODO_REFRESH_TOKEN` is only the bootstrap seed). This server-side fetch
exists so the **kiosk** (which can't do the browser OAuth/PKCE flow) can show
To Do as plain data-branch JSON. The browser dashboard (`index.html`) still
talks to Microsoft Graph directly and does **not** use this file. Note the
`data` branch is public, so the published task titles are public too; the
`Tasks.Read`-only token cannot modify anything. Azure caveat: refresh tokens
issued to "Single-page application (SPA)" redirect URIs live only 24 h — for a
long-lived (~90 day) seed, register the app also as "Mobile and desktop
applications" and generate `MSTODO_REFRESH_TOKEN` against that.

---

## Data flow

```
GitHub Actions (scheduled / manual)
  └─► scripts/fetch_*.py (growatt, tuya, netatmo, school_menu, calendar)
        └─► external API (Growatt, Tuya IoT, Netatmo, school website, iCal)
        └─► writes data/*.json
        └─► scripts/publish_data.sh pushes the JSON to the "data" branch

GitHub Pages (main) serves index.html
  └─► browser fetches JSON from raw.githubusercontent.com (data branch,
      cache-busted with ?t=Date.now()), fallback to local ./data/ seeds
      only on localhost
  └─► browser calls Open-Meteo / Microsoft Graph APIs directly
```

No server-side rendering; no API gateway. All dynamic data either comes from
the pre-built JSON files or is fetched client-side.

**Home server (active since December 2026 — production reads from it).**
`DATA_SOURCE=home` is set in Cloudflare Pages (verify: `/api/data/*` responds
with `X-Data-Source: home`), so the Pages Functions read `<HOME_ORIGIN>/data/<x>.json` and
POST `<HOME_ORIGIN>/refresh` on a home Mac (cloudflared tunnel, Cloudflare
Access service token `CF_ACCESS_CLIENT_ID/SECRET`, optional
`DATA_FALLBACK=github`) instead of the `data` branch / `workflow_dispatch`.
There `scripts/local/run.py` runs the same `fetch_*.py` with `HD_MODE=local`
(config from `~/.config/home_dashboard/env`, chmod 600; JSON to
`~/Library/Application Support/home_dashboard/data/`, rotating tokens to
`…/state/`). Steps 1–3 of the `HOMESERVER.md` checklist are done: the Worker
scheduler's cron is deleted and all nine fetch workflows are **disabled** on
GitHub (19 Dec 2026), so the `data` branch is frozen at that date — it is only
a stale fallback (`DATA_FALLBACK=github`) and what `*.github.io` still reads.
The GitHub-based description in the rest of this file (workflows, scheduler,
`data` branch) is the dormant rollback path, not what produces today's data.
Rollback: re-enable the workflows + the Worker cron and set
`DATA_SOURCE=github`. Responses of
`/api/data/*` carry `X-Data-Source: github|home|github-fallback`. The runner's
schedule must be kept identical to `pickWorkflows()` (check with
`run.py plan --day …`). Full procedure: `HOMESERVER.md`.
Long-term history (`scripts/local/history.py` → `history.json`, shown by
`history.html`) also exists only on the home server; it is served through
the existing `/api/data/` proxy, no Cloudflare change.
Push alerts (`scripts/local/notify.py`) exist only on the home server: off
unless `NTFY_TOPIC` or `PUSHOVER_TOKEN`+`PUSHOVER_USER` is set in `env`; when
on, the runner additionally fetches `NOTIFY_WATCH_SOURCES` (netatmo)
every 30 min on top of the Worker schedule (not shown by `run.py plan`).

---

## GitHub Actions workflows

| Workflow | Schedule | Runner | Key secrets |
|----------|----------|--------|-------------|
| `school_menu.yml` | `0 5 * * *` (05:00 UTC daily) + manual | `ubuntu-latest` | — |
| `school_calendar.yml` | `0 5 * * *` (05:00 UTC daily) + manual | `ubuntu-latest` | — |
| `growatt.yml` | `*/15 4-19 * * *` + hourly at night + manual | `ubuntu-latest` | `GROWATT_USER`, `GROWATT_PASS` |
| `tuya.yml` | `*/30 * * * *` (every 30 min) + manual | `ubuntu-latest` | `TUYA_*` |
| `netatmo.yml` | `*/15 * * * *` (every 15 min) + manual | `ubuntu-latest` | `NETATMO_*` |
| `weather.yml` | `*/30 * * * *` (every 30 min) + manual | `ubuntu-latest` | — |
| `meteostanice.yml` | `*/30 * * * *` (every 30 min) + manual | `ubuntu-latest` | — |
| `calendar.yml` | `0 * * * *` (every hour) + manual | `ubuntu-latest` | `CALENDAR_ICS_URL` |
| `mstodo.yml` | `*/30 * * * *` (every 30 min) + manual | `ubuntu-latest` | `MSTODO_*` |

All workflows follow the same pattern:
1. Checkout repo
2. Set up Python 3.11
3. `pip install <deps>`
4. Run script (injects secrets via `env:`)
5. `bash scripts/publish_data.sh "<commit message>" <file>.json` → `data` branch

`fetch_weather.py` exits with code 75 on a transient Open-Meteo outage
(timeout / 5xx / 429 after retries — Open-Meteo throttles part of the shared
GitHub runner IPs, roughly a quarter of runs). `weather.yml` turns that into a
warning and skips the publish step instead of failing; the frontend's data-age
warning covers a prolonged outage.

`netatmo.yml` and `mstodo.yml` additionally load the stored encrypted refresh
token from the `data` branch before running the script, and use a
`concurrency` group so two runs can't invalidate each other's rotating token.

---

## Python script conventions

- Read credentials from environment variables; exit with code 1 if missing.
- Use `safe_float(val, default=0.0)` helper for untrusted numeric values.
- Always write a JSON file with the shape `{"updated": "<ISO UTC>", "error": null|"string", ...}`.
- Output path is always `DATA_DIR / "<name>.json"` and rotating token files
  `STATE_DIR / "<name>_token.enc"`, both from `scripts/hd_common.py`
  (imported **before** reading `os.environ`). Write with `write_json()` /
  `write_bytes()` (atomic temp file + rename). Without `HD_MODE` both dirs are
  the repo's `data/` (GitHub Actions, unchanged); with `HD_MODE=local` they are
  outside the repo and the secrets come from `~/.config/home_dashboard/env`.
- Scripts are standalone — run locally by setting the required env vars.
- A new source must also be added to `SOURCES` + the schedule lists in
  `scripts/local/run.py` and its deps to `deploy/macos/requirements.txt`.

Local test run example:
```bash
GROWATT_USER=me GROWATT_PASS=secret python scripts/fetch_growatt.py
```

---

## CSS design system (in index.html `<style>`)

| Variable | Value | Usage |
|----------|-------|-------|
| `--ink` | `#0a0a0a` | Primary text |
| `--ink-mid` | `#3a3a3a` | Secondary text |
| `--ink-light` | `#888` | Labels, metadata |
| `--ink-faint` | `#ccc` | Timestamps, dividers |
| `--paper` | `#f5f2ec` | Background |
| `--paper-dark` | `#e8e4db` | Subtle backgrounds |
| `--rule` | `#d0ccc3` | Borders, dividers |

Typography:
- **Body / headings**: `Spectral` (Google Fonts, serif)
- **Data / labels / monospace**: `JetBrains Mono` (Google Fonts)

Layout: mobile-first, single column, `max-width: 480px`, centered.

Section labels use `.section-label` (JetBrains Mono, 0.6 rem, uppercase,
letter-spacing 0.18 em, `--ink-light` colour).

The kiosks have their own looks and do **not** use this palette: `kiosk.html`
is a "bento" grid of solid pastel tiles (per-tile variables `--tile`, `--acc`,
`--chip`, `--line`; text `--ink`/`--ink-2`/`--ink-3`; headings `.label`;
Space Grotesk for numbers), `kiosk-ios27.html` is the same bento layout
in iOS-style glass (a copy of `kiosk.html` with different CSS: translucent
tinted `--tile`, `--gloss` highlight, `--edge` border, blur, system font, no web
font) — a change to the markup or JS of one kiosk should be mirrored in the other. SVG colours
in `kiosk.html` come from CSS classes (`.g-line`, `.g-area`, `.ring-fg`, …),
not from `var()` in SVG attributes. Both kiosks also have a seasonal
winter motif: `updateClock()` adds `body.winter` in December–February
(`isWinter()`; force with `?motiv=zima`, disable with `?motiv=nic`) — icy
background, a snowy fir scene in the top bar (`#winter-scene`) and a few
falling flakes (`#snow`, built once by `initSnow()`, hidden at night).

---

## Language and localisation

- **All UI text is in Czech** (`lang="cs"` on `<html>`).
- Day and month names are hardcoded Czech arrays in `updateClock()`.
- Python scripts, comments, error messages, and commit messages are also in Czech.
- Date/time is formatted with Czech locale (`cs-CZ`) using `toLocaleTimeString`.

---

## Adding a new data source

1. **Script**: create `scripts/fetch_<name>.py` — follows the existing pattern
   (env-var credentials, `safe_float`, write `data/<name>.json`).
2. **Workflow**: create `.github/workflows/<name>.yml` — copy an existing one,
   adjust deps, secrets and schedule; the last step publishes via
   `bash scripts/publish_data.sh "<msg>" <name>.json`.
3. **HTML section**: add a `<section>` in `index.html` with a `section-label`
   and a content div (e.g. `id="<name>-content"`).
4. **CSS**: add component-specific styles under the relevant comment block.
5. **JS fetch function**: add `async function fetch<Name>() { ... }` following
   the pattern of `fetchTuya()` or `fetchSchoolMenu()` (use `fetchDataJson`
   and `esc`).
6. **Wire up**: add `fetch<Name>()` to the `Promise.allSettled(...)` inside
   `initAll()`, and commit a seed `data/<name>.json` to `main` as fallback.
7. **Home server**: add the source to `SOURCES` (and the schedule lists) in
   `scripts/local/run.py`, deps to `deploy/macos/requirements.txt`, secrets to
   `deploy/macos/env.example`.

---

## JSON data schemas

### `data/growatt.json`
```json
{
  "updated": "2025-02-21T10:00:00+00:00",
  "error": null,
  "plants": [
    {
      "id": "...",
      "name": "...",
      "today_kwh": 5.2,
      "total_kwh": 1234.5,
      "current_w": 800,
      "devices": [
        {
          "sn": "...", "name": "...", "type": "mix", "status": 1,
          "solar_w": 800, "battery_pct": 75, "battery_w": 200,
          "grid_w": 100, "grid_direction": "export",
          "load_w": 500, "today_kwh": 5.2, "total_kwh": 1234.5,
          "today_export_kwh": 1.1, "today_import_kwh": 0.0
        }
      ]
    }
  ],
  "soc": [
    {"t": 1740130200, "v": 52.0}
  ]
}
```
`soc` is a 24 h battery state-of-charge history (unix time, %) for the graph
in the Growatt section. The workflow restores the previous `growatt.json`
from the `data` branch before each run so the script can append to it
(same pattern as the Netatmo token).

### `data/tuya.json`
```json
{
  "updated": "2025-02-21T10:05:00+00:00",
  "error": null,
  "devices": [
    {
      "device_name": "Garáž",
      "online": true,
      "gate_open": false,
      "dp_used": "switch",
      "raw_dps": [{"code": "switch", "value": false}]
    },
    {
      "device_name": "Brána",
      "online": true,
      "gate_open": false,
      "dp_used": "doorcontact_state",
      "raw_dps": [{"code": "doorcontact_state", "value": false}]
    }
  ]
}
```

### `data/school_menu.json`
```json
{
  "updated": "2025-02-21T05:01:00+00:00",
  "error": null,
  "week": "24.2.-28.2.2025",
  "days": {
    "pondeli": {"name": "Pondělí", "date": "2025-02-24", "meals": ["Polévka: ...", "Oběd 1: ..."]},
    "utery":   {"name": "Úterý",   "date": "2025-02-25", "meals": [...]},
    "streda":  {"name": "Středa",  "date": "2025-02-26", "meals": [...]},
    "ctvrtek": {"name": "Čtvrtek", "date": "2025-02-27", "meals": [...]},
    "patek":   {"name": "Pátek",   "date": "2025-02-28", "meals": [...]}
  }
}
```
`date` is derived from `week` (omitted if the label can't be parsed). The
frontends pick the first day with meals on or after today (tomorrow after
16:00) by `date` — the school publishes next week's menu already on Friday, so
the weekday alone is not enough; without `date` they fall back to the weekday.
On scrape failure the script keeps the previous `week`/`days` (the workflow
restores `school_menu.json` from the `data` branch first) and sets `error`.

### `data/calendar.json`
```json
{
  "updated": "2025-02-21T10:00:00+00:00",
  "error": null,
  "recurring": [
    {"summary": "Event name", "date": "2025-02-24T15:15:00+00:00", "all_day": false, "location": ""}
  ],
  "single": [
    {"summary": "Event name", "date": "2025-02-25", "all_day": true, "location": "Place"}
  ]
}
```

### `data/school_calendar.json`
```json
{
  "updated": "2025-02-21T05:01:00+00:00",
  "error": null,
  "events": [
    {
      "title": "Event name",
      "date": "2025-02-24",
      "time": "08:30",
      "location": "Place",
      "url": "https://www.skolavranov.cz/..."
    }
  ]
}
```
On scrape failure the script keeps the previously stored upcoming `events`
(the workflow restores `school_calendar.json` from the `data` branch first;
past events are dropped) and sets `error`; the frontend then shows them with a
stale-data warning.

### `data/weather.json`
```json
{
  "updated": "2025-02-21T10:00:00+00:00",
  "error": null,
  "current": {"temperature_2m": 18.4, "weather_code": 2, "wind_speed_10m": 11.2,
               "relative_humidity_2m": 55, "precipitation": 0},
  "daily": {"time": ["2025-02-21"], "weather_code": [2],
             "temperature_2m_max": [21.2], "temperature_2m_min": [9.8]},
  "hourly": {"time": ["2025-02-21T10:00"], "temperature_2m": [16.8], "precipitation": [0.2]}
}
```
`current`/`daily`/`hourly` mirror the Open-Meteo response (local-time hourly
steps feed the 10:00/14:00 forecast row; `hourly.precipitation` feeds the
"expected rain next 8h/24h" line — the frontend sums it from the current
hour). The browser queries Open-Meteo directly first and uses this file only
as a fallback.

### `data/meteostanice.json`
```json
{
  "updated": "2026-12-05T19:05:00+00:00",
  "error": null,
  "station": "Vranov",
  "url": "https://www.meteo-pocasi.cz/maps/cz/jihomoravsky/1916-meteostanice-vranov/",
  "online": true,
  "altitude_m": 483,
  "current": {"temperature": -4.8, "temperature_apparent": -7.9, "dew_point": -4.9,
               "humidity": 100.0, "precipitation": 0.3, "exposure": 0.0, "pressure": 1039.2,
               "wind_direction": "JV", "wind_speed": 0.6, "wind_gust": 0.6},
  "today": {"temperature": {"min": -7.0, "max": -3.5}, "wind_gust": {"min": null, "max": 3.5}}
}
```
Public station "Vranov" of the meteo-pocasi.cz network (no API — `fetch_meteostanice.py`
scrapes the station page: the "Aktuální hodnoty počasí" boxes, keyed by the
`type` attribute of `.sgraph`, and the "Min/max pro den" table). Units: °C, %,
mm (`precipitation` = today's total), W/m² (`exposure`), hPa, m/s;
`wind_direction` is a Czech compass point (S, SV, V, JV, J, JZ, Z, SZ).
`today` holds the day's min/max per quantity (`min` is `null` where the site
shows only a maximum). On scrape failure the script keeps the previous values
**and their original `updated`** (the workflow restores the file from the
`data` branch first) and sets `error`. If the site changes its markup, repair
it like the school scrapers (`dashboard-scraper-repair` skill).

### `data/netatmo.json`
```json
{
  "updated": "2025-02-21T10:00:00+00:00",
  "error": null,
  "modules": [
    {"name": "Obývák", "data": {"Temperature": 22.4, "CO2": 612, "Humidity": 45, "Noise": 38, "Pressure": 1015.2}},
    {"name": "Venku",  "data": {"Temperature": 18.1, "Humidity": 60}}
  ],
  "noise": [
    {"t": 1740130200, "v": 38}
  ]
}
```
`modules[].data` mirrors Netatmo `dashboard_data` keys (labels/format in
`NLABELS`/`fmtN` in index.html). For the rain gauge (NAModule3) the script
additionally computes `sum_rain_8` (rain over the last 8 h, via
`/api/getmeasure` with `type=sum_rain&scale=1hour`) and inserts it after
`sum_rain_1` — Netatmo itself only provides 1 h and 24 h sums. `noise` is a
24 h history (unix time, dB) for the noise graph. The encrypted rotating refresh token lives next to it
as `netatmo_token.enc` (on the `data` branch only).

### `history.json` (home server only)
```json
{
  "updated": "2026-12-19T09:55:00+00:00",
  "error": null,
  "days": ["2026-06-09", "…", "2026-12-19"],
  "series": {
    "growatt:TPJ5CMF0AZ:today_kwh": {"kind": "counter", "v": [null, 21.4, "…"]},
    "netatmo:Outdoor Module:Temperature": {"kind": "gauge", "min": [], "max": [], "avg": []}
  }
}
```
Written by `scripts/local/history.py` (not a fetch script, no workflow, no
seed in `data/`). `days` is a continuous Europe/Prague calendar (up to 800
days); every series array is aligned to it, `null` = no data that day.
Metric keys are `source:device:quantity` (Netatmo module name, Growatt SN,
empty device for meteostanice). `counter` = quantity reset at midnight
(`today_*_kwh`, `sum_rain_24`, meteostanice `precipitation`): the day's max,
ignoring the first 30 min; `gauge` = daily min/max/avg. `grid_w` is signed
(+ export, − import). Tuya `open`, `total_kwh`, `Rain`, `sum_rain_1` are
stored in SQLite but not exported. `history.html` picks series by pattern
(indoor Netatmo module = the one with CO2).

### `data/mstodo.json`
```json
{
  "updated": "2026-06-15T10:00:00+00:00",
  "error": null,
  "list": "Vranov",
  "tasks": [
    {"title": "Koupit krmení", "due": "2026-06-16", "important": false}
  ]
}
```
Incomplete tasks from the Microsoft To Do list named by `MSTODO_LIST`
(default `Vranov`). `due` is a `YYYY-MM-DD` string or `null`; `important` is
`true` for high-importance tasks. Read only by `kiosk.html` (`fetchMsTodo`,
which sorts dated tasks first and flags overdue ones). The encrypted rotating
refresh token lives next to it as `mstodo_token.enc` (on the `data` branch
only). Only `index.html` shows To Do via the live browser OAuth flow instead.

All JSON files share the envelope: `updated` (ISO 8601 UTC string) and `error`
(null or error description string).

---

## Commit message conventions

Follows Conventional Commits in Czech:

```
feat: přidat novou sekci XYZ
fix: opravit chybu v načítání dat Growatt
chore: update school menu   ← bot commits (only on the data branch)
```

---

## Skills (`.claude/skills/`)

Project skills distilled from the recurring work in this repo. Claude loads them
automatically from their `description`; invoke one by name with `/<name>`.
`.claude/skills/README.md` has the full table.

| Skill | Covers |
|-------|--------|
| `kiosk-safari12` | Safari 12 / iPad Air 1 rules for `kiosk*.html` + compat linter |
| `dashboard-frontend` | Adding a section across all three frontends + parity check |
| `dashboard-data-source` | The six pieces of a data source (script, workflow, seed, secrets, frontend, docs) |
| `dashboard-actions-debug` | Diagnosing a failing workflow from logs + the gotcha catalogue |
| `dashboard-scraper-repair` | Repairing the school menu / event-plan scrapers |
| `dashboard-ship` | Pre-commit checks, Czech Conventional Commits, CLAUDE.md sync |

The three check scripts also run standalone — they are the only mechanical
verification this repo has:

```bash
bash .claude/skills/kiosk-safari12/scripts/check_compat.sh          # kiosk*.html vs Safari 12
python3 .claude/skills/dashboard-data-source/scripts/validate_data_json.py  # data/*.json shape
bash .claude/skills/dashboard-frontend/scripts/check_parity.sh      # feature in all 3 frontends
```

---

## No tests

There is no automated test suite. Validate changes by:
- Running Python scripts locally with the appropriate env vars set.
- Opening `index.html` directly in a browser (some fetch calls need a server
  for relative paths — use `python -m http.server` or VS Code Live Server).
- Checking GitHub Actions run logs for script errors.
