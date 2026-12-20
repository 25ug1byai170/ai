# Team setup checklist (two-laptop reproducibility)

Fill in one column per laptop. Follow only the README, and write down every deviation.

| Item | Laptop 1 (dev, 2026-12-18) | Laptop 2 |
|---|---|---|
| OS | Windows (win32) | |
| Python | 3.13.7 (3.14.6 also installed, not used) | |
| Node / npm | 24.16.0 / 11.13.0 | |
| Git | 2.56.0 | |
| Docker Desktop / Compose | **not installed** | |
| PlatformIO / Arduino IDE | **not installed** | |
| ESP32 board package / libraries | n/a | |
| Database | SQLite (bundled) | |
| `pip install -r backend/requirements.txt` | OK | |
| `python -m app.config.validate ../config/demo.yaml` | VALID | |
| `pytest -q` | 61 passed (before the platform enhancement; see `implementation-report.md` for the current count) | |
| First administrator created (launcher prompt or `python -m app.cli create-admin`) | | |
| Signed in at http://127.0.0.1:8000 | | |
| `tools/check_site.py` with `OOC_CHECK_USERNAME` / `OOC_CHECK_PASSWORD` set | | |
| Started and watched a hosted simulation (New Simulation → Live Monitoring) | | |
| Telugu and Hindi UI reviewed by a native speaker | **not done**, machine-provided strings | |
| `npm.cmd install` / `npm.cmd test` / `npm.cmd run build` | OK / 22 passed / OK | |
| Double-click `start.cmd`, dashboard opens | OK (tested from cmd.exe) | |
| `tools/check_site.py` while running | all OK (127.0.0.1 and localhost) | |
| `start.cmd --lan` reachable from a second device | not tested (only one PC available) | |
| `tools/run_e2e.py --dataset data/demo_phenotypes.zip` | 16/16 | |
| Deviations | PowerShell blocks `npm.ps1`: use `start.cmd` / `npm.cmd`. Wi-Fi profile is "Public", so `--lan` needs it set to Private | |

## Git workflow
* `main` is stable. Use feature branches `feat/firmware-…`, `feat/backend-…`, `feat/dashboard-…`, `feat/integration-…`.
* Keep commits small, with an imperative subject line ("Add stale-data interlock").
* Before merging: `pytest -q`, `npm.cmd test` and `npm.cmd run build` must pass.
* Never commit `.env`, `config/system.yaml` (per-laptop ports) or `firmware/esp32/include/secrets.h`.

## Network (other laptops, phones, ESP32 over Wi-Fi)
Start with `start.cmd --lan`. It listens on all interfaces, prints the Wi-Fi address first, and generates a
device token unless `.env` sets `OOC_DEVICE_TOKENS`. People on other devices sign in with their own account
(an administrator creates it); there is no shared operator token any more, and `OOC_OPERATOR_TOKENS` is
ignored. Set the PC's network profile to **Private** and allow Python
in the Windows Firewall prompt. For the ESP32, set `OOC_BACKEND_BASE_URL` in the firmware `secrets.h` to the
printed address, and `OOC_DEVICE_TOKEN` to a token in `OOC_DEVICE_TOKENS`. Put fixed tokens in `.env` so they
do not change on every start.
