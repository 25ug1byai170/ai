# Architecture

```mermaid
flowchart LR
  subgraph Physical["Physical layer (TBD hardware)"]
    S[Sensors] --> E[ESP32 firmware]
    E -->|driver circuit, TBD| A[Pumps / valves]
  end
  SIM[External simulator = virtual ESP32\nonly with --external-sim] -. same HTTP API .-> API
  ENG[Hosted simulation engine\nin the backend] --> ING
  E -->|telemetry, heartbeat\nPOST /api/v1/telemetry| API[FastAPI backend]
  API -->|commands poll / ack| E
  API --> ING[Ingestion\nschema, units, quality,\nidempotency, timestamps]
  ING --> DB[(SQL database\nrepositories)]
  DB --> AN[Analytics\nstats, anomalies, baseline forecast]
  AN --> DEC[Decision engine\nrules, deadband, rate limit]
  DEC --> SAFE[Safety interlocks]
  SAFE --> SM[Control state machine\napproval → actuate → verify]
  SM --> DRV[Actuator driver\ncommand queue]
  DRV --> API
  ML[AI Training\nupload → profile → train → evaluate] --> DB
  UI[React dashboard] --> API
```

## Platform enhancement: accounts, hosted simulations, event log

Detail of the current code before this change: `docs/inspection-current-architecture.md`.

* **Accounts and sessions** (`services/auth_service.py`, `auth/policy.py`, `api/auth_routes.py`,
  `api/deps.py`, `app/cli.py`): users, preferences, server-side sessions and login history in the database.
  Argon2id hashes, session tokens stored as SHA-256 digests, HttpOnly/SameSite cookie plus CSRF header for
  browsers, bearer tokens for tools, lockout and per-address rate limit. Middleware in `main.py` refuses
  every non-public `/api/v1` request without a session. Devices keep `X-Device-Token`.
* **Backend-hosted simulation engine** (`simulation/engine.py`, `services/simulation_service.py`): reuses the
  simulator's `Plant` model in-process. Each tick builds readings from the plant, submits them through
  `IngestionService` (same validation, idempotency and storage as device data, `source=simulated`, tagged
  with the simulation id) and drains commands through the normal command/ack path of `ControlService`. The
  loop is started by the container next to the analytics and control loops. Simulations are database records
  (`simulations`, `simulation_parameters`, `parameter_adjustments`); one can be active at a time; running ones
  become `interrupted` after a restart. The external simulator process stays available
  (`start.cmd --external-sim`) for hardware-parity testing; it talks to the same HTTP API as the firmware.
* **Event log** (`services/event_log.py`, `services/event_log_query.py`, `api/event_log_routes.py`): an
  append-only `event_logs` table (SQLite triggers reject UPDATE and DELETE). `EventRecorder.system/audit`
  mirror into it, so existing call sites are covered. Descriptions are stored as keys plus parameters and
  rendered in the viewer's language.
* **Languages** (`frontend/src/i18n/`): English, Telugu and Hindi locale files with identical keys,
  English fallback, bundled Noto fonts. Stored values, units and identifiers are language-independent.
* **Model registry and comparison** (`services/model_registry.py`, `ml/comparison.py`): candidate, active and
  retired states over `ml_models`, evaluation rows in `ai_evaluations`. Deployment, rollback and forecasts
  are part of the same spec; check the implementation report for what is finished.
* **Safety authority** stays deterministic: AI output is advisory, and every user, AI-recommended or
  automatic command passes the same interlocks (`safety/interlocks.py`) before dispatch. Emergency stop does
  not call AI or decision code.

## Data flow of one control cycle

1. A device posts telemetry. The ingestion service validates the schema, rejects unknown devices or sensors,
   applies only configured unit conversions, assigns a quality status, de-duplicates on
   `(device_id, boot_id, sequence_number)` and stores the readings. Unsynchronised device clocks are
   replaced by the server receive time and flagged.
2. The analytics loop (every `analytics.interval_s`) computes window statistics, anomaly conditions, a
   baseline forecast and device connectivity. Conditions open or resolve alerts, with a 30 s hold so alerts
   do not flap.
3. The control loop (every `control.loop_interval_s`), in simulation or supervised_auto mode, evaluates the
   rules. A rule proposes a setting only if the data are fresh, complete enough and the sensors agree; the
   error exceeds the tolerance (deadband); and the minimum interval since the last action has passed. The
   step is capped at `max_change_per_command` and clamped to the allowed range.
4. The interlocks check mode, E-stop, fault, range, step, in-flight command, physical-hardware verification
   and the automatic-control flag. A blocked proposal is recorded with its violations.
5. If `require_operator_approval` is set, the proposal waits in AWAITING_APPROVAL. When approved, a command
   row is created with an expiry. The device polls for it, validates it again on the device, applies it and
   acknowledges.
6. After `verify_window_s`, the mean of the newest readings is compared with the error before the command.
   If the error did not improve enough, the system enters FAULT and blocks automatic actions until an
   operator resets it.

## State machine

INITIALIZING → SIMULATION | MONITORING → PROPOSAL_PENDING → AWAITING_APPROVAL → ACTUATING → VERIFYING → idle.
FAULT and EMERGENCY_STOP are reachable from any state. Leaving them requires an operator reset with a reason.
Illegal transitions raise an error (`app/decision/state_machine.py`). On restart, a command that was in
flight becomes a FAULT, because the actuator state is then unknown.

## Module map

| Layer | Code |
|---|---|
| Config schema / validation | `backend/app/config/` |
| Ingestion | `backend/app/ingestion/`, `backend/app/sensors/normalize.py` |
| Data layer | `backend/app/database/` (models, repositories, Alembic migrations) |
| Analytics (stages A, B) | `backend/app/analytics/` |
| Prediction interface and baseline (stage C) | `backend/app/ai/` |
| Trained models (stage D) | `backend/app/ml/`, `backend/app/services/ml_service.py` |
| Decision (stage E), state machine | `backend/app/decision/` |
| Interlocks | `backend/app/safety/interlocks.py` |
| Actuator abstraction | `backend/app/actuators/drivers.py` |
| Orchestration | `backend/app/services/control_service.py`, `analytics_service.py` |
| API | `backend/app/api/` |
| Dashboard | `frontend/src/` (Monitor page: `pages/Monitor.tsx`, display logic in `monitor/status.ts`) |
| Simulator (external process, plant model reused by the engine) | `simulator/sensor_simulator/simulator.py` |
| Hosted simulation engine, validator, series | `backend/app/simulation/`, `backend/app/services/simulation_service.py` |
| Authentication | `backend/app/auth/policy.py`, `services/auth_service.py`, `api/auth_routes.py`, `api/deps.py`, `app/cli.py`, `services/bootstrap.py` |
| Event log | `backend/app/services/event_log.py`, `event_log_query.py`, `api/event_log_routes.py` |
| Model registry / comparison | `backend/app/services/model_registry.py`, `backend/app/ml/comparison.py` |
| Languages | `frontend/src/i18n/` |
| Launcher and checks | `start.cmd`, `start.sh`, `tools/launch.py`, `tools/check_site.py` |
| Firmware | `firmware/esp32/` |

## Design choices

* **Database**: SQLite by default because it needs no server on the two team laptops. All queries live in
  `repositories.py`, so moving to PostgreSQL or MySQL means changing `OOC_DATABASE_URL`, installing the
  driver and running the same Alembic migrations.
* **Transport**: HTTP polling. It works for the simulator, the ESP32 over Wi-Fi and Docker, and needs no
  broker. Command latency equals the poll interval (1 s). MQTT can be added later behind the
  `ActuatorDriver` interface.
* **Frontend**: React + TypeScript + Vite. There was no Phase-1 repository in the workspace to inherit a
  framework from. The visual design (colours, Sora / Public Sans / Space Mono type, cards, pipeline, stability
  chart, target steppers) follows the team's `organ-on-chip-monitor` mock. Fonts and Material Symbols icons
  are bundled from npm (OFL / Apache-2.0), so the dashboard needs no internet access. Every number on the
  Monitor page comes from the API. Where the mock showed fixed biological presets (Liver/Cardiac/Lung), the
  dashboard shows the `profile_presets` from the configuration instead.
* **ML**: scikit-learn pipelines on CPU, saved with joblib. Image datasets use interpretable hand-crafted
  morphology features (colour, texture, shape), so no pretrained network or internet download is needed.
