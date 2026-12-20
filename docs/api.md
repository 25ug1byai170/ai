# API

Interactive OpenAPI documentation: `http://<host>:8000/docs` (the generated list is authoritative when it
differs from this page).

## Authentication

Every `/api/v1` endpoint needs a signed-in user except the **public set**:

| Method | Path | Why public |
|---|---|---|
| POST | /api/v1/auth/login | obtains a session |
| GET | /api/v1/public/info | title, version, languages, `bootstrap_required`, not-a-medical-device notice |
| GET | /api/v1/simulation/scenario | read by the external simulator |
| POST | /api/v1/telemetry; POST /devices/{id}/heartbeat; GET /devices/{id}/commands; POST /devices/{id}/commands/{cid}/ack | device protocol, authenticated by `X-Device-Token` |

`/health` and `/ready` are outside `/api/v1` and open. Anything else without a valid session returns `401`.

* **Bearer (tools, scripts, tests):** `POST /api/v1/auth/login` with `{"identifier": "<username or email>",
  "password": "..."}` returns `{token, token_type, csrf_token, expires_at, user, must_change_password}`.
  Send `Authorization: Bearer <token>`. No CSRF header is needed.
* **Cookie (browser):** the login response also sets the HttpOnly, SameSite=Strict cookie `ooc_session`.
  State-changing requests authenticated by cookie must send the CSRF token in `X-CSRF-Token`
  (`GET /auth/me` returns it); otherwise `403`.
* **Devices:** `X-Device-Token` against `OOC_DEVICE_TOKENS`, unchanged. `OOC_OPERATOR_TOKENS` is ignored.
* **Roles:** `admin` and `member`. Admin-only routes return `403` for members.
* **Errors:** `{"detail", "code", "params"}`. `401 invalid_credentials` is identical for an unknown user and a
  wrong password. `423 account_locked` and `429 rate_limited` carry `retry_after_s` and a `Retry-After`
  header. `409` for the last-admin guard. Interlock refusals keep the shape
  `409 {"detail": {"message", "violations": [...]}}`.

| Method | Path | Notes |
|---|---|---|
| POST | /api/v1/auth/logout | revokes the current session |
| GET | /api/v1/auth/me | `{user_id, username, email, role, must_change_password, csrf_token?}` |
| GET / PUT | /api/v1/auth/preferences | `{"language": "en|te|hi"}` (stored per user) |
| POST | /api/v1/auth/change-password | `{current_password, new_password}`; clears must-change, revokes other sessions |
| GET / POST | /api/v1/auth/users | admin; list / create `{username, email, role, password, must_change_password}` |
| POST | /api/v1/auth/users/{id}/role | admin; `{role?, active?}` (last active admin is protected) |
| POST | /api/v1/auth/users/{id}/reset-password | admin; `{new_password}`; revokes that user's sessions, sets must-change |
| GET | /api/v1/auth/events | admin; login history, `limit`, `before` |

The first administrator is created with `python -m app.cli create-admin` or `OOC_INITIAL_ADMIN_*` (see the
README); there is no endpoint that creates a user while none exists.

## Health
| Method | Path | Purpose |
|---|---|---|
| GET | /health | backend process only, public: `{status, version, uptime_s}` (the launcher uses it to detect a running backend) |
| GET | /ready | database, background loops, device and sensor status (503 if not ready) |
| GET | /api/v1/system/status | dashboard overview (needs sign-in) |

## Device protocol (ESP32 and simulator)

`POST /api/v1/telemetry`
```json
{
  "device_id": "esp32-organ-chip-01", "firmware_version": "0.1.0", "boot_id": "a1b2c3d4",
  "sequence_number": 42, "device_timestamp": "2026-12-18T10:00:00Z",
  "timestamp_status": "synced | unsynchronized | missing",
  "operating_mode": "monitoring", "source": "live | simulated | replay",
  "readings": [{"sensor_id": "sensor-01", "measurement_key": "measurement_01", "value": 1.23,
                "unit": "TBD", "quality": "ok | suspect | invalid | sensor_unavailable | parse_error | out_of_range_electrical | comm_error",
                "detail": null}]
}
```
Response `200 {"status": "accepted" | "duplicate", "stored", "stored_invalid", "rejected": [...], "received_at", "timestamp_status"}`.
`422` means every reading was rejected or the schema is invalid. `404` means the device is unknown.
The idempotency key is `(device_id, boot_id, sequence_number)`. A resent message returns `duplicate`.
Invalid readings are stored as diagnostics (`valid=false`) and are never used as measurements.

`POST /api/v1/devices/{id}/heartbeat`:
`{firmware_version, boot_id, uptime_s, free_heap, rssi_dbm, clock_synced, operating_mode, safe_state_active, actuator_states}`

`GET /api/v1/devices/{id}/commands` returns
`{"commands": [{"command_id", "actuator_id", "command_type": "set|safe_state", "value", "units", "issued_at", "expires_at", "ttl_s", "simulated"}]}`

`POST /api/v1/devices/{id}/commands/{command_id}/ack` with
`{"status": "applied" | "rejected", "applied_value": 25.0, "detail": "..."}`.
`409` means the command was already finished or has expired.

## Telemetry, alerts, analytics
| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/devices | connection state |
| GET | /api/v1/telemetry/latest | latest valid reading per measurement, with `stale` |
| GET | /api/v1/telemetry/history | `measurement_key, device_id, sensor_id, start, end, minutes, include_invalid, limit≤20000` |
| GET | /api/v1/alerts | `status=active|open|acknowledged|resolved` |
| POST | /api/v1/alerts/{id}/acknowledge, /resolve | operator |
| GET | /api/v1/analytics/summary | stats, conditions, forecast, model status |
| GET | /api/v1/predictions | stored baseline forecasts |
| GET | /api/v1/events | `q, kind=system|audit, before, limit` |

## Configuration
| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/config | active config (no secrets), warnings, blockers, raw YAML |
| POST | /api/v1/config/validate | `{"yaml": "..."}`, validates without applying |
| POST | /api/v1/config/apply | operator; creates a new version |
| POST | /api/v1/config/targets | operator; `{"targets": {"<measurement_key>": {"target", "tolerance"?}}, "note"}`. Changes **existing** targets only, records the basis "set from dashboard by …", cancels open proposals, and clears `approved_by` on non-demo profiles |
| POST | /api/v1/config/profile | operator; `{"profile_id"}` makes one of `profile_presets` the active experiment profile |

Changes made through the API survive a backend restart as long as the YAML file has not been edited since it was
last loaded. If the file is edited, the file wins.
| GET | /api/v1/config/versions | history |

## Control
| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/control/status | state, mode, active proposal or command, actuators, blockers |
| GET | /api/v1/control/proposals, /commands | history |
| GET | /api/v1/control/trace | feedback trace, newest first: `feedback` (inputs sent to the decision engine + decision code/reason), `awaiting_approval`, `approval`, `rejected`, `expired`, `blocked`, `command`, `ack`, `verification`, `fault`, `estop`, `reset`. In memory, last 400 entries; repeated identical no-action cycles are collapsed (`count`) |
| POST | /api/v1/control/approval-mode | operator; `{"require_operator_approval": bool}`. Off only when all enabled actuators are simulated; creates an audited config version |
| POST | /api/v1/control/proposals | no body: evaluate rules now. `{"actuator_id", "value", "note"}`: manual command, same interlocks |
| POST | /api/v1/control/approve, /reject | `{"proposal_id", "note"}` |
| POST | /api/v1/control/mode | `{"mode": "simulation|monitoring|manual|supervised_auto"}` |
| POST | /api/v1/control/emergency-stop | cancels proposals and commands, sends safe-state commands |
| POST | /api/v1/control/emergency-stop/reset, /fault/reset | `{"reason"}` |
| GET/POST | /api/v1/simulation/scenario | simulator scenario |

## Simulations (backend-hosted engine)

All need a signed-in user. Errors: `{"detail", "code", "params"}`, plus `"errors": [{parameter, field, code,
params}]` for validation failures (`422`). Only one simulation can be `running` or `paused` at a time (`409`).

| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/simulation/defaults | configured defaults, units, hard limits, `validated` flag and basis text (provisional demo values) |
| POST | /api/v1/simulation/validate | `{"settings"}` → `{"valid", "errors"}`, always 200 |
| GET / POST | /api/v1/simulation/presets | the caller's presets; save `{"name", "settings"}` (201, 409 duplicate name) |
| POST | /api/v1/simulation/start | `{"settings", "planned_duration_s"?, "feedback_mode"?: "advisory|automatic"}` → 201, status `running`; 422 invalid; 409 another active |
| GET | /api/v1/simulation/active | `{"active": simulation | null}` |
| POST | /api/v1/simulation/{id}/pause, /resume | `409 invalid_transition` otherwise |
| POST | /api/v1/simulation/{id}/stop | `{"reason"?}` |
| GET | /api/v1/simulation/{id}/series | `since`, `max_points` (2..2000). Per parameter: `simulated` / `sensor` / `predicted` series labelled by source, target and band, thresholds, limits, initial value, adjustment markers. Downsampled to at most 2000 points, first and last kept |
| GET | /api/v1/simulation/{id} | by internal id or `SIM-0001` display id |
| GET | /api/v1/simulations | summaries, newest first; `owner_id`, `status`, `q`, `before`, `limit` |

A simulation that was running or paused when the backend stopped is marked `interrupted` at the next start.
Simulated readings enter through the normal ingestion path with `source=simulated` and the simulation id. The
external simulator (`start.cmd --external-sim`) posts through the device endpoints instead and is not tied to a
simulation record.

**Planned in the same spec, not mounted when this page was written** (check `/docs`): live parameter
adjustments (`POST/GET /simulation/{id}/adjustments`: reason required, `428` when a significant change is not
confirmed, outcome `accepted | rejected | modified_by_safety`) and the model registry
(`/api/v1/models...`: list, evaluation and comparison, deploy and rollback, forecasts). Their behaviour is
described in `.kiro/specs/ooc-platform-enhancement/design.md`.

## Event log (append-only)

Any signed-in user can read it. There are no update or delete endpoints, and the database rejects them.

| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/event-log | newest first. Filters: `from`, `to`, `user` (repeatable), `category` (repeatable), `severity` (repeatable), `simulation` (id or `SIM-` id), `q`. `cursor` + `limit` (1..1000, default 200). Returns `{items, next_cursor, limit}`. Entries hold a description **key** and `params`, so the dashboard renders them in the viewer's language. AI training history is `category=ai_training` |
| GET | /api/v1/event-log/export.csv | same filters, UTF-8 CSV with BOM; `lang=en|te|hi` |

## ML (dataset upload and training)
| Method | Path | Notes |
|---|---|---|
| GET | /api/v1/ml/formats | supported and refused extensions |
| POST | /api/v1/ml/datasets | multipart `file`, `name`, `description` → 201; profiling runs in the background |
| GET/DELETE | /api/v1/ml/datasets/{id} | status `processing → ready | failed`, profile |
| POST | /api/v1/ml/train | `TrainingConfig` → 202 job |
| GET | /api/v1/ml/jobs/{id} | progress, log, model_id |
| GET/DELETE | /api/v1/ml/models/{id} | metrics, outputs |
| GET | /api/v1/ml/models/{id}/artifacts/{name} | `confusion_matrix.png, confusion_matrix_normalized.png, embedding.png, feature_importance.png, pred_vs_actual.png, metadata.json, embedding.json` |
| POST | /api/v1/ml/models/{id}/predict | `{"records": [{...}]}` (tabular) |
| POST | /api/v1/ml/models/{id}/predict-file | multipart image / zip / table |
| POST | /api/v1/ml/models/{id}/validation | `{"validated", "notes"}` (at least 10 characters of evidence to mark validated) |

`TrainingConfig`: `dataset_id, model_name, target_column, task (auto|classification|regression|clustering),
algorithm (auto|random_forest|extra_trees|gradient_boosting|logistic_regression|linear_regression|ridge|svm|knn|mlp|kmeans),
feature_columns, exclude_columns, test_size (0.05–0.5), random_seed, class_order, embedding (auto|umap|tsne|pca|none),
max_embedding_points, plot_title, balance_classes, image_size, n_clusters, cv_folds, max_rows`.
