# Organ-on-Chip System: Growing Life in Fluid

A sensor-driven, AI-assisted microfluidic **monitoring and supervised-control prototype**. It implements the
loop sense → validate → process → predict → decide → (approve) → actuate → verify → record, end to end, with
a simulator standing in for the ESP32 until the real hardware is specified. It also includes a separate
**AI Training** module: you upload your own dataset (tables, spreadsheets, scientific arrays, cytometry files
or zipped image folders) and train a classifier, regressor or clustering model. Results come with a
confusion matrix and a UMAP embedding plot.

> Research prototype. It is not a medical device and is not clinically validated. Simulated data are always
> labelled SIMULATED. No sensor ranges, biological targets or actuator limits are built in. The demo profile
> uses labelled placeholders, and the live template leaves them `TBD`.

## Layout

```
backend/     FastAPI service: ingestion, analytics, baseline AI, decision engine, safety, control, ML training
frontend/    React + TypeScript dashboard (Vite)
simulator/   virtual ESP32 (telemetry + actuator responses + fault scenarios), replay CSVs
firmware/    ESP32 PlatformIO project (mock sensors, null actuator driver, safe state, watchdog)
config/      demo.yaml (simulation, placeholder values) and system.example.yaml (live template, all TBD)
deployment/  Dockerfiles and compose.yaml
postman/     API collection
tests/       performance (Locust)
tools/       synthetic demo image dataset, scripted end-to-end demo
docs/        architecture, API, hardware matrix, safety, traceability, setup checklist, demo script, report
```

## Start it (one click)

**Windows:** open the project folder in File Explorer and double-click **`start.cmd`**.
A console window opens and the dashboard opens in your browser at **http://127.0.0.1:8000**.
Keep that window open while you use the dashboard. Press **Ctrl+C** in it (or close it) to stop.

The first run creates the Python environment, installs packages and builds the dashboard, which takes a few
minutes and needs internet. Later starts take a few seconds. Requirements: Python 3.10–3.13 (tested 3.13.7)
and Node.js 20+ (tested 24.16). Node is only needed when the dashboard must be (re)built.

| Command (in the project folder) | What it does |
|---|---|
| `start.cmd` | backend only, local only, opens the browser. Simulations run **inside the backend** (hosted engine) |
| `start.cmd --lan` | also reachable from phones/laptops on the same Wi-Fi; prints the address. People still sign in with an account. A device token is generated for devices unless `OOC_DEVICE_TOKENS` is set |
| `start.cmd --external-sim` | also starts the separate simulator process (virtual ESP32 over HTTP) for hardware-parity testing |
| `start.cmd --no-sim` | accepted for compatibility; the external simulator is off by default, so it changes nothing |
| `start.cmd --port 8100` | use another port |
| `start.cmd --rebuild` | force a fresh dashboard build |
| `backend\.venv\Scripts\python tools\check_site.py` | checks a running dashboard (page, scripts, public API; with `OOC_CHECK_USERNAME` / `OOC_CHECK_PASSWORD` set it signs in and also checks the status API and the active simulation's series) |

Only one copy runs per project folder. Running `start.cmd` again just opens the running dashboard (detected
through `GET /health`).

macOS/Linux: `./start.sh` with the same options.

### First start: create the first administrator

There is **no default account and no default password**. On the first start the launcher notices that no user
exists and, in an interactive console, offers to create the administrator: it asks for a username and an
email, then `python -m app.cli create-admin` asks for the password twice with hidden input. The password is
never put on a command line or in the environment by the launcher.

Other ways:

```powershell
# from the backend folder, any time
cd backend
.venv\Scripts\python -m app.cli create-admin --username alice --email alice@example.org
# another administrator while one exists (the new account must change its password at first sign-in)
.venv\Scripts\python -m app.cli create-admin --username bob --email bob@example.org --additional
```

For unattended installs (containers, scripted setup) set `OOC_INITIAL_ADMIN_USERNAME`,
`OOC_INITIAL_ADMIN_EMAIL` and `OOC_INITIAL_ADMIN_PASSWORD` for the **first start only**. They are used only
while no user exists, the account must change its password at first sign-in, and the password is never logged.
Remove the password variable from `.env` afterwards. Passwords are 10 to 128 characters.

Then open the dashboard and sign in. An administrator creates further accounts (role `member` or `admin`) and
can reset passwords; see "Authentication" below.

### Database backup before migrations

Before a pending database migration the launcher copies the SQLite file to `data/backups/`
(`organ_on_chip-YYYYmmdd-HHMMSS-<revision>.db`, last 5 kept). A fresh install has nothing to back up. The
launcher cannot back up a non-SQLite `OOC_DATABASE_URL`; back that up with your database's own tools. A
backend started by hand (`uvicorn`) runs the migration without this backup, so copy the file first.

### If you cannot see the dashboard

| What you see | Fix |
|---|---|
| A black window that closes immediately | Open a Command Prompt in the project folder and run `start.cmd` there to read the message |
| "Python 3.10 - 3.13 was not found" | Install Python 3.13 from python.org with "Add python.exe to PATH" ticked |
| "Node.js is not installed" | Install Node.js LTS from nodejs.org, then run `start.cmd` again |
| Browser: "This site can't be reached" | The start window is not running, or it shows a PROBLEM message. Start it again |
| Page says "dashboard has not been built" | Run `start.cmd` (it builds automatically) or `cd frontend`, `npm.cmd install`, `npm.cmd run build` |
| Opened `frontend\index.html` directly and see a blank page | That file is source code, not the app. Use http://127.0.0.1:8000 |
| Using `npm run dev` (port 5173) and see "Backend unreachable" | The backend must also be running (`start.cmd --no-browser` in another window) |
| Other devices cannot open the `--lan` address | Use the Wi-Fi address printed first, not a VMware/VPN one. Set the PC's network to **Private** and allow Python in the Windows Firewall prompt. Both devices must be on the same network, and guest/campus Wi-Fi often blocks device-to-device traffic |
| "running scripts is disabled" in PowerShell | Use `start.cmd` and `npm.cmd`, which are not affected |
| Start window: "already running" | It opens the running instance. Close the other start window first to restart |

Logs are in `data/logs/` (`backend.log`, `simulator.log` only with `--external-sim`, and `*.previous.log` from
the last run).

## Manual start (developers)

Requirements: Python 3.10+ (tested with 3.13.7), Node 20+ (tested with 24.16), Git.

```powershell
# 1. backend
cd backend
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m app.config.validate ..\config\demo.yaml
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

#    first administrator (once; asks for the password twice, hidden)
.venv\Scripts\python -m app.cli create-admin --username alice --email alice@example.org

# 2. (optional) external simulator, second terminal, from the repository root. Simulations normally run
#    inside the backend, so this is only for hardware-parity testing. It posts as a device.
backend\.venv\Scripts\python -m simulator.sensor_simulator.simulator

# 3a. dashboard, development server (third terminal)
cd frontend
npm.cmd install
npm.cmd run dev            # http://localhost:5173

# 3b. or build once and let the backend serve it at http://127.0.0.1:8000
npm.cmd run build
```

If PowerShell blocks `npm` ("running scripts is disabled"), use `npm.cmd` as shown above.

The database (SQLite, `data/organ_on_chip.db`) and migrations are created automatically on startup. The API
docs are at http://127.0.0.1:8000/docs.

### macOS / Linux
Use `python3 -m venv .venv`, `.venv/bin/python …` and `npm` in place of the Windows paths.

### Docker
```bash
docker compose -f deployment/compose.yaml --profile sim up --build    # http://localhost:8000
docker compose -f deployment/compose.yaml down                        # data stays in volume ooc-data
```
Docker is not installed on the development laptop, so the compose setup has **not been run yet**. USB-serial
passthrough to an ESP32 is not configured. Use the Wi-Fi HTTP transport, or run the backend on the host.

## Tests

```powershell
cd backend;  .venv\Scripts\python -m pytest -q          # unit, API, closed loop, fault injection, datasets
cd frontend; npm.cmd test                               # Vitest
backend\.venv\Scripts\python tools\make_demo_dataset.py                             # synthetic images (optional)
backend\.venv\Scripts\python tools\run_e2e.py --dataset data\demo_phenotypes.zip     # starts its own backend + simulator on :8010
backend\.venv\Scripts\locust -f tests\performance\locustfile.py --host http://127.0.0.1:8000 --headless -u 20 -r 5 -t 60s
```
The Postman collection is `postman/collection.json` (variables `baseUrl`, `username`, `password`, `token`; run
**Auth / Login** first, it stores the bearer token). The Locust file signs in once per simulated user with
`OOC_LOAD_USERNAME` / `OOC_LOAD_PASSWORD`.

## Sign-in, languages, simulations

* **Sign in** with a username or email. A member can run and watch simulations and use the AI pages; an
  administrator can also manage users, deploy or roll back AI models and see login history.
* **Language**: English, Telugu (తెలుగు) and Hindi (हिन्दी), chosen on the login page or in Settings and remembered
  per account. Numbers, units and identifiers never change with the language.
  > **The Telugu and Hindi strings are machine-provided. They have not been reviewed by native speakers and
  > must be reviewed before the system is shown to Telugu- or Hindi-speaking users.** English is the reference.
  > Where a translation is missing the English text is shown.
* **New simulation**: set initial, target, range and warning/critical values for the four parameters. The
  values the form starts with are **provisional demonstration ranges** from `config/demo.yaml`, labelled as such
  in the form. They are not biological recommendations and have not been validated for any cell type.
* **Live monitoring**: one simulation runs at a time, hosted by the backend, producing SIMULATED readings that
  go through the same ingestion, decision and safety path as device data.
* **Event history**: every sign-in, simulation, adjustment, AI and safety event is written to an append-only
  event log, searchable and exportable as CSV.

## Adding a language

1. Copy `frontend/src/i18n/locales/en.json` to `<code>.json` (for example `ta.json`) and translate every value.
   Keep the keys, keep `{placeholders}` exactly as written.
2. In `frontend/src/i18n/index.ts` import the file and add the code to the `Language` type,
   `SUPPORTED_LANGUAGES` and `LOCALES` (plus its display name in the language selector). On the backend, add the code to
   `SUPPORTED_LANGUAGES` in `backend/app/api/auth_routes.py` and `LANGUAGES` in
   `backend/app/services/event_log_query.py` (stored preferences and CSV export validate against them).
3. If the script needs a font, add the `@fontsource/noto-sans-<script>` package, import it in
   `frontend/src/main.tsx` and add a `html[lang=<code>]` font-family rule in the stylesheet. Fonts are bundled;
   nothing is loaded from a CDN.
4. Run `npm.cmd test`. The key-parity test fails when a locale is missing a key or has an extra one.
5. Have a native speaker review the strings before real use.

## Simulator page (animated closed loop)

The **Simulator** tab shows the running system as an animated organ-on-chip. Fluid particles move with the
real pump setting. Coloured packets carry sensor feedback to the decision engine, and green packets carry commands
back to the pump. Panels show, cycle by cycle, what the feedback sent to the decision engine (mean, target,
error, data quality, forecast, pump setting), what it decided, and what changed (approval → command → device
acknowledgement → verification). Use the **Disturbance** buttons to push the system. To watch the loop close
without a human step, switch **Operator approval** off. That is only possible while all actuators are simulated.
Details: `docs/simulator.md`.

## Training on your own data (AI Training page)

1. Open **AI Training (datasets)** and drop a file. Supported:
   `.csv .tsv .txt .dat .psv` (delimiter auto-detected, also `.gz/.bz2/.xz`), `.xlsx .xlsm .xls .ods`,
   `.json .jsonl .ndjson`, `.parquet .feather .arrow`, `.h5 .hdf5 .npy .npz .mat`, `.sav .zsav .por .dta
   .sas7bdat .xpt`, `.xml`, `.fcs` (flow cytometry), and `.zip/.tar(.gz)` archives of any of these. Image
   archives use one folder per class or a labels CSV. Image stacks inside `.npz/.h5/.mat` also work.
   Pickle-based files (`.pkl .joblib .pt .pth .ckpt`) are refused because loading them can execute code.
2. Check the profile. It lists inferred column roles, missing values and classes.
3. Choose the target column (or none for clustering), the algorithm, the class order and the figure title. Then press **Start training**.
4. The results show held-out metrics, per-class precision/recall, the confusion matrix, the embedding plot
   (UMAP, falling back to t-SNE/PCA) and feature importance. You can test the model on new files and record
   a validation note.

Trained models are **advisory**: they never command actuators. To try the page without real data,
`backend\.venv\Scripts\python tools\make_demo_dataset.py` writes a *synthetic* image set to `data/demo_phenotypes.zip`.

## Going to real hardware

Copy `config/system.example.yaml` to `config/system.yaml` and fill in verified values. Validate it with
`python -m app.config.validate`, then set `OOC_CONFIG_PATH`. Physical actuators stay blocked until
`hardware_verified`, `safe_state_verified`, limits with a `limits_basis`, an approved experiment profile and
`automatic_control_enabled` are all in place. See `docs/hardware-matrix.md` and
`docs/safety-and-validation.md`.

## Authentication

Authentication is mandatory. Every `/api/v1` endpoint needs a signed-in user except a small public set:
`POST /auth/login`, `GET /public/info`, `GET /simulation/scenario` and the device endpoints (telemetry,
heartbeat, command poll and ack). `/health` and `/ready` are outside `/api/v1` and open.

| Topic | Behaviour |
|---|---|
| Accounts | Username and email, unique ignoring case. Roles `admin` and `member`. The last active admin cannot be demoted or deactivated |
| Passwords | 10 to 128 characters, stored as Argon2id hashes. An admin-created or reset password must be changed at first sign-in |
| Sessions | Server-side. Idle timeout 30 min, absolute lifetime 12 h (`OOC_SESSION_IDLE_TIMEOUT_S`, `OOC_SESSION_ABSOLUTE_LIFETIME_S`). Only the SHA-256 digest of the token is stored |
| Browser | HttpOnly, SameSite=Strict cookie `ooc_session`. State-changing requests must also send the session's CSRF token in `X-CSRF-Token`, otherwise 403. Set `OOC_SESSION_COOKIE_SECURE=true` behind HTTPS |
| Scripts and tests | `Authorization: Bearer <token>` from `POST /auth/login` (no CSRF header needed) |
| Lockout | 5 failed sign-ins within 15 min lock the account for 15 min (HTTP 423). More than 20 attempts per minute per address are refused (429). Unknown user and wrong password give the same 401 |
| Login history | `auth_events`, visible to admins at `GET /auth/events` |
| Devices | Unchanged. ESP32 and the external simulator use `X-Device-Token`, checked against `OOC_DEVICE_TOKENS` (`device_id:token,...`, `*` = any device) |
| Old operator tokens | `OOC_OPERATOR_TOKENS` is **ignored**. If it is set, a warning event is recorded at startup |

Never commit `.env` or `firmware/esp32/include/secrets.h`. Set `OOC_DEVICE_TOKENS` before connecting real
devices over a network.

## Not a medical device

This is a research prototype. It is not a medical device, not clinically validated and not for diagnosis or
patient care. Simulated data are always labelled. The parameter ranges shipped in the configuration are
provisional demonstration values with no biological basis, and AI forecasts and recommendations are advisory.
