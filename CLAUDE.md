# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A single-user, fully local FastAPI service that (1) computes the daily NAV of a hypothetical
78-stock model index and (2) tracks the user's real positions against that index's target
weights. All state lives in one SQLite file (`portfolio.db`). No cloud services, no API keys.
Not a git repo. UI text and most user-facing strings are Simplified Chinese; code comments are
English. `README.md` is the user-facing manual (Chinese) and is the authority on intended
behavior — read the relevant section before changing anything it documents.

## Commands

Windows, `.venv/` already present. Use it explicitly rather than relying on activation:

```bash
.venv/Scripts/python.exe server.py
```

Serves http://127.0.0.1:8000 (page) and `/docs` (interactive API). Ctrl+C to stop.

Install/refresh deps:

```bash
.venv/Scripts/pip.exe install -r requirements.txt
```

**Run the tests before and after any change:**

```bash
.venv/Scripts/python.exe -m pytest tests/ -q
```

```bash
node --test tests/js/*.test.js
```

About 210 tests (140 Python, 70 JS), roughly a minute in total. Note the JS invocation: `node --test tests/js` (a bare
directory) fails under Git Bash with a confusing `Cannot find module` — pass the glob.

Backend tests substitute `db.DB_PATH` per test, which works only because `db.conn()` reads
the path at call time rather than capturing it at import. The API tests deliberately avoid
using `TestClient` as a context manager, since entering it runs the app lifespan and starts
the daily scheduler — making results depend on the time of day.

There is **no linter config**. Beyond the suite, the manual mechanism is mock mode:

```bash
MARKETDATA_MOCK=1 .venv/Scripts/python.exe server.py
```

Mock mode substitutes deterministic hash-derived prices/FX and unlocks `?day_offset=N` on
`/api/refresh`, which is the only way to exercise multi-day sequences (seeding, backfill,
year-turn rebalance) without waiting real days. Point it at a throwaway DB so you don't
pollute the real NAV series:

```bash
PORTFOLIO_DB=T:/tmp/test.db MARKETDATA_MOCK=1 .venv/Scripts/python.exe server.py
```

Typical single-scenario exercise (server running):

```bash
curl -X POST "http://127.0.0.1:8000/api/refresh?window=10&day_offset=-5"
```

Verify a live install: `curl http://127.0.0.1:8000/api/check_symbols`, confirm `healthy: true`.
(README's ⚠ section says the live Yahoo path was never verified against a real network. As of
2026-08-14 it has been: all 78 constituents and 6 FX pairs resolve, and a full live
fetch→persist→NAV cycle completes. The README text has not been updated.)

### Desktop app

Rebuild the frozen backend after **any** Python change — the Electron app runs the frozen copy
in preference to source:

```bash
.venv/Scripts/python.exe -m PyInstaller backend.spec --noconfirm --distpath build/backend --workpath build/pyinstaller
```

Run the shell in development (`desktop/main.js` falls back to `.venv` + `server.py` when no
frozen bundle exists, so the shell can be iterated on without re-freezing):

```bash
cd desktop && npm install && npm start
```

Build the Windows installer into `build/desktop-dist/`:

```bash
cd desktop && npm run dist
```

### Repository and releases

Public at `https://github.com/vansdardy/horizon-holdings-app`, `main` branch. Git Credential
Manager is configured system-wide and already holds credentials, so pushes work without setup.
`gh` is installed (2.97.0) and authenticated as `vansdardy`, so Releases can be created and
installers uploaded from here with `gh release create`.

**`portfolio.db` must never be committed.** It holds real positions and cost basis, and the
repository is public; git history preserves deleted files, so a single accidental commit is not
undoable by deleting it later. `.gitignore` covers `*.db`, `.env`, `build/`, `node_modules/`,
and `.venv/`. Run `git status` and read the list before any first commit in a new clone.

Release sequence: bump `desktop/package.json`, re-freeze the backend if **anything under
`static/` or `docs/` changed** (both are bundled into the frozen backend, so a frontend-only fix
still needs a re-freeze), rebuild the installer, verify the packaged build, update
`CHANGELOG.md`, commit, `git tag -a vX.Y.Z`, push both branch and tag, then attach the release
assets. The installer is never committed — 110 MB in history would burden every clone forever.

**A release must carry all three assets, not just the installer:**

```bash
gh release create vX.Y.Z "build/desktop-dist/Horizon Holdings Setup X.Y.Z.exe" "build/desktop-dist/latest.yml" "build/desktop-dist/Horizon Holdings Setup X.Y.Z.exe.blockmap" --title "..." --notes-file -
```

`latest.yml` is what `electron-updater` actually reads. Without it every installed copy checks,
finds nothing it understands, and reports "up to date" forever — silently, with no error
anywhere. The `.blockmap` lets the updater download only changed chunks. Auto-update is
configured by `build.publish` in `desktop/package.json`; `electron-updater` is a **runtime**
dependency and `node_modules/**/*` is named in `build.files`, because that array is an explicit
allowlist and anything absent from it silently vanishes from the packaged app.

## Architecture

Import order is load-bearing: `config` must be imported before anything reads `os.environ`,
because it populates env vars from `.env` at import time (`os.environ.setdefault`, so a real
env var always wins). `db`, `marketdata`, and `universe` each import `config` first for this
reason — keep that.

```
config.py       .env + env-var resolution, range validation (SystemExit on bad values)
universe.py     78 constituents: ticker -> {yahoo, ccy, exchange, sector, score, alts}
                target_weights() = score / sum(scores). Also NUMERAIRE / BASE_CCY constants.
marketdata.py   Yahoo (yfinance) or mock. Two independent pipelines: daily batched
                prices+FX, and quarterly per-ticker fundamentals.
db.py           All SQLite. Schema string + idempotent ALTER migrations in init().
index_engine.py Pure index mechanics on top of db: allocate / mark / update / simulate.
server.py       FastAPI app, all endpoints, the daily scheduler thread, static hosting.
static/index.html  Entire frontend: one file, inline data + CSS + JS, no build step.
static/vendor/  Chart.js + webfonts, vendored so the desktop app works offline.
backend.spec    PyInstaller --onedir freeze of the backend for the desktop app.
desktop/main.js Electron shell: supervises the backend process, tray, window.
```

### The desktop layer

**`desktop/preload.js` is the only bridge between the page and Electron**, and it exposes
exactly two named functions via `contextBridge` (`db:import`, `app:version`). Never expose
`ipcRenderer` itself — that hands the page every registered handler. The page uses
`window.desktop` being defined as its "am I in Electron?" test, so browser-only mode hides
the controls it cannot support. **Anything added to `desktop/` must also be added to the
`files` array in `desktop/package.json`**, or it works in dev and silently vanishes from the
installed app.

`desktop/main.js` holds no application logic — it supervises. Three things there are not
optional: a single-instance lock (two copies means two schedulers fetching the same day into
the same database), `taskkill /T /F` on quit (Windows does not reap a dead parent's children,
so an orphan keeps holding the port and the SQLite file), and a runtime-chosen free port
(8000 is frequently taken, including by a copy of this service started from a terminal).

**Packaging changes where paths point.** When frozen, the install directory is read-only and is
replaced wholesale on update, so nothing the user owns may live there. `config.FROZEN` gates
this: read-only bundled assets resolve from `sys._MEIPASS`, while the database, `.env`, and
backups go to a per-user directory that Electron passes in via `PORTFOLIO_DB` /
`PORTFOLIO_ENV_FILE` / `PORTFOLIO_DATA_DIR`. Running from source, every one of those paths
collapses back to the repo directory, so nothing about the old workflow changed. Electron also
sets `PYTHONIOENCODING=utf-8`, without which the backend's em-dashes and Chinese text come
back mojibake through the captured pipe.

**`ensureDatabase` behaves differently in the two modes, deliberately.** From source it copies
the repo's `portfolio.db` automatically; packaged, it cannot — the install directory has no
relationship to wherever the user kept their data — so it prompts with an import/start-fresh
dialog *before* starting the backend. Starting fresh is not a safe default for this app: with
no database and a launch after `FETCH_HOUR`, the scheduler immediately seeds a second,
discontinuous NAV series that looks entirely legitimate. An earlier version checked the repo
path in both modes and silently did nothing when packaged; this was caught only by running the
packaged build, which is why testing `win-unpacked/` and not just `npm start` matters.

**Two environment gotchas when rebuilding:**

- `electron-builder` downloads a `winCodeSign` bundle containing macOS `.dylib` symlinks, and
  extracting symlinks on Windows needs a privilege normal accounts lack — the build dies with
  "Cannot create symbolic link" even though nothing is being signed. Fix without changing
  system settings: extract the cached archive yourself, minus the macOS tree, into the
  deterministic cache path `%LOCALAPPDATA%\electron-builder\Cache\winCodeSign\winCodeSign-2.6.0`
  (`7za x <cached>.7z -o<that path> '-xr!darwin'`). `rcedit-x64.exe` from that bundle is what
  embeds the app icon, so skipping signing wholesale would cost the icon.
- Node may not be on `PATH` in an already-running shell after install; prepend
  `/c/Program Files/nodejs`.
- **Smart App Control is ENFORCED on this machine** (`HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy`
  → `VerifiedAndReputablePolicyState = 1`). It blocks the packaged
  `Horizon Holdings.exe` outright — "An Application Control policy has blocked this file",
  logged in `Microsoft-Windows-CodeIntegrity/Operational`. This is not a build defect and
  there is nothing in the code to fix. The verdict is per build — it rates the bytes of an
  unsigned binary — so it can land on **any** unsigned executable, including the PyInstaller
  `horizon-backend.exe` (blocked for the first 1.15.3 build, "Permission denied" from bash) and
  the installer (v1.14.0). **Run the frozen backend from `build/backend/` before packaging**: if
  it is refused, re-freeze for different bytes rather than ship a binary this machine — the
  user's own — will not run. `npm start` (Electron's own signed binary plus the frozen backend)
  remains a full test path for everything except the `app.isPackaged` branches.
  **Never turn Smart App Control off or on yourself — it is the user's decision.** (On older
  Windows 11 builds turning it off was irreversible without reinstalling Windows; on this
  machine's 26H2, build 26300, it can be switched back on — the user did exactly that on
  2026-12-14 to install a blocked v1.17.0, `SAC_PreviousState` 0 → `VerifiedAndReputablePolicyState`
  1.) Verdicts on new builds can also turn against this project for a while: that day it refused
  the 1.17.0 installer, three fresh backends and three installer builds in ten minutes, while
  binaries it had already allowed kept running. Rebuilding for fresh bytes did not help then.
  Files installed while it was off are still checked on every launch once it is back on; the
  1.17.0 binaries passed. electron-builder's NSIS step runs an intermediate installer during the
  build, so a refusal can also fail `npm run dist` itself with `spawn UNKNOWN`.

### Two currencies, not one

`NUMERAIRE = "USD"` is the internal arithmetic unit, chosen because Yahoo's FX pairs
(`CHFUSD=X`) quote USD-per-unit. `BASE_CCY` (default CHF, configurable) is the *reporting*
currency the NAV is denominated in. They stopped being the same thing when BASE_CCY became
configurable — code that conflates them is a bug. Specifically: the `fx` table never contains
a row for USD; completeness checks must be written against `NUMERAIRE`, and any place needing
the base currency must additionally require `BASE_CCY`'s rate (see `need_ccy` in
`run_daily_update`). `nav_history` stores both `nav_usd` and `nav_base`/`base_ccy`.

**A seeded index cannot change denomination.** `index_engine.update` refuses to proceed if
`meta.index_base_ccy` disagrees with the configured `BASE_CCY`, and an index seeded before this
feature existed (inception set, no currency tag) is treated as USD rather than assumed safe.
The only escape is `POST /api/reset_index?confirm=true`, which clears NAV/holdings/cash but
deliberately preserves prices, FX, and user positions.

### Invariants in the daily update path

`server.run_daily_update` is the core job; each of these choices is deliberate and documented
in-place. Preserve them:

- **Raw market data is persisted before valuation.** If NAV math throws, the day's prices are
  still banked.
- **Every quote is stored under the session it actually traded in**, never stamped with
  "today". Exchanges have different holidays; re-dating stale quotes would fabricate price
  history. Consequence: a closed market produces no new row that day, and valuation uses
  `db.prices_asof(d)` (forward-fill of the latest close ≤ d) for all 78 names.
- **Missing price on a held position ⇒ no NAV row at all.** `index_engine.StaleValuationError`
  propagates to a 409. Valuing a real holding at zero silently understates NAV; a gap in a
  multi-decade series is far cheaper than a wrong number.
- **Backfill is automatic.** Each fetch pulls a ~10-day window (`FETCH_LOOKBACK`); every session
  in it without a NAV row is computed in chronological order. Sessions that can't be valued go
  into `skipped_sessions` with a reason rather than aborting the run.
- **First-ever run seeds at the newest session only**, not the oldest bar in the window — FX and
  equity series don't start on the same day, and pre-inception backfill is meaningless.
- **Everything is in the current share basis.** A split multiplies index share counts by the
  ratio and divides that constituent's archived closes by it (`db.apply_split`, one transaction),
  so any past session re-marks to the same value. Detection is `server._apply_splits`, comparing
  Yahoo's re-sent history with the archive; it must run *before* the fetch is persisted. Tokyo
  splits are adjusted by Yahoo a session before the split record appears — the 2026-09-29
  8035.T/8766.T splits went unhandled for three weeks and understated NAV by 2.2%.
- **Past sessions are valued against the dividend book *as of that date*.** `dividend_book_asof`
  rebuilds it from `dividend_events`; the running totals (`dividend_holdings`/`dividend_cash`/
  `dividend_pending`) describe only now, and reading them for a backfill or revision credits a
  past day with later income. The two must agree exactly for today — tests assert it.
  A rebalance absorbs only cash that has arrived or will never be dated; a payment whose pay
  date falls after it carries into the new period (`db.dividend_events_booked`,
  `db.clear_dividend_state`), and anything that counts the book must use that same membership.
- **`nav_history.rebalanced` marks where the dividend ledger restarts**, so it must never be
  cleared: `upsert_nav` keeps a set flag (`MAX`). A same-day re-run of `update()` used to erase it,
  including the seed's.
- **Dividends are accrued independently of NAV backfill.** Yahoo publishes some days late; any
  unrecorded payment in the window is booked on the shares held going into its ex-date, and the
  affected NAV points are restated (`restate_series`). KO, UNH, AMT and NTR.TO were lost in
  September 2026 when accrual only happened while computing a session's own NAV.
  A weekly sweep (`DIVIDEND_SWEEP_DAYS`, 120) catches Japanese interim dividends Yahoo adds only
  once the amount is set, weeks later. **No reconciliation may book before `meta.dividends_since`**
  (when reinvestment began on that database): the series before it is price-only by the user's
  decision, and a 120-day lookback once tried to book 17 pre-feature payments.
- **Weekday NAV points are provisional on FX until Friday.** The 18:00 fetch reads FX bars still
  trading (the FX week closes Friday 17:00 ET), and the next fetch overwrites the archive with
  the final rate. `run_fx_revision`, called from the scheduler only, re-marks everything after
  `meta.fx_revised_through` once per week; the days before a rebalance are finalised just before
  it (`_revise_fx` in `run_daily_update`), because no re-mark can cross a rebalance. Measured
  drift: up to ~0.5% in CHF on weekdays, Fridays exact. `restate_series` compares **both**
  `nav_usd` and `nav_base` — a base-currency rate change alone barely moves the former.
- **Every seed and rebalance records its allocation in `index_periods`/`index_period_cash`**
  (`db.record_index_period`), with the split seq in force; `index_holdings` only describes now.
  `index_engine.region_series` values each region (by company *domicile*, `universe.region`) from
  those periods, chain-linked in the **reporting currency** and measured on the holdings going
  *into* a rebalance, so reallocation never steps a line. Its `max_gap` against published NAV is
  ~0 except on the Aug 13 – Sep 10 points left as first published.
- **Display currency is a lens, never a denomination.** `/api/nav` returns `display.fx` (per-day
  rates for `DISPLAY_CCYS`); the page converts `nav_usd` itself and shows the fund's own currency
  from the stored figures, untouched. `region_series(ccy)` chains in the requested currency.
- **Fundamentals fetched within `SPLIT_SETTLE_DAYS` (21) after a split are refetched once the
  window passes** (`server._fundamentals_fetched_mid_split`). Yahoo adjusts price and per-share
  EPS/dividend at different times: the 2026-10-01 fetch recorded 8766.T at a P/E of 1.9. A split
  *after* a fetch is harmless — P/E and yield are ratios read in one basis.

### State lives in `meta`

`meta` is a key/value table doing real work; the key names carry semantics. Notably
`last_scheduled_date` is tracked separately from `last_fetch_date` so a manual morning refresh
cannot cancel that evening's scheduled close-price run. Others: `inception_date`,
`last_rebalance_year`, `index_base_ccy`, `last_fetch_error`, `consecutive_failures`,
`last_fundamentals_quarter`.

### Ticker keys vs Yahoo symbols

The dict key in `UNIVERSE` (e.g. `SAP`, `RO.SW`) is the app's internal identity and the value
stored in every table. `yahoo` is the request symbol and may differ. Fetching is two-phase on
purpose: primaries first, and `alts` are requested only for the ones that came back empty —
requesting known-retired fallbacks daily would print a permanent false "possibly delisted"
alarm. When an internal key must change, add it to `db.TICKER_RENAMES`; `db.init()` migrates
prices, index holdings, user positions, and the edit log, handling PK collisions.

### Fundamentals are a separate, slower pipeline

P/E, dividend yield, and beta come from `yf.Ticker(sym).info` — one HTTP round-trip per symbol,
so ~78 requests, versus one batched request for all prices. Gated to once per calendar quarter
via `meta.last_fundamentals_quarter`; the scheduler checks daily but `run_fundamentals_update`
short-circuits. `?force=true` bypasses the gate.

Two hard-won rules in `fetch_fundamentals_live`: derive dividend yield from
`dividendRate / price` (same-unit division, no percent-vs-fraction ambiguity) rather than
trusting Yahoo's precomputed `dividendYield`; and **plausibility bounds are per-field** — a
rejected field falls back to the static estimate and must not carry a "live" badge, and must
not cost the other fields on the same row their badges. `pe_type` (`trailing`/`forward`/
`computed`) is stored and displayed because the two can differ by multiples.

### Frontend

`static/index.html` is a single file with no build step; `server._find_index()` also accepts a
flat `index.html` next to `server.py`, and renders a self-explaining HTML page (not an error)
when neither exists. `API` is `''` when served over HTTP and `http://127.0.0.1:8000` when opened
via `file://` (CORS regex in `server.py` permits `null`/`file://`/localhost origins only).

Two things to know before editing it:

- **`const DATA` near the top of the second `<script>` is a hand-maintained mirror of
  `universe.py`**, including the precomputed `w` weight and the *static fallback* `pe`/`dy`/
  `beta` estimates that exist nowhere else in the codebase. Changing the universe, scores, or
  weights in Python requires updating `DATA` too, or the page and API will disagree.
- **Code that runs during the script's first pass must not use a `const` declared further
  down** (`$` is at ~line 1245; `renderValueMap()` and others are called long before). It
  throws "Cannot access before initialization" and silently stops every later section from
  rendering. `page-integrity.test.js` checks the top-level calls for this.
- Chart.js and the webfonts are vendored under `static/vendor/` and referenced **relatively**
  (`vendor/chart.umd.min.js`), so the same tag resolves whether the page is served at `/` or
  opened straight from disk. `server.py` mounts `/vendor` to make the served case work — that
  mount is not redundant with `/static`. The no-op Chart stub is still there as a safety net:
  the page is one long script block, so a single `Chart` ReferenceError would kill the tables
  and positions UI too. Keep new chart code tolerant of the stub.

## Conventions

- Comments here explain *why* a non-obvious choice was made, frequently citing a real bug that
  motivated it. When changing such code, update the reasoning rather than deleting it.
- Numeric input from the user is treated as untrusted even after it's in the DB: `/api/positions`
  re-validates stored `shares`/`avg_cost` for finiteness and sign before computing.
- Backups must go through SQLite's online backup API (`db.backup_to`, `POST /api/backup`).
  The DB runs in WAL mode, so `cp portfolio.db` while the service is running can silently drop
  committed transactions.

### Never read the database file while the app is running

**While the app holds `portfolio.db` open, every file-level read of it is unreliable — size and
content, not just mtime.** Windows defers directory metadata updates for open handles, so other
processes see the last flushed length. SQLite derives the database size from the file length, so
a reader gets a *truncated, internally consistent, older* database: it opens cleanly, passes
`PRAGMA integrity_check`, and silently reports state from whenever the metadata was last flushed.
There is no error to notice.

This has now cost three separate debugging sessions. The third was the worst: a read of the live
file reported **1 NAV point dated Aug 14** while the backend, at the identical path, reported
**22 points through Sep 11** and a file 155 KB larger. That nearly led to "your database is
missing a month of history", and a backup taken through that view was written to the data
directory named as though it were a pre-upgrade snapshot — restoring it would have destroyed the
real series. Opening read-only does not help; `?mode=ro` and a plain read-write connect return
the same stale view.

So, when the app may be running:

- **Ask the API, not the filesystem.** `GET /api/status` (`nav_points`, `last_fetch_ok`,
  `latest_price_date`, and `config.PORTFOLIO_DB` — the path actually in use), `GET /api/archive`
  (`db_path` and the true `db_size_bytes`), `GET /api/nav`, `GET /api/export`.
- **Back up with `POST /api/backup`**, which runs inside the process that owns the handle. The
  file it writes is safe to read directly, because nothing holds it open.
- **Cross-check before believing a file read.** `db_size_bytes` from `/api/archive` against the
  size on disk is the cheapest tell; if they disagree, the filesystem view is stale and every
  conclusion drawn from it is void.
- **Find the port first** — it is chosen at runtime, so hardcoding 8000 finds nothing or, worse,
  a different instance:
  `Get-NetTCPConnection -State Listen | ? { $_.OwningProcess -eq (Get-Process horizon-backend).Id }`
- The frozen backend takes ~10 s to start. "No `horizon-backend.exe` running" a moment after
  launch means it is still booting, not that it failed.
- Scheduler failures back off and retry within the same day and surface via
  `/api/status.last_fetch_error`; a fundamentals failure is explicitly non-fatal and must never
  block the price/NAV update.
