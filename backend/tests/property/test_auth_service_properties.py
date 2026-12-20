"""Property tests for AuthService (design.md Properties 1, 4 and 8) on a cheap Argon2 hasher."""

from __future__ import annotations

import hashlib
import itertools
import string
from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from sqlalchemy import text

from app.services.auth_service import AuthService, AuthServiceError
from tests.property.helpers import FAST_HASHER, fresh_db

PROP = settings(max_examples=100, deadline=None)
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
_n = itertools.count(1)


@pytest.fixture(scope="module")
def svc():
    db = fresh_db()
    # 100+ sign-ins share one address and one fixed clock; lift the per-minute limit for this module.
    yield AuthService(db, hasher=FAST_HASHER, idle_timeout_s=600, absolute_lifetime_s=3600,
                      rate_limit_per_minute=1_000_000)
    db.dispose()


def make(svc: AuthService, username: str, email: str, password: str = "pass-word-1234", **kw) -> dict:
    return svc.create_user(username=username, email=email, role=kw.pop("role", "member"), password=password,
                           actor="prop-test", now=NOW, **kw)


valid_password = st.text(min_size=10, max_size=128)
name_core = st.text(alphabet=string.ascii_letters + string.digits + "._-", min_size=1, max_size=30)


# --------------------------------------------------------------------------- Property 1
@PROP
@given(pw=valid_password, other=valid_password)
def test_property_1_hash_round_trip_and_opacity(svc, pw, other):
    """Feature: ooc-platform-enhancement, Property 1: Password hash round-trip and opacity.

    Validates: Requirements 3.1
    """
    assume(pw != other)
    stored = svc.hash_password(pw)
    assert stored != pw
    assert stored.startswith("$argon2id$")
    assert svc._verify(stored, pw) is True
    assert svc._verify(stored, other) is False


@PROP
@given(pw=valid_password)
def test_property_1_stored_credential_is_a_hash(svc, pw):
    """Feature: ooc-platform-enhancement, Property 1: the user row holds only the Argon2id hash.

    Validates: Requirements 3.1
    """
    n = next(_n)
    user = make(svc, f"hash{n}", f"hash{n}@example.org", pw)
    with svc.db.engine.connect() as c:
        stored = c.execute(text("select password_hash from users where id = :i"), {"i": user["user_id"]}).scalar()
    assert stored.startswith("$argon2id$") and stored != pw
    assert svc.authenticate(f"hash{n}", pw, "10.0.0.1", now=NOW).ok


# --------------------------------------------------------------------------- Property 8
def swap_case(s: str) -> str:
    return s.swapcase()


@PROP
@given(core=name_core, local=name_core, domain=st.text(alphabet=string.ascii_lowercase, min_size=2, max_size=12))
def test_property_8_username_and_email_unique_case_insensitively(svc, core, local, domain):
    """Feature: ooc-platform-enhancement, Property 8: Username and email uniqueness is case-insensitive.

    Validates: Requirements 2.2
    """
    n = next(_n)
    username = f"u{n}-{core}"[:64]
    email = f"{local}{n}@{domain}.org"
    make(svc, username, email)
    count = svc.user_count()

    with pytest.raises(AuthServiceError) as e1:  # same username, different case, fresh email
        make(svc, swap_case(username), f"other{n}@{domain}.org")
    assert e1.value.status == 409
    with pytest.raises(AuthServiceError) as e2:  # same email, different case, fresh username
        make(svc, f"v{n}-{core}"[:64], swap_case(email))
    assert e2.value.status == 409
    assert svc.user_count() == count


# --------------------------------------------------------------------------- Property 4
@PROP
@given(offset=st.integers(0, 10**6))
def test_property_4_session_token_stored_only_as_digest(svc, offset):
    """Feature: ooc-platform-enhancement, Property 4: Session token stored only as digest.

    Validates: Requirements 3.3
    """
    n = next(_n)
    user = make(svc, f"sess{n}", f"sess{n}@example.org")
    now = NOW + timedelta(seconds=offset)
    tok = svc.open_session(user["user_id"], now=now)
    with svc.db.engine.connect() as c:
        row = c.execute(text("select * from sessions where id = :i"), {"i": tok.session_id}).mappings().one()
    assert row["token_sha256"] == hashlib.sha256(tok.token.encode()).hexdigest()
    assert all(tok.token not in str(v) for v in row.values())
    # The raw token is also absent from every other table cell that could hold it.
    with svc.db.engine.connect() as c:
        for table in ("sessions", "auth_events", "event_logs", "audit_events", "system_events"):
            for r in c.execute(text(f"select * from {table}")).fetchall():
                assert all(tok.token not in str(v) for v in r)
    # The token still resolves, so the digest is what lookups use.
    assert svc.resolve_session(tok.token, now=now + timedelta(seconds=1)).user_id == user["user_id"]
