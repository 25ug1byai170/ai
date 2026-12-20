"""Model registry, comparison, deployment and rollback (tasks 6.1, 6.2, 6.4; Requirements 16-18, 27.3).

Every model here is trained by the real pipeline on a synthetic dataset generated in the test,
and every metric is computed from real predictions on the stored validation split.
"""

from __future__ import annotations

import time

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database.models import AIEvaluation, EventLog
from app.main import create_app
from tests.conftest import make_settings, sign_in

NAME = "growth"


def _dataset(n: int = 160) -> bytes:
    rng = np.random.default_rng(3)
    x1, x2 = rng.uniform(0, 10, n), rng.uniform(0, 5, n)
    y = 3.0 * x1 - 2.0 * x2 + rng.normal(0, 0.1, n)
    return pd.DataFrame({"x1": x1, "x2": x2, "y": y}).to_csv(index=False).encode()


def _wait(client, url, done=("ready", "completed"), timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        body = client.get(url).json()
        if body["status"] in done:
            return body
        assert body["status"] != "failed", body
        time.sleep(0.2)
    raise AssertionError(f"timeout waiting for {url}")


def _upload(client) -> str:
    r = client.post("/api/v1/ml/datasets", files={"file": ("growth.csv", _dataset())}, data={"name": "growth"})
    assert r.status_code == 201, r.text
    return _wait(client, f"/api/v1/ml/datasets/{r.json()['id']}")["id"]


def _train(client, ds_id: str, algorithm: str) -> dict:
    r = client.post("/api/v1/ml/train", json={"dataset_id": ds_id, "model_name": NAME, "target_column": "y",
                                              "task": "regression", "algorithm": algorithm, "embedding": "none"})
    assert r.status_code == 202, r.text
    job = _wait(client, f"/api/v1/ml/jobs/{r.json()['id']}")
    r = client.get(f"/api/v1/ai/models/{job['model_id']}")
    assert r.status_code == 200, r.text
    return r.json()


def _member_headers(client) -> dict:
    auth = client.app.state.container.auth
    user = auth.create_user(username="member1", email="member1@test.local", role="member",
                            password="member-password-1", actor="test", must_change=False)
    return {"Authorization": f"Bearer {auth.open_session(user['user_id']).token}"}


def _status(client, model_id: str) -> str:
    return client.get(f"/api/v1/ai/models/{model_id}").json()["deployment_status"]


def test_registry_lifecycle_worse_model_not_deployed_and_rollback(client):
    ds = _upload(client)

    # v1: first model, nothing active yet.
    v1 = _train(client, ds, "knn")
    assert v1["deployment_status"] == "candidate" and v1["previous_model_id"] is None
    assert v1["trained_by"] is not None and v1["evaluated"] is False
    assert client.get(f"/api/v1/ai/models/{v1['id']}/comparison").json() == {
        "available": False, "model_id": v1["id"], "model_name": NAME, "new_version": 1,
        "reason": "not_evaluated", "message": "not available"}
    r = client.post(f"/api/v1/ai/models/{v1['id']}/deploy", json={})
    assert r.status_code == 409 and r.json()["code"] == "no_evaluation"
    ev1 = client.post(f"/api/v1/ai/models/{v1['id']}/evaluate", json={}).json()
    assert ev1["verdict"] == "not_comparable" and ev1["reason"] == "no_active_model"
    assert ev1["active"] is None and set(ev1["metrics"]["candidate"]) == {"mae", "rmse", "r2"}
    assert client.post(f"/api/v1/ai/models/{v1['id']}/deploy", json={}).json()["deployment_status"] == "active"

    # v2: linear model is clearly better than k-NN on a linear target.
    v2 = _train(client, ds, "linear_regression")
    assert v2["deployment_status"] == "candidate" and v2["previous_model_id"] == v1["id"]
    ev2 = client.post(f"/api/v1/ai/models/{v2['id']}/evaluate", json={}).json()
    assert ev2["verdict"] == "improved" and ev2["primary_metric"] == "rmse"
    cand, act = ev2["metrics"]["candidate"]["rmse"], ev2["metrics"]["active"]["rmse"]
    assert ev2["percent_diff"] == pytest.approx((cand - act) / abs(act) * 100)
    assert ev2["previous_version"] == 1 and ev2["new_version"] == 2
    assert ev2["sample_counts"]["validation"] == 32 and ev2["sample_counts"]["candidate_training"] == 128
    assert len(ev2["split_hash"]) == 64 and ev2["candidate"]["dataset_sha256"] and ev2["warnings"] == []
    assert ev2["tolerance_pct"] == 2.0
    assert client.post(f"/api/v1/ai/models/{v2['id']}/deploy", json={}).status_code == 200
    assert _status(client, v2["id"]) == "active" and _status(client, v1["id"]) == "retired"

    # v3: k-NN again, measured worse than the active linear model -> never deployed without override.
    v3 = _train(client, ds, "knn")
    ev3 = client.post(f"/api/v1/ai/models/{v3['id']}/evaluate", json={}).json()
    assert ev3["verdict"] == "worse" and ev3["percent_diff"] > 2.0
    r = client.post(f"/api/v1/ai/models/{v3['id']}/deploy", json={})
    assert r.status_code == 409 and r.json()["code"] == "worse_model_requires_override"
    r = client.post(f"/api/v1/ai/models/{v3['id']}/deploy", json={"override": True, "reason": "too short"})
    assert r.status_code == 409
    assert _status(client, v3["id"]) == "candidate" and _status(client, v2["id"]) == "active"
    assert client.get(f"/api/v1/ai/models/{v3['id']}/comparison").json()["verdict"] == "worse"

    # Both comparisons used the same validation rows (same dataset, same seed and split).
    with client.app.state.container.db.session() as s:
        hashes = {e.split_hash for e in s.execute(select(AIEvaluation)).scalars()}
    assert hashes == {ev2["split_hash"]}

    # Rollback: the most recent retired model with an evaluation (v1) becomes active again.
    r = client.post("/api/v1/ai/rollback", json={"name": NAME})
    assert r.status_code == 200 and r.json()["id"] == v1["id"]
    assert _status(client, v1["id"]) == "active" and _status(client, v2["id"]) == "retired"
    assert _status(client, v3["id"]) == "candidate"
    listed = client.get("/api/v1/ai/models", params={"name": NAME}).json()["models"]
    assert [m["version"] for m in listed] == [3, 2, 1]
    assert sum(m["deployment_status"] == "active" for m in listed) == 1

    # Every action is in the Event_Log under ai_training.
    with client.app.state.container.db.session() as s:
        keys = [e.description_key for e in s.execute(
            select(EventLog).where(EventLog.category == "ai_training")).scalars()]
    for key in ("events.model_evaluated", "events.model_deployed", "events.model_rolled_back"):
        assert key in keys


def test_members_read_but_cannot_deploy_or_roll_back(client):
    ds = _upload(client)
    m = _train(client, ds, "linear_regression")
    member = _member_headers(client)
    assert client.get("/api/v1/ai/models", headers=member).status_code == 200
    assert client.get("/api/v1/ml/models", headers=member).status_code == 200
    assert client.post(f"/api/v1/ai/models/{m['id']}/evaluate", json={}, headers=member).status_code == 200
    assert client.post(f"/api/v1/ai/models/{m['id']}/deploy", json={}, headers=member).status_code == 403
    assert client.post("/api/v1/ai/rollback", json={"name": NAME}, headers=member).status_code == 403
    assert _status(client, m["id"]) == "candidate"


def test_rollback_without_target_and_unauthenticated_access(client):
    r = client.post("/api/v1/ai/rollback", json={"name": "nothing"})
    assert r.status_code == 409 and r.json()["code"] == "no_rollback_target"
    anon = client.get("/api/v1/ai/models", headers={"Authorization": ""})
    assert anon.status_code == 401


def test_auto_deploy_only_for_improved(tmp_path):
    app = create_app(make_settings(tmp_path, model_auto_deploy=True))
    with TestClient(app) as c:
        sign_in(c)
        ds = _upload(c)
        v1 = _train(c, ds, "knn")              # no active model: not_comparable, not auto-deployed
        assert v1["deployment_status"] == "candidate" and v1["latest_verdict"] == "not_comparable"
        c.post(f"/api/v1/ai/models/{v1['id']}/deploy", json={})
        v2 = _train(c, ds, "linear_regression")  # improved -> deployed automatically
        assert v2["latest_verdict"] == "improved" and v2["deployment_status"] == "active"
        v3 = _train(c, ds, "knn")              # worse -> stays a candidate
        assert v3["latest_verdict"] == "worse" and v3["deployment_status"] == "candidate"
        assert _status(c, v2["id"]) == "active" and _status(c, v1["id"]) == "retired"
