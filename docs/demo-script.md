# Event demonstration script (about 10 minutes)

Before the session, double-click `start.cmd`. It starts the backend (simulations run inside it) and opens
http://127.0.0.1:8000. **First time on a machine:** the window offers to create the first administrator
(username, email, hidden password). There is no default login. To show it on a projector laptop or phones on
the same Wi-Fi, use `start.cmd --lan` and open the printed address. Run
`set OOC_CHECK_USERNAME=...` and `set OOC_CHECK_PASSWORD=...`, then
`backend\.venv\Scripts\python tools\check_site.py` beforehand. Every line should say OK. (Without the two
variables the authenticated checks are SKIPPED, which is not a failure.) `tools/run_e2e.py` runs the older
device-based sequence and prints PASS/FAIL for each step.

> Say at the start: this is a research prototype, not a medical device. All data shown are SIMULATED, and
> the parameter ranges are provisional demonstration values. The Telugu and Hindi translations are machine
> provided and have not been reviewed by native speakers.

0. **Sign in** with the administrator account. Switch the language between English, Telugu and Hindi on the
   login page or in Settings; numbers and units do not change.
0a. **New Simulation → Live Monitoring**: set the four parameters (the provisional defaults are fine), start, and
   show the four live cards and charts. Pause and resume. Stop it and show it in **Event History** (the
   timeline lists every action with who did it, and can be exported as CSV).

The steps below use the device-based loop pages (Monitor, Control) that were part of the original prototype;
the hosted engine feeds the same ingestion and control path, and `start.cmd --external-sim` adds the
separate simulator process if you want to show the device protocol.

1. **Monitor** (start page): the header shows the virtual MCU's last-seen time and the loop status. The vital
   cards show live SIMULATED values against the demo target band, and the pipeline shows sensors →
   microcontroller → analysis & decision → pump with live details. Steps 4–8 below can be done entirely on
   this page: the approval card appears in the right column, and the Recent decisions list shows the outcome.
   The profile pills switch between Demo A and Demo B. **System health** shows backend, database and device
   health separately.
2. **SIMULATED labels**: show the purple banner and the SIMULATED badges on the Sensors page. Explain that no
   physical sensor is attached, and that a simulated device cannot submit data labelled live.
3. **Trends**: show the stored, timestamped history (shaded = simulated). Pick a range.
4. **Drift**: on Control → Simulator scenario, press *gradual drift*. Dissolved oxygen falls about 4 %/min.
   Within a minute, Analytics shows a falling trend, RAPID_CHANGE / WARNING_LOW alerts appear, and the forecast
   moves.
5. **AI / analytics**: show the model status. The demonstration uses the **baseline statistical model**, which
   is not trained and not validated. Show the plain-language explanation.
6. **Proposal**: when DO leaves 60 ± 4 % (demo placeholder target), a proposal appears on Control with its
   reason, evidence, expected effect and uncertainty.
7. **Approve**: press *Approve and send*. The command history shows the simulated actuator acknowledging it.
8. **Verification**: about 20 s later the command shows `verified` (or `verification_failed` → FAULT), based on
   the readings that followed the command.
9. **Faults**: select *actuator timeout*, send a small manual command, and the system enters FAULT and refuses
   new commands. Or select *sensor disconnected* to show SENSOR_FAULT and that control pauses. Reset the
   fault with a reason.
10. **E-stop and audit**: press EMERGENCY STOP, then open the Event log → operator actions to show the audit
    trail (now with the signed-in username as actor). Explain that real hardware connects through the same
    telemetry and command endpoints, and that physical actuation stays blocked until the hardware is verified.
11. **AI Training (optional)**: upload a dataset (or `data/demo_phenotypes.zip`, which is synthetic), train, and
    show the confusion matrix and UMAP embedding. State clearly that synthetic or uploaded-data metrics are
    not biological validation.
