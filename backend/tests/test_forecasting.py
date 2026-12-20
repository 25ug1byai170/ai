"""Forecast models from stored simulation telemetry (task 6.6, Requirement 19).

The telemetry is produced by the backend-hosted simulation engine; nothing is fabricated.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database.models import ActuatorEvent, Dataset, Prediction, utcnow
from app.main import create_app
from tests.conftest import make_settings, sign_in

PARAMS = ("ph", "temperature", "oxygen", "flow")
FIELDS = ("initial", "min", "critical_low", "warning_low", "target", "warning_high", "critical_high", "max")


@pytest.fixture
def fc(tmp_path):
    app = create_app(make_settings(tmp_path, forecast_min_samples=60, forecast_min_simulations=2,
                                   forecast_horizon_s=3.0))
    with TestClient(app) as c:
        yield sign_in(c)


def _settings(c) -> dict:
    body = c.get("/api/v1/simulation/defaults").json()
    return {n: {f: body["parameters"][n][f] for f in FIELDS} for n in PARAMS}


def _run_simulation(c, ticks: int, stop: bool = True) -> dict:
    container = c.app.state.container
    r = c.post("/api/v1/simulation/start", json={"settings": _settings(c)})
    assert r.status_code == 201, r.text
    sim = r.json()
    interval = container.config_manager.config.simulation.publish_interval_s
    t0 = utcnow()
    for k in range(ticks):
        container.simulation_engine.tick(t0 + timedelta(seconds=k * interval))
    if stop:
        assert c.post(f"/api/v1/simulation/{sim['id']}/stop", json={}).status_code == 200
    return sim


def test_refuses_without_enough_simulation_telemetry(fc):
    r = fc.post("/api/v1/ai/forecast/train", json={})
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "insufficient_data"
    assert body["params"]["available"] == {"samples": 0, "simulations": 0}
    assert body["params"]["required"] == {"samples": 60, "simulations": 2}
    _run_simulation(fc, 30)  # one ended simulation is still not enough
    body = fc.post("/api/v1/ai/forecast/train", json={}).json()
    assert body["code"] == "insufficient_data" and body["params"]["available"]["simulations"] == 1


def test_train_split_by_simulation_baseline_and_live_forecasts(fc):
    container = fc.app.state.container
    for _ in range(3):
        _run_simulation(fc, 30)
    r = fc.post("/api/v1/ai/forecast/train", json={})
    assert r.status_code == 201, r.text
    body = r.json()

    # Dataset stored with its SHA-256; the stored CSV hashes to that value.
    with container.db.session() as s:
        ds = s.get(Dataset, body["dataset"]["id"])
        stored = (Path(ds.storage_dir) / "original" / ds.original_filename).read_bytes()
    assert hashlib.sha256(stored).hexdigest() == body["dataset"]["sha256"] == ds.sha256

    split = body["split"]
    assert split["by"] == "simulation"
    assert split["train_simulations"] and split["validation_simulations"]
    assert not set(split["train_simulations"]) & set(split["validation_simulations"])

    assert {m["parameter"] for m in body["models"]} == set(PARAMS)
    for m in body["models"]:
        assert m["name"] == f"forecast_{m['parameter']}" and m["deployment_status"] == "candidate"
        assert set(m["metrics"]) == {"mae", "rmse", "r2"} and set(m["baseline_metrics"]) == {"mae", "rmse", "r2"}
        assert m["beats_baseline"] == (m["metrics"]["rmse"] < m["baseline_metrics"]["rmse"])
        assert m["n_train"] > 0 and m["n_validation"] > 0

    # Deploy the pH forecast (evaluate first; no active model -> not_comparable) and run it live.
    ph = next(m for m in body["models"] if m["parameter"] == "ph")
    ev = fc.post(f"/api/v1/ai/models/{ph['model_id']}/evaluate", json={}).json()
    assert ev["verdict"] == "not_comparable" and ev["reason"] == "no_active_model"
    assert fc.post(f"/api/v1/ai/models/{ph['model_id']}/deploy", json={}).status_code == 200

    with container.db.session() as s:
        commands_before = len(s.execute(select(ActuatorEvent)).scalars().all())
    sim = _run_simulation(fc, 6, stop=False)
    stored = fc.post("/api/v1/ai/forecast/run").json()["stored"]
    assert [row["parameter"] for row in stored] == ["ph"]
    assert fc.post("/api/v1/ai/forecast/run").json()["stored"] == []  # no newer reading -> nothing new

    latest = fc.get("/api/v1/ai/forecast/latest").json()
    assert latest["simulation_id"] == sim["id"] and latest["label"] == "AI-predicted"
    assert set(latest["forecasts"]) == {"ph"}
    f = latest["forecasts"]["ph"]
    assert f["source"] == "predicted" and f["horizon_s"] == 3.0 and f["model_id"] == ph["model_id"]
    assert f["value"] == pytest.approx(stored[0]["value"])

    with container.db.session() as s:
        rows = s.execute(select(Prediction).where(Prediction.simulation_id == sim["id"])).scalars().all()
        assert [(p.parameter, p.source, p.horizon_s) for p in rows] == [("ph", "predicted", 3.0)]
        # Forecasts are display/recommendation only: no actuator command was created.
        assert len(s.execute(select(ActuatorEvent)).scalars().all()) == commands_before

    series = fc.get(f"/api/v1/simulation/{sim['id']}/series").json()
    predicted = series["parameters"]["ph"]["series"]["predicted"]
    assert predicted["label"] == "predicted" and predicted["total_points"] == 1
    assert predicted["points"][0]["v"] == pytest.approx(stored[0]["value"])
