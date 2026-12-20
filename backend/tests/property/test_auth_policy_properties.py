"""Property tests for the pure authentication policy (design.md Properties 2, 5 and 9).

Tag format: Feature: ooc-platform-enhancement, Property N: <title>.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from hypothesis import given, settings
from hypothesis import strategies as st

from app.auth.policy import (
    Attempt,
    LockoutPolicy,
    RateLimiter,
    password_ok,
    session_valid,
)

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def at(seconds: float) -> datetime:
    return BASE + timedelta(seconds=seconds)


PROP = settings(max_examples=100, deadline=None)


# --------------------------------------------------------------------------- Property 2
@PROP
@given(st.one_of(st.text(max_size=140), st.integers(0, 140).map(lambda n: "x" * n),
                 st.integers(0, 140).map(lambda n: "é" * n)))
def test_property_2_password_length_boundary(pw):
    """Feature: ooc-platform-enhancement, Property 2: Password length acceptance boundary.

    Validates: Requirements 2.9
    """
    assert password_ok(pw) == (10 <= len(pw) <= 128)


def test_property_2_exact_boundaries():
    """Feature: ooc-platform-enhancement, Property 2: boundary lengths 9/10/128/129.

    Validates: Requirements 2.9
    """
    assert [password_ok("a" * n) for n in (9, 10, 128, 129)] == [False, True, True, False]
    assert not password_ok(None) and not password_ok(1234567890)


# --------------------------------------------------------------------------- Property 5
@PROP
@given(
    created=st.integers(0, 200_000),
    seen_gap=st.integers(0, 200_000),
    now_gap=st.integers(0, 200_000),
    idle_s=st.integers(1, 100_000),
    abs_s=st.integers(1, 200_000),
)
def test_property_5_session_validity_predicate(created, seen_gap, now_gap, idle_s, abs_s):
    """Feature: ooc-platform-enhancement, Property 5: Session validity predicate.

    Valid iff idle interval <= idle timeout and age <= absolute lifetime.

    Validates: Requirements 3.7
    """
    last_seen = created + seen_gap
    now = last_seen + now_gap
    expected = (now - last_seen) <= idle_s and (now - created) <= abs_s
    assert session_valid(at(created), at(last_seen), at(now), idle_s, abs_s) is expected


@PROP
@given(created=st.integers(0, 1000), idle_s=st.integers(1, 5000), abs_s=st.integers(1, 5000))
def test_property_5_limits_are_inclusive(created, idle_s, abs_s):
    """Feature: ooc-platform-enhancement, Property 5: reaching a limit exactly is still valid.

    Validates: Requirements 3.7
    """
    assert session_valid(at(created), at(created), at(created + min(idle_s, abs_s)), idle_s, abs_s)
    assert not session_valid(at(created), at(created), at(created + abs_s + 1), idle_s, abs_s)


# --------------------------------------------------------------------------- Property 9
def reference_locked_until(attempts, now, threshold, window_s, lock_s):
    """Independent integer-second model of the lockout rules (Req 4.2, 4.3).

    Returns the lock end time (seconds) when the account is locked at ``now``, else None.
    """
    ordered = sorted((t, ok) for t, ok in attempts if t <= now)
    recent_failures: list[int] = []
    lock_end = None
    for t, ok in ordered:
        if lock_end is not None and t < lock_end:
            continue
        recent_failures = [f for f in recent_failures if t - f < window_s]
        if ok:
            continue
        recent_failures.append(t)
        if len(recent_failures) >= threshold:
            lock_end = t + lock_s
            recent_failures = []
    return lock_end if lock_end is not None and now < lock_end else None


attempts_st = st.lists(st.tuples(st.integers(0, 3600), st.booleans()), max_size=30)


@PROP
@given(attempts=attempts_st, now=st.integers(0, 6000), threshold=st.integers(1, 6),
       window_s=st.integers(30, 1200), lock_s=st.integers(30, 1200))
def test_property_9_lockout_matches_reference_model(attempts, now, threshold, window_s, lock_s):
    """Feature: ooc-platform-enhancement, Property 9: Lockout and rate-limit model fidelity (lockout).

    Validates: Requirements 4.2, 4.3
    """
    policy = LockoutPolicy(threshold, window_s, lock_s)
    state = policy.evaluate([Attempt(at(t), ok) for t, ok in attempts], at(now))
    expected_end = reference_locked_until(attempts, now, threshold, window_s, lock_s)
    assert state.locked == (expected_end is not None)
    if expected_end is not None:
        assert state.locked_until == at(expected_end)
        assert state.retry_after_s == expected_end - now
        assert state.remaining == 0
    else:
        assert state.retry_after_s == 0 and 0 <= state.failures < threshold
        assert state.remaining == threshold - state.failures


@PROP
@given(start=st.integers(0, 500), threshold=st.integers(1, 8), window_s=st.integers(60, 1200),
       lock_s=st.integers(60, 1200), data=st.data())
def test_property_9_locks_exactly_at_threshold(start, threshold, window_s, lock_s, data):
    """Feature: ooc-platform-enhancement, Property 9: locks exactly when failures reach the threshold.

    Validates: Requirements 4.2, 4.3
    """
    # `threshold` failures strictly inside one window.
    gaps = data.draw(st.lists(st.integers(0, max(0, (window_s - 1) // max(threshold, 1))),
                              min_size=threshold, max_size=threshold))
    times, t = [], start
    for g in gaps:
        t += g
        times.append(t)
    assert times[-1] - times[0] < window_s
    policy = LockoutPolicy(threshold, window_s, lock_s)
    before = policy.evaluate([Attempt(at(x), False) for x in times[:-1]], at(times[-1]))
    assert not before.locked and before.remaining == 1
    after = policy.evaluate([Attempt(at(x), False) for x in times], at(times[-1]))
    assert after.locked and after.retry_after_s == lock_s and after.locked_until == at(times[-1] + lock_s)
    # A correct password while locked is still refused, and the lock ends at locked_until.
    assert policy.evaluate([Attempt(at(x), False) for x in times] + [Attempt(at(times[-1] + 1), True)],
                           at(times[-1] + lock_s - 1)).locked
    assert not policy.evaluate([Attempt(at(x), False) for x in times], at(times[-1] + lock_s)).locked


@PROP
@given(times=st.lists(st.integers(0, 300), max_size=60).map(sorted), limit=st.integers(1, 25))
def test_property_9_rate_limiter_matches_reference_model(times, limit):
    """Feature: ooc-platform-enhancement, Property 9: Lockout and rate-limit model fidelity (rate limit).

    Validates: Requirements 4.4
    """
    limiter = RateLimiter(limit)
    accepted: list[int] = []
    for t in times:
        expected = sum(1 for h in accepted if 0 <= t - h < 60) < limit
        got = limiter.allowed([at(h) for h in accepted], at(t))
        assert got is expected
        if got:
            accepted.append(t)


@PROP
@given(n=st.integers(1, 60), limit=st.integers(1, 30), offsets=st.data())
def test_property_9_rate_limiter_rejects_exactly_the_excess(n, limit, offsets):
    """Feature: ooc-platform-enhancement, Property 9: attempts beyond the per-minute limit are rejected.

    Validates: Requirements 4.4
    """
    times = sorted(offsets.draw(st.lists(st.integers(0, 59), min_size=n, max_size=n)))
    limiter = RateLimiter(limit)
    accepted: list[datetime] = []
    outcomes = []
    for t in times:
        ok = limiter.allowed(accepted, at(t))
        outcomes.append(ok)
        if ok:
            accepted.append(at(t))
    assert outcomes == [i < limit for i in range(n)]
