"""Property tests for the AI model lifecycle (design.md Properties 29, 30, 31 and 32)."""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import func, select

from app.database.models import MLModel, utcnow
from app.ml.comparison import HIGHER_IS_BETTER, LOWER_IS_BETTER, Evaluation, percent_diff, verdict
from app.ml.forecasting import FEATURE_COLUMNS, PARAMETERS, build_dataset, split_by_simulation
from app.services.events import EventRecorder
from app.services.model_registry import OVERRIDE_REASON_MIN, ModelRegistry, ModelRegistryError
from tests.property.helpers import fresh_db

PROP = settings(max_examples=100, deadline=None)
_n = itertools.count(1)
VERDICTS = ("improved", "similar", "worse", "not_comparable")


@pytest.fixture(scope="module")
def registry():
    db = fresh_db()
    yield ModelRegistry(db, EventRecorder(db), tolerance_pct=2.0, auto_deploy=False)
    db.dispose()


def add_model(reg: ModelRegistry, name: str, version: int) -> str:
    """A registry row (artifacts are not needed: these properties never load the model)."""
    with reg.db.session() as s:
        m = MLModel(name=name, version=version, task="regression", algorithm="ridge", dataset_id="ds",
                    dataset_sha256="0" * 64, dataset_kind="tabular", input_features=["x"], output_json={},
                    metrics_json={}, training_config={}, artifact_dir="", created_by="prop", created_at=utcnow())
        s.add(m)
        s.flush()
        mid = m.id
    reg.register_candidate(mid, None)
    return mid


def store_verdict(reg: ModelRegistry, model_id: str, v: str) -> None:
    """Store an evaluation outcome through the registry's own persistence entry point."""
    reg.store_evaluation(model_id, Evaluation(v, None, "rmse", LOWER_IS_BETTER, 2.0, None, "h" * 64, 10,
                                              {"rmse": 1.0}, None, []), user_id=None, active_model_id=None)


def active_counts(reg: ModelRegistry, names) -> dict[str, int]:
    with reg.db.session() as s:
        return {n: s.execute(select(func.count()).select_from(MLModel).where(
            MLModel.name == n, MLModel.deployment_status == "active")).scalar() for n in names}


def status_of(reg: ModelRegistry, model_id: str) -> str:
    return reg.get_model(model_id)["deployment_status"]


# --------------------------------------------------------------------------- Property 29
op = st.one_of(
    st.tuples(st.just("deploy"), st.integers(0, 5), st.sampled_from(VERDICTS)),
    st.tuples(st.just("rollback"), st.integers(0, 1), st.just(None)),
    st.tuples(st.just("reject"), st.integers(0, 5), st.just(None)),
    st.tuples(st.just("evaluate"), st.integers(0, 5), st.sampled_from(VERDICTS)),
)


@PROP
@given(ops=st.lists(op, min_size=1, max_size=15))
def test_property_29_at_most_one_active_model_per_name(registry, ops):
    """Feature: ooc-platform-enhancement, Property 29: At most one active model per name.

    For any sequence of evaluate, deploy, reject and rollback operations, at most one model per
    name has deployment status active.

    Validates: Requirements 16.3, 18.5, 18.6
    """
    k = next(_n)
    names = [f"p29-{k}-a", f"p29-{k}-b"]
    models = [add_model(registry, names[i % 2], i // 2 + 1) for i in range(6)]
    for kind, idx, v in ops:
        try:
            if kind == "evaluate":
                store_verdict(registry, models[idx], v)
            elif kind == "deploy":
                store_verdict(registry, models[idx], v)
                registry.deploy(models[idx], user_id=None, actor_name="prop", override=True,
                                reason="property test override")
            elif kind == "reject":
                registry.reject(models[idx], user_id=None, actor_name="prop")
            else:
                registry.rollback(names[idx], user_id=None, actor_name="prop")
        except ModelRegistryError as exc:
            assert exc.status in (404, 409)
        assert all(c <= 1 for c in active_counts(registry, names).values())


# --------------------------------------------------------------------------- Property 30
finite = st.floats(-1e6, 1e6, allow_nan=False, allow_infinity=False)


@PROP
@given(cand=finite, act=finite, tol=st.floats(0, 50), direction=st.sampled_from([LOWER_IS_BETTER, HIGHER_IS_BETTER]))
def test_property_30_verdict_from_measured_metrics(cand, act, tol, direction):
    """Feature: ooc-platform-enhancement, Property 30: Verdict from measured metrics.

    The verdict is similar when |(candidate - active) / |active| * 100| is within the tolerance,
    otherwise improved or worse according to the metric's direction.

    Validates: Requirements 17.3, 17.4
    """
    v = verdict(cand, act, tol, direction)
    pct = percent_diff(cand, act)
    if act == 0:
        assert pct is None
    else:
        assert math.isclose(pct, (cand - act) / abs(act) * 100, rel_tol=1e-12, abs_tol=1e-12)
    if pct is not None and abs(pct) <= tol or (pct is None and cand == act):
        assert v == "similar"
    else:
        better = cand < act if direction == LOWER_IS_BETTER else cand > act
        assert v == ("improved" if better else "worse")


# --------------------------------------------------------------------------- Property 31
@PROP
@given(override=st.booleans(), reason=st.one_of(st.none(), st.text(max_size=30)))
def test_property_31_no_worse_model_auto_deploys(registry, override, reason):
    """Feature: ooc-platform-enhancement, Property 31: No worse model auto-deploys.

    A candidate whose latest verdict is worse is never made active automatically, and an
    explicit deployment succeeds only with an override flag and a reason of at least 10 characters.

    Validates: Requirements 18.2, 18.3
    """
    k = next(_n)
    name = f"p31-{k}"
    current = add_model(registry, name, 1)
    store_verdict(registry, current, "not_comparable")
    registry.deploy(current, user_id=None, actor_name="prop")
    worse = add_model(registry, name, 2)
    store_verdict(registry, worse, "worse")

    with pytest.raises(ModelRegistryError):
        registry.deploy(worse, user_id=None, actor_name="system", automatic=True, override=True,
                        reason="automatic deployment attempt")
    assert status_of(registry, worse) == "candidate" and status_of(registry, current) == "active"

    allowed = override and len((reason or "").strip()) >= OVERRIDE_REASON_MIN
    try:
        registry.deploy(worse, user_id=None, actor_name="admin", override=override, reason=reason)
        deployed = True
    except ModelRegistryError as exc:
        assert exc.status == 409 and exc.code == "worse_model_requires_override"
        deployed = False
    assert deployed == allowed
    assert status_of(registry, worse) == ("active" if allowed else "candidate")
    assert status_of(registry, current) == ("retired" if allowed else "active")


# --------------------------------------------------------------------------- Property 32
sim_ids = st.lists(st.text(alphabet="abcdef0123456789", min_size=1, max_size=8), min_size=2, max_size=12,
                   unique=True)


@st.composite
def telemetry(draw):
    ids = draw(sim_ids)
    out = {}
    for sid in ids:
        params = {}
        for p in draw(st.lists(st.sampled_from(PARAMETERS), min_size=1, max_size=4, unique=True)):
            n = draw(st.integers(2, 25))
            steps = draw(st.lists(st.floats(0.5, 3.0), min_size=n, max_size=n))
            t = np.cumsum(steps)
            v = np.array(draw(st.lists(st.floats(-100, 100), min_size=n, max_size=n)))
            params[p] = (t, v)
        out[sid] = params
    return out


@PROP
@given(data=telemetry(), horizon=st.floats(0.5, 10.0), val_fraction=st.floats(0.05, 0.9),
       seed=st.integers(0, 10**6))
def test_property_32_forecast_split_isolation(data, horizon, val_fraction, seed):
    """Feature: ooc-platform-enhancement, Property 32: Forecast split isolation.

    No reading from a single simulation appears in both the training and validation splits.

    Validates: Requirements 19.2
    """
    df = build_dataset(data, horizon)
    sims = sorted(df["simulation_id"].unique().tolist()) if len(df) else []
    train_ids, val_ids = split_by_simulation(sims, val_fraction, seed)
    assert not set(train_ids) & set(val_ids)
    assert set(train_ids) | set(val_ids) == set(sims)
    if len(sims) >= 2:
        assert train_ids and val_ids
    tr, va = df[df["simulation_id"].isin(train_ids)], df[df["simulation_id"].isin(val_ids)]
    assert len(tr) + len(va) == len(df)
    assert not set(tr["simulation_id"]) & set(va["simulation_id"])
    assert list(df.columns[3:-1]) == FEATURE_COLUMNS
