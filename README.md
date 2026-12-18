<div align="center">
  <img src="frontend/public/icon.png" alt="Logo" width="128">
  <h1>Cracked Oura × RingLink</h1>
  <p><b>Read your Oura Ring 4 directly over Bluetooth LE — no account, no cloud, no subscription — and see everything in a local dashboard.</b></p>
</div>

---

## What it is

A desktop app that shows the data from your own Oura Ring 4 without Oura's
app, account or cloud. A small Python program talks to the ring over
Bluetooth through a USB dongle, decodes what the ring has stored, and loads
it into a SQLite database on your computer. An Electron window (React
frontend, FastAPI backend on `127.0.0.1:8000`) draws the dashboard. An
optional chat analyst can answer questions about the data using your Claude
subscription.

Three parts, which you can set up separately:

- **Dashboard** (`frontend/` + `backend/`): used on Windows and macOS;
  it builds and its tests pass on Linux. Without a ring you can still load
  an Oura cloud export ZIP.
- **Ring link** (`ringlink/`): needs an nRF52840 dongle and, today, Windows.
- **Tests**: need no ring, dongle or login; CI runs them on Linux and
  macOS.

Licence: not yet chosen (see [Licensing](#licensing--disclaimer)).

This is **not** a plain fork of Cracked-Oura. It is a new project that combines
**three open-source codebases plus substantial original work** into one fully
local pipeline:

```
Oura Ring 4 ──BLE──▶ nRF52840 dongle ──▶ ringlink/ (Python)          ──▶ SQLite ──▶ Electron dashboard
                     (Nordic connectivity   drain → decode → export       data             (frontend/ + backend/)
                      firmware, serial)     → ingest                      folder
```

Your health data never touches Oura's cloud. You don't need an Oura account,
an internet connection, or a subscription — just the ring you own and a ~$10
Nordic dongle.

## What this project is built from

| Component | Origin | What it contributes |
|---|---|---|
| `frontend/`, `backend/` | **[EIrno/Cracked-Oura](https://github.com/EIrno/Cracked-Oura)** (fork base) | Electron/React dashboard, FastAPI backend, SQLite ingestion (`OuraParser`), widget system, chat UI |
| `ringlink/openring/` | **[LogosIsLife/open_ring](https://github.com/LogosIsLife/open_ring)** (GPL-3.0, vendored) | Ring 4 inner-TLV framing, 50+ record decoders, event enums, the ~720-line PROTOCOL.md this pipeline is built against |
| Protocol reference | **[Th0rgal/open_oura](https://github.com/Th0rgal/open_oura)** | First public documentation of the local BLE conversation (GATT UUIDs, AES-128/ECB auth handshake + known-answer vector, frame format, event-drain loop) |
| Everything else in `ringlink/` + backend/frontend extensions | **Original work in this repo** | See below |

Full credits and licensing details: **[ATTRIBUTION.md](ATTRIBUTION.md)** and
`ringlink/openring/NOTICE.md`.

### Original work in this repo

- **`ringlink/oura_ring.py`** — a from-scratch Python BLE client for the
  Ring 4, driving an **nRF52840 USB dongle** as a BLE central via
  `pc-ble-driver-py` (the native Windows BLE stack is not used at all).
  Handles scan, pairing/bonding, key install, AES-ECB app auth, clock sync,
  and the cursor-advance history drain.
- **`ringlink/decode_events.py`** — decode → export → ingest pipeline: raw
  frames → typed records with resolved UTC timestamps → Oura-cloud-export
  format CSVs → the upstream `OuraParser` ingests them unchanged into SQLite.
- **`ringlink/ring_analysis.py`** — turns the ring's raw sleep-night frames
  into full Oura-style summaries, computed 100% locally every night:
  - **sleep sessions** from the ring's own bedtime window (`0x76`) + 30 s
    sleep-period frames (`0x6a`: HR, breath, motion, sleep state),
  - a **4-stage hypnogram** (deep/light/REM/awake — heuristic staging over
    the ring's classifier, motion, and breath variability; validated
    physiologically plausible on real nights),
  - **HRV (RMSSD)** from the beat-to-beat IBI stream (`0x60`) merged with the
    ring's own 5-min HRV pairs (`0x5d`), lowest/average HR, breath rate,
    sleep skin temperature (`0x75`),
  - **Sleep + Readiness scores with all contributors** (structure follows
    the on-phone ecore engine documented by open_oura; curve points are our
    own honest approximations, refined against rolling baselines in
    `baselines.json`),
  - **daily activity** (calories, MET, activity classes) from the ring's
    per-minute MET samples (`0x50`).
  Personal tuning lives in `ringlink/profile.json` (age, weight, sleep need;
  gitignored).
- **`ringlink/ring_daemon.py`** — a **persistent connection daemon**, the
  architecture the ring firmware expects (the official app holds the link
  24/7): connect once, flush/drain every 20 s, auto-ingest every 5 min,
  hourly time-sync, reconnect backoff, and a dongle USB-reset ladder for
  wedged transports. Status heartbeats go to `ring_status.json`.
- **`ringlink/sync_ring.py`** + **`install_task.sh`** — one-shot sync
  fallback (skips itself while the daemon is alive). The Windows Scheduled
  Task (`RingLocalSync`, every 15 min via `sync_dashboard.sh`) acts as a
  **watchdog** that restarts the daemon if it died.
- **Ring status in the dashboard** — new backend endpoints
  (`GET /api/ring/status`, `POST /api/ring/sync`) and a header widget
  (`RingStatus.tsx`): colored dot, battery %, last-sync age, "Sync now".
  Indicator states: **green** = live link / recently synced · **pulsing
  yellow** = actively transferring · **steady blue** = waiting for the
  ring's radio (it naps between advertising waves while worn — dock the
  ring ~5 s for an instant catch; buffered data back-fills) · **amber** =
  last sync is getting old · **red** = pipeline down (daemon dead / dongle
  wedged).
- **Manual tags & workouts + local resilience** — Settings → Log lets you
  tag sleep/lifestyle events (caffeine, alcohol, stress, naps…) and log
  workouts; calories are estimated from your recorded heart rate over the
  workout window (Keytel formula, profile-aware). Resilience levels appear
  automatically once ≥3 nights of baselines accumulate.
- **AI analyst on Claude subscription OAuth** — replaced the upstream
  Ollama/LangChain agent with a direct Anthropic tool-use loop using the
  PKCE subscription OAuth flow (`backend/src/claude_auth.py`) — no API key.
- **Removed upstream's cloud automation** — the Playwright-driven Oura-cloud
  login/export scraper is gone (`automation.py`, `/api/automation/*`, the
  scheduled cloud-sync worker, and the login/OTP settings UI). The ring is
  the data source; the only cloud-adjacent path left is the optional manual
  ZIP import for historical exports (`POST /api/ingest/zip`, see
  [Run](#run)).
- **Empirical Gen-4 findings** (not documented anywhere else we found):
  - The ring accepts a new auth key (`24 10 <key>`) **only on the very first
    connection after a factory reset**; any earlier connection — even a
    read-only battery probe — consumes the window (`25 01 01` refused).
  - Awake heart rate arrives as `0x80` green-IBI quality records (7× 11-bit
    IBI), not only the `0x5d`/`0x60` rest-mode records.
  - Plus dashboard fixes: timezone-correct date windows, °F/local-naive
    export convention matching Oura's own export, 12-hour times, widget
    label/gauge fixes, and three provisioned dashboards
    (`ringlink/configure_dashboard.py`).

---

## Hardware requirements

- **Oura Ring 4** (yours, physically on hand — pairing requires a factory
  reset via the charger ritual).
- **Nordic nRF52840 USB dongle (PCA10059)**, flashed with Nordic's
  `connectivity_4.1.4_usb_with_s132_5.1.0` firmware (ships inside the
  `pc-ble-driver-py` wheel; `ringlink/flash_dongle.sh` flashes it after you
  press the dongle's RESET button to enter the DFU bootloader).
- Windows + Git Bash for the ring link itself (see [Platform](#platform);
  the dashboard, API and decode pipeline also run on macOS and Linux).

> A plain USB Bluetooth adapter is **not** enough for this code path — the
> client speaks the Nordic connectivity serial protocol, not the OS BLE stack.

## Platform

What runs where today:

| Part | Windows | macOS | Linux |
|---|---|---|---|
| Dashboard: `frontend/` (`npm ci`, `tsc`, `vite build`) | yes (dev machine) | yes, checked | CI job (ubuntu-latest) |
| API: `backend/` (FastAPI + SQLite, Python 3.13) | yes (dev machine) | yes, checked | CI job (ubuntu-latest) |
| `ringlink/` decode, export and analysis (`decode_events.py`, `ring_analysis.py`) | yes | yes, unit tests | yes, unit tests |
| `ringlink/` BLE client and daemon (`oura_ring.py`, `ring_daemon.py`, `sync_ring.py`) | yes, with the nRF52840 dongle | not tested | not tested |
| Scheduled Task, dongle reset and flash helpers (`install_task.sh`, `install_dongle_reset_task.sh`, `*.ps1`, `flash_dongle.sh`, `sync_dashboard.sh`) | yes (Git Bash + PowerShell) | no | no |

Notes:

- The npm scripts use POSIX shell syntax. On Windows, point npm at Git Bash
  once in your own user config:
  `npm config set script-shell "C:\Program Files\Git\bin\bash.exe"`.
  The repo's `frontend/.npmrc` no longer sets it, so macOS and Linux work
  with npm's defaults.
- The backend's data folder differs per OS; see
  [Where your data is kept](#where-your-data-is-kept).
- Python interpreters are found per OS: `<venv>/Scripts/python.exe` on
  Windows, `<venv>/bin/python` elsewhere (`backend/src/pyexe.py`,
  `ringlink/pyexe.py`). Overrides: `RINGLINK_PYTHON` for the "Sync now"
  button (default `ringlink/venv310`), `CRACKED_OURA_PYTHON` for
  `decode_events.py ingest` and the Electron dev backend (default
  `backend/venv`). Without `venv310` or `RINGLINK_PYTHON` the app shows no
  ring indicator and no Sync button; without the backend venv or
  `CRACKED_OURA_PYTHON` the ingest stops with a message. Only the Electron
  dev backend falls back to `python3` (`python` on Windows) on PATH. The
  ring link commands below use the Windows layout; on macOS and Linux it
  would be `./venv310/bin/python`.
- The shell helpers (`sync_dashboard.sh`, `flash_dongle.sh`,
  `install_*task.sh`) and the USB dongle reset stay Windows-only; elsewhere a
  wedged dongle has to be replugged by hand.
- Tests: see [Tests](#tests). CI covers Linux and macOS; on Windows only
  the sync lock and key-file tests.

## Set up

You need:

- Git, and Node.js 22.12 or newer with npm (CI uses 22; Vite and Vitest
  need 22.12).
- Python 3.13 for the backend.
- For the ring link only: Windows with Git Bash, Python 3.10 (the dongle
  driver, `pc-ble-driver-py` 0.17.0, has no wheels for newer Pythons), and
  the hardware above.

All commands run from the repo root unless they say otherwise. The
macOS/Linux form comes first; on Windows use `backend/venv/Scripts/python.exe`
where it says `backend/venv/bin/python`.

### 1. Backend (Python 3.13)

The Electron app looks for exactly `backend/venv`.

```bash
python3.13 -m venv backend/venv          # Windows: py -3.13 -m venv backend/venv
backend/venv/bin/python -m pip install -r backend/requirements.txt
```

### 2. Frontend

```bash
cd frontend
npm ci
cd ..
```

On Windows, first point npm at Git Bash, since the npm scripts use POSIX
shell syntax (see [Platform](#platform)).

### 3. Ring link (Windows, optional)

Skip this if you only want to look at an imported Oura export.

```bash
cd ringlink
py -3.10 -m venv venv310
./venv310/Scripts/python.exe -m pip install -r requirements.txt

# Only for flashing the dongle (once): nrfutil in its own venv, and the
# firmware package copied out of the pc-ble-driver-py wheel.
py -3.10 -m venv nrf310
./nrf310/Scripts/python.exe -m pip install -r requirements-flash.txt
mkdir -p firmware
cp venv310/Lib/site-packages/pc_ble_driver_py/hex/sd_api_v5/connectivity_4.1.4_usb_with_s132_5.1.0_dfu_pkg.zip firmware/
```

## Run

### The dashboard

```bash
./start_dashboard.sh
```

This runs `npm run dev` in `frontend/`: Vite serves the UI on
`localhost:5173`, Electron opens a window on it and starts the backend
(`backend/venv`'s Python, `uvicorn` on `127.0.0.1:8000`). Close the window
to stop. The first start creates the data folder (see
[Where your data is kept](#where-your-data-is-kept)).

Without a ring, load the ZIP from Oura's own data export while the app is
running. The Settings screen has no import button (it was removed), so use
the API:

```bash
curl -F file=@/path/to/oura-export.zip http://127.0.0.1:8000/api/ingest/zip
```

The answer's `skipped_rows` names each file that had rows left out and how
many, for example `{"temperature.csv": 2}`. A row is left out when a value
its table cannot do without is blank or unreadable: the timestamp or bpm of
a heart-rate row, the timestamp or reading of a temperature or battery row,
the day of a daily summary (activity falls back to its timestamp), sleep
session or cardiovascular age, the timestamp of a daytime stress reading,
and a row that does not parse at all. Oura writes some `dailyactivity.csv`
and `sleepmodel.csv` files with the first columns missing from every row;
when the first row is short like that, every row is read shifted right by
the columns the first row lacks. A row shorter than the first is read the
same way, its last columns empty. A row of the header's length is read as
it is. Any other row (longer than the first but shorter than the header,
or longer than the header) is left out, since which columns it lacks is
unknown. When such rows outnumber the rows read, the first row is likely
cut short and the file fails instead. A
value a table can do without but cannot read (a number too large for the
database, a date before year 1) is stored empty and the row goes in. Two blanks get a default instead: a heart-rate
row without a source is stored with source `""`, and a workout or
meditation session without a day takes the local date of its start (it is
left out only when the start is blank too). The rest of the file still goes
in; a file that fails anyway is named in the error, and nothing of it is
kept (rows from an earlier import keep their values). Some files are stored
merged, one row per day: `dailysleep.csv` with `sleeptime.csv` and
`dailyspo2.csv`, `dailyreadiness.csv` with `dailystress.csv`. When one file
of such a group cannot be read, the others wait too and are named in the
error, so the days already stored keep every column. `daytimestress.csv`
fills the stress readings of the days `dailyactivity.csv` gives; importing
`dailyactivity.csv` leaves a stored day's readings as they are, so the two
go in apart and a failed `daytimestress.csv` blanks none of them. A file
of these that an export leaves out, or that has no rows or no `day` column,
leaves its columns on the stored days as they were.

Importing the same export again adds nothing: each row has an id and is
updated in place. A row the export gives without an id (a line one field
short of a header that starts with `id`, or a blank id) gets one made from
its own text, so it keeps that id; identical lines of that kind are stored
once. Older versions gave a random id at every import to lines one field
short, and to blank-id rows of `dailysleep.csv`, `dailyreadiness.csv`,
`dailyactivity.csv` and `dailyresilience.csv`. So the first import with this
version into a database an older version filled gives those rows their new
ids. The daily tables hold one row per day, so there the stored day is
updated in place and only its id changes. The tables keyed by id (workouts,
meditation sessions, tags, sleep periods, ring configuration) add those rows
once more, and the copies with the old random ids stay until deleted.
Imports after that add nothing.

To run the backend alone, without Electron:

```bash
backend/venv/bin/python -m backend.src.api.main     # API on http://127.0.0.1:8000
```

If `frontend/dist` exists (`cd frontend && npx vite build`), the same server
also serves the dashboard at `http://127.0.0.1:8000/` in a browser.

### The ring link (Windows)

```bash
cd ringlink

# 0. Once: flash the dongle. Press its RESET button first (red LED pulses).
./flash_dongle.sh

# 1. Once: pair with a freshly factory-reset ring.
#    Pairing must be the FIRST connection after the reset completes.
./venv310/Scripts/python.exe oura_ring.py pair     # writes oura_key.hex; back it up, never commit it

# 2. Start the persistent daemon, and optionally the watchdog task that keeps it alive
./sync_dashboard.sh                                 # starts ring_daemon.py (PID lock, idempotent)
./install_task.sh                                   # Scheduled Task "RingLocalSync", every 15 min
```

The daemon drains the ring every 20 s and loads new data into the database
every 5 min, using `backend/venv` for the load. The dashboard's ring
indicator shows sync freshness and battery, with a "Sync now" button.
The first decode writes `ringlink/profile.json` with defaults (age 30,
80 kg, 178 cm, male, 8 h sleep need, 500 kcal activity target); edit it to
match you, since the scores and calorie estimates use it.

### Useful ringlink commands

```bash
./venv310/Scripts/python.exe oura_ring.py scan      # BLE scan (Oura highlighted)
./venv310/Scripts/python.exe oura_ring.py info      # firmware / serial / battery
./venv310/Scripts/python.exe oura_ring.py events    # drain history → events.jsonl
./venv310/Scripts/python.exe decode_events.py ingest  # decode + export + import into the DB
./venv310/Scripts/python.exe sync_ring.py           # one-shot sync (only if the daemon is stopped)
tail -f daemon.log                                  # watch the live daemon
cat .daemon.lock                                    # daemon PID
touch soft_reset.request                            # clean ring reboot via the connected daemon
```

Only one one-shot sync runs at a time. A run holds an OS file lock on
`ringlink/.sync.flock` (flock on macOS and Linux, `msvcrt.locking` on
Windows) until it exits; the OS releases it if the run crashes or is
killed, so a dead run never blocks the next one, and two runs that start
together cannot both get it. A run that hangs shows as an error after 4
minutes without a status update ("no heartbeat"), and a run still going
after 30 minutes stops itself, frees the lock and says so in the
indicator; the next scheduled sync carries on from the saved cursor. Older versions left a `.sync.lock`
folder, which can be deleted.

Working notes live in `docs/notes/`: `ringlink-HANDOFF.md` is the
engineering log (protocol notes, failure modes, gotchas) and
`SESSION-HANDOFF-2026-07-21.md` is a snapshot of the operational state on
that date (daemon architecture, environment gotchas, open work).

## Network: what listens and what goes out

- The backend listens on `127.0.0.1:8000` only, in every way it is started
  (Electron dev, the packaged app, `python -m backend.src.api.main`). It is
  not reachable from other machines on your network. It has no login, so
  any program or user on your own computer can read it.
- The Vite dev server (`npm run dev`) listens on `localhost:5173` only.
- A browser can reach `127.0.0.1` from any website, so the backend checks
  every request before it runs: a request that carries an `Origin` header
  must come from the app's own pages (`localhost`/`127.0.0.1` on ports
  5173 and 8000), and the `Host` header must be `localhost`, `127.0.0.1`
  or `[::1]` on port 8000. Anything else gets 403, so another website can
  neither read your data nor make the backend act (sign you out of
  Claude, upload a ZIP), and a DNS-rebinding page is refused by its host
  name. Requests with no `Origin` (the packaged app, `curl`, the ringlink
  scripts) pass, which is also why any program on your computer can use
  the API. Add origins with `CRACKED_OURA_CORS_ORIGINS` (comma-separated)
  if you need to.
- No GET route changes data, and it has to stay that way: a link or
  image on another website makes the browser send a GET with no
  `Origin`, which passes the check (the page still cannot read the
  answer). `tests/test_local_only.py` pins the list of GET routes and
  sends every other route a foreign `Origin`.
- Nothing goes out unless you use the AI analyst. Signing in talks to
  `claude.ai` and `console.anthropic.com`; each question goes to
  `api.anthropic.com`, together with the database schema and the rows the
  analyst's read-only SQL queries return (up to 200 rows per query). Do
  not use the analyst if your health data must stay on your machine.

## Where your data is kept

**Data folder** (database, settings, log, Claude sign-in):

| OS | Folder |
|---|---|
| Windows | `%APPDATA%\CrackedOura` |
| macOS | `~/Library/Application Support/CrackedOura` |
| Linux | `~/.local/share/CrackedOura` |
| any | `$CRACKED_OURA_DATA_DIR` if set |

If the folder cannot be created there, the backend uses `~/.cracked_oura`.
Nothing is created until the app starts.

| File | What | Mode on macOS/Linux |
|---|---|---|
| the folder itself | | `0700` (owner only). Created that way; an existing default folder with a looser mode is narrowed to `0700` at start. A folder you chose with `CRACKED_OURA_DATA_DIR` that already exists keeps its mode. If the mode cannot be changed, the folder is kept as it is and the log says why. |
| `oura_database.db` | all health data (SQLite) | your umask, usually `0644`, protected by the folder |
| `oura_config.json`, `oura_dashboard.json` | settings and dashboard layout | umask, as above |
| `backend_debug.log` | backend log | umask, as above |
| `claude_oauth.json` | Claude access and refresh tokens | `0600`, also tightened at start if looser; if that fails the app still starts and logs a warning |

**Electron log:** the app also appends a debug log to
`cracked_oura_electron_debug.log` in your Documents folder (file paths,
startup steps, and in the packaged app the backend's console output). Mode
is your umask.

**Ring link files** stay in `ringlink/` inside your checkout, all
gitignored:

| File | What | Mode on macOS/Linux |
|---|---|---|
| `oura_key.hex` | the key that unlocks your ring | `0600` |
| `ring_bond.json` | Bluetooth bond keys | `0600` |
| `events.jsonl`, `events.archive.jsonl`, `decoded_events.jsonl`, `battery_log.jsonl`, `export/` | raw and decoded ring data | umask |
| `profile.json`, `baselines.json` | your profile and nightly baselines | umask |
| `ring_status.json`, `daemon.log`, `sync.log`, lock and request files | runtime state and logs | umask |

Key files written by an older version keep their old mode; run
`chmod 600 ringlink/oura_key.hex ringlink/ring_bond.json` once. Keep the
checkout in a folder only you can read. On Windows the modes above do not
apply; the files rely on your user profile's permissions.

---

## Repo layout

```
frontend/    Electron + React + TypeScript + Tailwind (upstream base + fixes)
backend/     FastAPI + SQLite (+ /api/ring/*, Claude OAuth analyst)
ringlink/    The BLE pipeline: client, vendored decoders (GPL-3.0), sync, task installer
docs/notes/  Engineering log and session handoff notes
tests/       pytest suite on synthetic frames and temp folders (no ring needed)
```

## Tests

The tests need no ring, dongle or login. After the setup steps above, from
the repo root:

```bash
# Backend and ring link (Python 3.13; dev requirements add mypy and its stubs)
backend/venv/bin/python -m pip install -r backend/requirements-dev.txt
backend/venv/bin/python -m pytest -q
backend/venv/bin/python -m flake8 --select=F --extend-exclude ringlink/openring backend/src ringlink tests
backend/venv/bin/python -m mypy
backend/venv/bin/python -m mypy --python-version 3.10 ringlink

# Frontend
cd frontend
npx eslint . --max-warnings 0
npx tsc -b
npx tsc -p electron/tsconfig.json
npx vite build
npm run test:electron
npm run test:unit
```

The Python suite (`tests/`, about a minute) covers BLE framing and
decoders, time resolution, the CSV export, ingestion into SQLite,
`sync_ring.py`'s status, locks and error reporting (with real processes
racing for the sync lock), the daemon lock, the
API (`/api/ring/*`, `/api/query`, the ZIP upload, CORS and the
Origin/Host check), the analyst's tool-call reports, the Claude token
file, and the data-folder and config handling. `mypy` checks
`backend/src` and `ringlink/` (`mypy.ini`; pc-ble-driver-py only installs
in ringlink's Python 3.10 venv, so `typings/pc_ble_driver_py/` stubs the
part of it `oura_ring.py` uses, and bleak stays untyped);
the second `mypy` run checks `ringlink/` and the backend code it imports
against Python 3.10's standard library. CI also byte-compiles `ringlink/`
and runs the ring link's tests on Python 3.10 itself (the
`ringlink-py310` job in `.github/workflows/ci.yml`; any Python 3.10 with
`pip install pytest` will do). `npm run test:electron` tests how Electron
picks the backend's Python. `npm run test:unit` runs the Vitest suite in
`frontend/tests/*.test.ts` (Node 22.12 or newer):

- `data-processing.test.ts`: how the trend charts turn `/api/query` rows
  into points (missing days, the intraday time grid, week/month/year
  averages, and rows with missing dates, bad timestamps or non-numeric
  values).
- `date-range.test.ts`: which days a trend widget fetches for each
  date-range setting (local "today", rolling hour and minute windows
  across midnight, ranges anchored on the selected date).
- `local-day.test.ts`: a dashboard left open on today moves to the new
  day at local midnight (with fake timers, across each DST change in the
  zone and after the Mac sleeps); a day picked by hand stays put.
- `thoughts.test.ts`: the chat's SQL preview reads what the analyst
  sends and says which queries were refused or failed; it and the Python
  test share
  `frontend/tests/fixtures/analyst-thoughts.json`.
- `utils.test.ts`: which fields count as a day of samples (their date
  range is locked to the selected day) and which as one value a day.
- `data-loads.test.ts`: the fetches behind the trend widgets and the
  dashboard's day (merging paths by date, retrying the day while the
  backend starts), and that an answer for a day or range the dashboard
  has left is dropped.

The chart helpers read dates in local time, so run the suite in another
zone too, for example `TZ=Pacific/Auckland npm run test:unit`.

Not covered: the live Bluetooth session (`oura_ring.py`, the connected loop
of `ring_daemon.py`), the Windows helper scripts, and the React components
themselves (the frontend unit tests cover plain TypeScript helpers only;
the data hooks are thin wrappers around `src/lib/data-loads.ts`).

CI (`.github/workflows/ci.yml`) runs all of the above: the frontend on
Ubuntu with Node 22 (the unit tests in UTC, Los Angeles and Auckland
time), the Python checks on Ubuntu and macOS with Python 3.13. On
Windows it runs only the sync-lock race tests and the key-file tests, the
two places with Windows-only code paths; the rest of the Python suite and
the frontend have not been run on Windows.

## Licensing & disclaimer

- **Licence: not yet chosen.** There is no LICENSE file yet for the code
  outside `ringlink/openring/`. Upstream EIrno/Cracked-Oura has none
  either.

- `ringlink/openring/` is vendored from LogosIsLife/open_ring under
  **GPL-3.0**; that code and the `ringlink/` derivatives of it remain
  GPL-3.0 (`ringlink/openring/NOTICE.md`).
- The dashboard portions derive from EIrno/Cracked-Oura — see
  [ATTRIBUTION.md](ATTRIBUTION.md).
- `oura_key.hex`, `ring_bond.json`, and the databases contain personal data /
  secrets. They are gitignored — keep them that way.

> This project is not affiliated with, associated with, or endorsed by
> Oura Health Oy. It reads a ring **you own** using hardware **you own**, for
> personal data access. Use at your own risk.
