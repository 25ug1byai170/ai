# Safety and validation

## Defaults
* The demo profile runs in `simulation` mode with simulated actuators only. `demo_only: true` blocks any
  physical actuation.
* The live template starts in `monitoring` mode, and `allowed_modes` contains only simulation and monitoring.
  All actuators are disabled.
* `automatic_control_enabled: false` and `require_operator_approval: true`.

## Software interlocks (every command, including manual override)
Emergency stop active · FAULT active · monitoring mode · physical actuator in simulation mode · actuator
disabled · hardware not verified · safe state not verified · range or step NOT CONFIGURED · value outside the
range · step larger than `max_change_per_command` · current setting unknown · a command already in flight ·
automatic command while `automatic_control_enabled` is false · demo profile.

## Decision guards
No action is taken when data are stale, fewer than `min_points` readings exist, completeness is below
`min_data_quality`, sensors disagree, or a forecast is required but unavailable or of low quality. The
deadband (target tolerance) and `min_interval_s` prevent chasing noise. Each of these raises an alert.

## Faults
Each of these puts the system in FAULT and blocks new actions until an operator resets it with a reason:
an unacknowledged command (timeout), a command rejected by the device, a failed response verification, or a
backend restart during actuation.

## Emergency stop
Cancels pending proposals and commands, sends a `safe_state` command to every actuator with a configured and
verified safe state, and reports any actuator that could not be commanded. **A software E-stop is not a
substitute for a verified hardware emergency stop.** Design the hardware E-stop only once the electrical and
mechanical components are known.

## Firmware
Actuators are in their safe state at boot, after a watchdog reset and after 15 s without backend contact.
The device validates commands again (actuator id, enabled flag, range, expiry) before applying them.

## Access control and accounts
* Every `/api/v1` endpoint except the public set needs a signed-in user (sessions, CSRF for cookie clients,
  bearer for tools). Every action is attributed to a username in the audit trail and the event log. See
  `docs/api.md`.
* There is no default account. The first administrator is created with `python -m app.cli create-admin` or
  `OOC_INITIAL_ADMIN_*` (first start only; must change the password at first sign-in).
* Lockout after 5 failures in 15 min (15 min), a per-address rate limit, identical errors for unknown user and
  wrong password, 10 to 128 character passwords stored as Argon2id. Credentials and session tokens are never
  logged or written to the event log.
* `OOC_OPERATOR_TOKENS` no longer grants anything. `OOC_DEVICE_TOKENS` is unchanged and only authorises
  device endpoints.
* Members cannot manage users or read login history. Model deployment and rollback are specified as
  administrator-only (task 6.4; confirm in `docs/implementation-report.md` that it is built). Emergency stop
  is available to every signed-in user.

## Simulations and parameter ranges
* **The parameter ranges, thresholds and "significant change" values in `config/demo.yaml` are provisional
  demonstration placeholders.** They have no biological basis, are labelled provisional in the New Simulation
  form (`validated: false`) and must be replaced by values the experiment owner approves before any real
  use. No built-in range is a recommendation for any cell type.
* The simulation configuration is validated on the backend (the dashboard repeats the same rules for
  immediate feedback): minimum ≤ critical low < warning low < target < warning high < critical high ≤ maximum,
  initial value within the range, and range within the configured hard bounds.
* Simulated data are labelled `simulated` everywhere they appear, and the hosted engine refuses to feed
  non-simulated devices.
* AI forecasts and recommendations are advisory. Every command, whoever proposes it, goes through the same
  interlocks. A software emergency stop is not a substitute for a hardware one.

## Not a medical device
This is a research prototype. It is not a medical device, is not clinically validated and must not be used
for diagnosis, treatment or patient care. The login page and dashboard say so.

## Trained models
Uploaded-data models are advisory. They are not connected to the decision engine, and their metrics only
describe the uploaded dataset's held-out split. "Validated" is a recorded human statement with evidence,
not a claim made by the software.

## Before any living-tissue experiment
1. Fill in `docs/hardware-matrix.md` with sources.
2. Write real sensor and actuator drivers, then bench-test them with water or a dummy load.
3. Physically verify safe states and the hardware E-stop.
4. The experiment owner supplies and approves targets, tolerances and limits (`approved_by`).
5. Use supervised mode first. Unattended operation needs a separate, independent review.
6. Follow approved institutional procedures and qualified supervision for all cell work. This project
   provides no culture protocols.
