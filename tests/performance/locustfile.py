"""Load test: telemetry ingestion + concurrent signed-in dashboard readers.

  set OOC_LOAD_USERNAME=<username or email>
  set OOC_LOAD_PASSWORD=<password>
  set OOC_LOAD_DEVICE_TOKEN=<token from OOC_DEVICE_TOKENS>     (only when device tokens are configured)
  backend\\.venv\\Scripts\\locust -f tests/performance/locustfile.py --host http://127.0.0.1:8000 \
      --headless -u 20 -r 5 -t 60s --csv data/locust

Dashboard users sign in once (POST /api/v1/auth/login, bearer token) before polling. Use a dedicated account
that is not flagged must-change-password, and keep -u modest: the sign-in rate limit is 20 attempts per
minute per address, and every simulated dashboard user signs in once when it starts, so ramp up slowly
(-r 1 to -r 5). Without credentials the dashboard users stop immediately and only the device load runs.
Run against a throwaway database (each simulated device uses its own boot id).
"""

import os
import random
import uuid
from datetime import datetime, timezone

from locust import HttpUser, between, task

SENSORS = [("sim-flow-01", "flow_rate", "uL/min", 20.0), ("sim-do-01", "dissolved_oxygen", "%", 60.0),
           ("sim-temp-01", "temperature", "degC", 37.0), ("sim-ph-01", "ph", "pH", 7.4)]

USERNAME = os.environ.get("OOC_LOAD_USERNAME", "")
PASSWORD = os.environ.get("OOC_LOAD_PASSWORD", "")
DEVICE_TOKEN = os.environ.get("OOC_LOAD_DEVICE_TOKEN", "")


class Device(HttpUser):
    weight = 3
    wait_time = between(0.05, 0.2)

    def on_start(self):
        self.boot = uuid.uuid4().hex[:12]
        self.seq = 0
        self.headers = {"X-Device-Token": DEVICE_TOKEN} if DEVICE_TOKEN else {}

    @task
    def telemetry(self):
        self.seq += 1
        self.client.post("/api/v1/telemetry", name="POST /telemetry", headers=self.headers, json={
            "device_id": "esp32-sim-01", "firmware_version": "load", "boot_id": self.boot,
            "sequence_number": self.seq, "device_timestamp": datetime.now(timezone.utc).isoformat(),
            "timestamp_status": "synced", "operating_mode": "simulation", "source": "simulated",
            "readings": [{"sensor_id": s, "measurement_key": k, "unit": u, "value": b + random.gauss(0, 0.2)}
                         for s, k, u, b in SENSORS]})


class Dashboard(HttpUser):
    weight = 1
    wait_time = between(1, 2)

    def on_start(self):
        if not USERNAME or not PASSWORD:
            print("OOC_LOAD_USERNAME / OOC_LOAD_PASSWORD not set: dashboard users do nothing")
            self.stop()
            return
        with self.client.post("/api/v1/auth/login", name="POST /auth/login", catch_response=True,
                              json={"identifier": USERNAME, "password": PASSWORD}) as r:
            if r.status_code != 200:
                r.failure(f"sign-in failed: HTTP {r.status_code}")
                self.stop()
                return
            r.success()
            self.client.headers["Authorization"] = f"Bearer {r.json()['token']}"
            self.client.cookies.clear()   # bearer only, so no CSRF header is needed

    def on_stop(self):
        if "Authorization" in self.client.headers:
            self.client.post("/api/v1/auth/logout", name="POST /auth/logout")

    @task(3)
    def status(self):
        self.client.get("/api/v1/system/status")

    @task(2)
    def analytics(self):
        self.client.get("/api/v1/analytics/summary")

    @task(2)
    def active_simulation(self):
        self.client.get("/api/v1/simulation/active")

    @task(1)
    def event_log(self):
        self.client.get("/api/v1/event-log", params={"limit": 50}, name="GET /event-log")

    @task(1)
    def history(self):
        self.client.get("/api/v1/telemetry/history", params={"measurement_key": "dissolved_oxygen", "minutes": 15},
                        name="GET /telemetry/history")
