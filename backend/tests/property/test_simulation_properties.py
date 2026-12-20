"""Property tests for simulation configuration, lifecycle, engine and history downsampling.

Covers design.md Properties 13, 14, 16, 17 (service/validator), 18, 19, 20, 21 (engine) and 22.
"""

from __future__ import annotations

import itertools
import math
import random
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import func, select

from app.database.models import ActuatorEvent, Simulation, Telemetry, utcnow
from app.main import create_app
from app.services.simulation_service import ACTIVE_STATUSES, SimulationServiceError
from app.simulation.engine import PARAMETER_FAULTS, Plant
from app.simulation.series import MAX_POINTS, downsample
from app.simulation.validator import PARAMETERS, validate
from tests.conftest import make_settings, sign_in

PROP = settings(max_examples=100, deadline=None)

# Hard bounds of the demo configuration (asserted against the live defaults below).
HARD = {"ph": (6.6, 8.2), "temperature": (34.0, 40.0), "oxygen": (0.0, 100.0), "flow": (0.0, 50.0)}
CHAIN = ("min", "critical_low", "warning_low", "target", "warning_high", "critical_high", "max")
REQUIRED = ("initial", *CHAIN)
KEYS = {"ph": "ph", "temperature": "temperature", "oxygen": "dissolved_oxygen", "flow": "flow_rate"}
_n = itertools.count(1)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    app = create_app(make_settings(tmp_path_factory.mktemp("simprops")))
    with TestClient(app) as c:
        sign_in(c)
        container = c.app.state.container
        uid = next(u["user_id"] for u in container.auth.list_users() if u["username"] == "local-dev")
        defaults = container.simulations.defaults()["parameters"]
        default_settings = {n: {f: defaults[n][f] for f in REQUIRED} for n in PARAMETERS}
        yield SimpleNamespace(container=container, uid=uid, defaults=defaults, default_settings=default_settings,
                              svc=container.simulations, engine=container.simulation_engine)


def reset(env) -> None:
    active = env.svc.active()
    if active is not None:
        env.svc.stop(active["id"], "prop-test")


def grid_value(name: str, k: int, steps: int = 1000) -> float:
    lo, hi = HARD[name]
    return min(hi, max(lo, lo + k / steps * (hi - lo)))


@st.composite
def parameter_settings(draw, name: str) -> dict:
    ks = sorted(draw(st.lists(st.integers(0, 1000), min_size=7, max_size=7, unique=True)))
    values = {f: grid_value(name, k) for f, k in zip(CHAIN, ks)}
    frac = draw(st.integers(0, 100))
    values["initial"] = min(values["max"], max(values["min"], values["min"] + frac / 100 * (values["max"] - values["min"])))
    return values


valid_settings = st.fixed_dictionaries({name: parameter_settings(name) for name in PARAMETERS})


def test_hard_bounds_match_configuration(env):
    for name in PARAMETERS:
        assert (env.defaults[name]["limits"]["min"], env.defaults[name]["limits"]["max"]) == HARD[name]


# --------------------------------------------------------------------------- Property 14
def is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def oracle_accepts(settings_map: dict) -> bool:
    """The Property 14 statement, written independently of the validator."""
    for name in PARAMETERS:
        if name not in settings_map or not isinstance(settings_map[name], dict):
            return False
        p = settings_map[name]
        if not all(f in p and is_number(p[f]) for f in REQUIRED):
            return False
        chain = [p[f] for f in CHAIN]
        lo, hi = HARD[name]
        ordered = (chain[0] <= chain[1] < chain[2] < chain[3] < chain[4] < chain[5] <= chain[6])
        if not ordered or not (p["min"] <= p["initial"] <= p["max"]):
            return False
        if not (lo <= p["min"] <= hi and lo <= p["max"] <= hi):
            return False
    return True


BAD_VALUES = st.sampled_from([math.nan, math.inf, -math.inf, None, "7.4", True, [1.0]])


@st.composite
def maybe_broken_settings(draw) -> dict:
    s = draw(valid_settings)
    for _ in range(draw(st.integers(0, 3))):
        name = draw(st.sampled_from(PARAMETERS))
        kind = draw(st.sampled_from(["scale", "swap", "drop_field", "drop_param", "bad_value", "out_of_hard"]))
        lo, hi = HARD[name]
        span = hi - lo
        if kind == "drop_param":
            s.pop(name, None)
            continue
        if name not in s:
            continue
        p = s[name]
        field = draw(st.sampled_from(REQUIRED))
        if kind == "scale":
            if field in p:
                p[field] = p[field] + draw(st.floats(-span, span, allow_nan=False, allow_infinity=False))
        elif kind == "swap":
            other = draw(st.sampled_from(REQUIRED))
            if field in p and other in p:
                p[field], p[other] = p[other], p[field]
        elif kind == "drop_field":
            p.pop(field, None)
        elif kind == "bad_value":
            p[field] = draw(BAD_VALUES)
        else:
            p[draw(st.sampled_from(("min", "max")))] = draw(st.sampled_from([lo - 0.5 * span, hi + 0.5 * span]))
    return s


@PROP
@given(maybe_broken_settings())
def test_property_14_validator_soundness(env, s):
    """Feature: ooc-platform-enhancement, Property 14: Simulation-config validator soundness.

    Accepts iff all four parameters are present, every value is finite, the ordering
    min <= critical low < warning low < target < warning high < critical high <= max holds,
    initial is within min..max, and min/max are within the configured hard bounds.

    Validates: Requirements 10.1, 10.2, 10.3, 10.4
    """
    cfg = env.container.config_manager.config
    assert (validate(s, cfg) == []) == oracle_accepts(s)


@PROP
@given(valid_settings)
def test_property_14_generated_valid_settings_are_accepted(env, s):
    """Feature: ooc-platform-enhancement, Property 14: valid generated settings are accepted.

    Validates: Requirements 10.1, 10.2, 10.3, 10.4
    """
    assert validate(s, env.container.config_manager.config) == []


# --------------------------------------------------------------------------- Property 13
@PROP
@given(valid_settings)
def test_property_13_preset_round_trip(env, s):
    """Feature: ooc-platform-enhancement, Property 13: Preset save/load round-trip.

    Validates: Requirements 9.7, 9.8
    """
    saved = env.svc.save_preset(env.uid, f"preset-{next(_n)}", s)
    loaded = env.svc.get_preset(env.uid, saved["id"])
    for name in PARAMETERS:
        for f in REQUIRED:
            assert loaded["settings"][name][f] == s[name][f]
    assert saved["id"] in {p["id"] for p in env.svc.list_presets(env.uid)}


# --------------------------------------------------------------------------- Property 16
@PROP
@given(count=st.integers(1, 4))
def test_property_16_identifiers_unique_ordered_well_formed(env, count):
    """Feature: ooc-platform-enhancement, Property 16: Simulation identifiers are unique, ordered and well-formed.

    Validates: Requirements 11.1
    """
    reset(env)
    ids = []
    for _ in range(count):
        sim = env.svc.create(env.uid, env.default_settings)
        ids.append(sim["display_id"])
        env.svc.stop(sim["id"], "prop-test")
    assert all(re.fullmatch(r"SIM-\d{4,}", i) for i in ids)
    numbers = [int(i[4:]) for i in ids]
    assert numbers == sorted(set(numbers)) and len(set(ids)) == count


# --------------------------------------------------------------------------- Property 17
def active_count(env) -> int:
    with env.container.db.session() as s:
        return s.execute(select(func.count()).select_from(Simulation)
                         .where(Simulation.status.in_(ACTIVE_STATUSES))).scalar()


@PROP
@given(ops=st.lists(st.sampled_from(["start", "pause", "resume", "stop"]), min_size=1, max_size=10))
def test_property_17_at_most_one_active_simulation(env, ops):
    """Feature: ooc-platform-enhancement, Property 17: At most one active simulation.

    Validates: Requirements 11.2, 11.3, 15.1, 15.2, 15.3
    """
    reset(env)
    model: str | None = None  # None | running | paused
    last_id = None
    for op in ops:
        try:
            if op == "start":
                last_id = env.svc.create(env.uid, env.default_settings)["id"]
                assert model is None
                model = "running"
            elif last_id is None:
                continue
            elif op == "pause":
                env.svc.pause(last_id, "prop-test")
                assert model == "running"
                model = "paused"
            elif op == "resume":
                env.svc.resume(last_id, "prop-test")
                assert model == "paused"
                model = "running"
            else:
                env.svc.stop(last_id, "prop-test")
                assert model in ("running", "paused")
                model = None
        except SimulationServiceError as exc:
            assert exc.status == 409
            if op == "start":
                assert model is not None  # refused only because one is already active
        assert active_count(env) == (0 if model is None else 1)
        active = env.svc.active()
        assert (active["status"] if active else None) == model
    reset(env)


# --------------------------------------------------------------------------- engine helpers
def readings_of(env, sim_id: str) -> dict[tuple[int, str], float]:
    with env.container.db.session() as s:
        rows = s.execute(select(Telemetry.sequence_number, Telemetry.measurement_key, Telemetry.value)
                         .where(Telemetry.simulation_id == sim_id)).all()
    return {(seq, key): value for seq, key, value in rows}


def run_ticks(env, sim_id: str, count: int, t0) -> None:
    for k in range(count):
        env.engine.tick(t0 + timedelta(seconds=k))


# --------------------------------------------------------------------------- Property 19
@PROP
@given(valid_settings)
def test_property_19_engine_starts_at_initial_values(env, s):
    """Feature: ooc-platform-enhancement, Property 19: Engine starts at initial values.

    Validates: Requirements 12.2
    """
    reset(env)
    env.engine.noise = False
    sim = env.svc.create(env.uid, s)
    result = env.engine.tick(utcnow())
    assert result.status == "sent" and result.readings == 4
    first = readings_of(env, sim["id"])
    for name in PARAMETERS:
        assert abs(first[(1, KEYS[name])] - s[name]["initial"]) < 1e-9
    reset(env)


# --------------------------------------------------------------------------- Property 20
@PROP
@given(gain=st.floats(0.1, 5.0), tc=st.integers(1, 50), delta=st.floats(-30, 30).filter(lambda d: abs(d) > 0.5),
       dts=st.lists(st.floats(0.05, 20.0), min_size=1, max_size=15), baseline=st.floats(-50, 50),
       initial=st.floats(0, 40))
def test_property_20_actuator_effect_moves_toward_commanded_change(gain, tc, delta, dts, baseline, initial):
    """Feature: ooc-platform-enhancement, Property 20: Actuator effect moves readings toward the commanded change.

    Validates: Requirements 12.4
    """
    plant = Plant({"measurements": {"m": {"baseline": baseline}},
                   "effects": [{"actuator_id": "a", "measurement_key": "m", "gain": gain,
                                "time_constant_s": float(tc)}]},
                  {"a": {"initial_value": initial}})
    plant.actuator_values["a"] = plant.initial["a"] + delta
    target = gain * delta
    rng = random.Random(0)
    prev_gap = abs(target - plant.offsets["m"])
    prev_offset = plant.offsets["m"]
    eps = 1e-9
    for dt in dts:
        plant.step(dt, drift_on=False)
        offset = plant.offsets["m"]
        gap = abs(target - offset)
        assert gap <= prev_gap + eps                       # never moves away from the target
        assert (offset - prev_offset) * target >= -eps     # monotone, in the direction of the change
        assert abs(offset) <= abs(target) + eps            # never overshoots
        assert abs(plant.value("m", rng, 0.0, False) - (baseline + offset)) < 1e-9
        prev_gap, prev_offset = gap, offset
    assert prev_gap < abs(target)                          # and has made progress


# --------------------------------------------------------------------------- Property 21
@PROP
@given(s=valid_settings, scenario=st.sampled_from(PARAMETER_FAULTS), target=st.sampled_from(PARAMETERS),
       drift=st.floats(-6, 6), ticks=st.integers(2, 6))
def test_property_21_fault_scenarios_stay_on_target(env, s, scenario, target, drift, ticks):
    """Feature: ooc-platform-enhancement, Property 21: Fault scenarios stay on target.

    Validates: Requirements 12.7
    """
    env.engine.noise = True  # noise is seeded per parameter, so equal seeds must give equal readings
    t0 = utcnow()

    reset(env)
    base = env.svc.create(env.uid, s)
    run_ticks(env, base["id"], ticks, t0)
    clean = readings_of(env, base["id"])

    reset(env)
    faulty_sim = env.svc.create(env.uid, s)
    env.engine.set_fault(scenario, target, drift_per_minute=drift)
    run_ticks(env, faulty_sim["id"], ticks, t0)
    faulty = readings_of(env, faulty_sim["id"])
    reset(env)
    env.engine.noise = False

    others = [KEYS[n] for n in PARAMETERS if n != target]
    for seq in range(1, ticks + 1):
        for key in others:
            assert faulty[(seq, key)] == clean[(seq, key)]
    if scenario == "sensor_stops":
        assert all(key != KEYS[target] for (_, key) in faulty)


# --------------------------------------------------------------------------- Property 18
@PROP
@given(ticks=st.integers(1, 6), command_at=st.one_of(st.none(), st.integers(0, 5)),
       value=st.floats(15.0, 25.0))
def test_property_18_produced_data_is_linked_to_its_simulation(env, ticks, command_at, value):
    """Feature: ooc-platform-enhancement, Property 18: Produced data is linked to its simulation.

    Validates: Requirements 11.6
    """
    reset(env)
    env.engine.noise = False
    with env.container.db.session() as s:
        max_tel = s.execute(select(func.coalesce(func.max(Telemetry.id), 0))).scalar()
        max_act = s.execute(select(func.coalesce(func.max(ActuatorEvent.id), 0))).scalar()
    sim = env.svc.create(env.uid, env.default_settings)
    t0 = utcnow()
    for k in range(ticks):
        if command_at == k:
            try:
                env.container.control.manual_command("perfusion_pump", float(value), "local-dev")
            except Exception:  # the control layer may refuse (step limit, state); nothing to link then
                pass
        env.engine.tick(t0 + timedelta(seconds=k))
    with env.container.db.session() as s:
        tel = s.execute(select(Telemetry.simulation_id).where(Telemetry.id > max_tel)).scalars().all()
        act = s.execute(select(ActuatorEvent.simulation_id).where(ActuatorEvent.id > max_act)).scalars().all()
    assert len(tel) == 4 * ticks
    assert set(tel) == {sim["id"]}
    assert set(act) <= {sim["id"]}
    reset(env)
    # With no active simulation the engine produces nothing, so nothing is left unlinked.
    assert env.engine.tick(t0 + timedelta(seconds=ticks + 1)).status == "idle"
    with env.container.db.session() as s:
        assert s.execute(select(func.count()).select_from(Telemetry)
                         .where(Telemetry.id > max_tel, Telemetry.simulation_id.is_(None))).scalar() == 0


# --------------------------------------------------------------------------- Property 22
@PROP
@given(n=st.integers(0, 6000), seed=st.integers(0, 10**6))
def test_property_22_downsampling_bound_and_endpoints(n, seed):
    """Feature: ooc-platform-enhancement, Property 22: History downsampling bound and endpoints.

    Validates: Requirements 13.4
    """
    rng = random.Random(seed)
    points = [(i, rng.uniform(-100, 100)) for i in range(n)]
    out = downsample(points)
    assert len(out) <= MAX_POINTS == 2000
    if n <= MAX_POINTS:
        assert out == points
    if n:
        assert out[0] == points[0] and out[-1] == points[-1]
        times = [p[0] for p in out]
        assert times == sorted(set(times))          # original order, no duplicates
        assert set(out) <= set(points)


@PROP
@given(n=st.integers(0, 400), limit=st.integers(2, 60), seed=st.integers(0, 10**6))
def test_property_22_small_limits(n, limit, seed):
    """Feature: ooc-platform-enhancement, Property 22: bound and endpoints hold for any limit >= 2.

    Validates: Requirements 13.4
    """
    rng = random.Random(seed)
    points = [(i, rng.uniform(-5, 5)) for i in range(n)]
    out = downsample(points, limit)
    assert len(out) <= limit
    if n <= limit:
        assert out == points
    if n:
        assert out[0] == points[0] and out[-1] == points[-1]
