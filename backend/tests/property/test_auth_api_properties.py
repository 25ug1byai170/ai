"""API-level property tests: credential leakage (3), unauthenticated access (6) and CSRF (7)."""

from __future__ import annotations

import itertools
import json
import re
import string

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text

from app.api.deps import is_public
from app.main import create_app
from tests.conftest import make_settings, sign_in

PROP = settings(max_examples=100, deadline=None)
_n = itertools.count(1)
SAFE = {"GET", "HEAD", "OPTIONS"}


@pytest.fixture(scope="module")
def app_client(tmp_path_factory):
    """One backend for the module; rate limit and lockout are raised so 100 sign-ins do not trip them."""
    tmp = tmp_path_factory.mktemp("authapi")
    app = create_app(make_settings(tmp, login_rate_limit_per_minute=100_000, login_lockout_threshold=100_000))
    with TestClient(app) as c:
        sign_in(c)
        yield c


def dump_tables(container, tables):
    out = []
    with container.db.engine.connect() as c:
        for t in tables:
            for row in c.execute(text(f"select * from {t}")).fetchall():
                out.extend(str(v) for v in row)
    return "\n".join(out)


def variants(secret: str) -> set[str]:
    return {secret, json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]}


# --------------------------------------------------------------------------- Property 3
@PROP
@given(core=st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc")), max_size=130))
def test_property_3_credentials_never_leak(app_client, core):
    """Feature: ooc-platform-enhancement, Property 3: Credentials never leak.

    No response body (other than the login response that issues a token), event-log row or
    auth-event row contains a submitted password or a raw session token.

    Validates: Requirements 3.2, 4.1
    """
    c = app_client
    container = c.app.state.container
    n = next(_n)
    pw = f"~pw~{core}~"  # distinctive marker so a legitimate substring match is impossible
    username = f"leak{n}"
    bodies: list[str] = []

    r = c.post("/api/v1/auth/users", json={"username": username, "email": f"{username}@example.org",
                                           "role": "member", "password": pw, "must_change_password": False})
    assert r.status_code in (201, 422)
    bodies.append(r.text)
    token = None
    if r.status_code == 201:
        good = c.post("/api/v1/auth/login", json={"identifier": username, "password": pw})
        assert good.status_code == 200
        token = good.json()["token"]
        bodies.append(re.sub(re.escape(token), "<TOKEN>", good.text))  # the issuing response carries it once
        bad = c.post("/api/v1/auth/login", json={"identifier": username, "password": pw + "x"})
        assert bad.status_code == 401
        bodies.append(bad.text)
        me = c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200
        bodies.append(me.text)
        out = c.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"})
        bodies.append(out.text)
        c.cookies.clear()
    for path in ("/api/v1/auth/events", "/api/v1/auth/users", "/api/v1/event-log"):
        rr = c.get(path, params={"limit": 1000} if path.endswith("events") else None)
        assert rr.status_code == 200, path
        bodies.append(rr.text)

    stored = dump_tables(container, ("event_logs", "auth_events", "audit_events", "system_events"))
    corpus = "\n".join(bodies) + "\n" + stored
    for v in variants(pw):
        assert v not in corpus
    if token is not None:
        assert token not in corpus


# --------------------------------------------------------------------------- Properties 6 and 7
def _walk(routes):
    """Flatten routes; FastAPI >= 0.16x keeps included routers as wrappers (``original_router``).

    The app's routers carry their prefix themselves and are included without an extra prefix,
    so the original route paths are the served paths.
    """
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _walk(inner.routes)
        else:
            yield route


def api_routes(app):
    """(method, path template) for every /api/v1 route outside the public set."""
    out = []
    for route in _walk(app.routes):
        if isinstance(route, APIRoute) and route.path.startswith("/api/v1"):
            for m in sorted(route.methods - {"HEAD", "OPTIONS"}):
                probe = re.sub(r"\{[^}]+\}", "x", route.path)
                if not is_public(m, probe):
                    out.append((m, route.path))
    return out


def fill(template: str, value: str) -> str:
    return re.sub(r"\{[^}]+\}", value, template)


def test_route_table_is_not_trivially_small(app_client):
    routes = api_routes(app_client.app)
    assert len(routes) > 50
    assert {m for m, _ in routes} >= {"GET", "POST"}


@PROP
@given(data=st.data(), seg=st.text(alphabet=string.ascii_letters + string.digits, min_size=1, max_size=12))
def test_property_6_unauthenticated_requests_get_401(app_client, data, seg):
    """Feature: ooc-platform-enhancement, Property 6: Unauthenticated access is refused outside the public set.

    Validates: Requirements 1.8, 6.2, 6.3
    """
    routes = api_routes(app_client.app)
    method, template = data.draw(st.sampled_from(routes))
    anon = TestClient(app_client.app)
    bad = TestClient(app_client.app, headers={"Authorization": "Bearer not-a-session"})
    path = fill(template, seg)
    assert anon.request(method, path).status_code == 401, (method, template)
    assert bad.request(method, path).status_code == 401, (method, template)


def test_property_6_every_route_in_the_table(app_client):
    """Feature: ooc-platform-enhancement, Property 6: exhaustive sweep of the route table.

    Validates: Requirements 1.8, 6.2, 6.3
    """
    anon = TestClient(app_client.app)
    failures = [(m, p) for m, p in api_routes(app_client.app)
                if anon.request(m, fill(p, "x")).status_code != 401]
    assert failures == []


@pytest.fixture
def cookie_client(app_client):
    container = app_client.app.state.container
    admin = next(u for u in container.auth.list_users() if u["username"] == "local-dev")
    tok = container.auth.open_session(admin["user_id"])
    client = TestClient(app_client.app)
    client.cookies.set(container.settings.session_cookie_name, tok.token)
    return client, tok


@PROP
@given(data=st.data(), seg=st.text(alphabet=string.ascii_letters + string.digits, min_size=1, max_size=12),
       wrong=st.one_of(st.none(), st.text(max_size=40, alphabet=string.ascii_letters + string.digits + "-_.~")))
def test_property_7_cookie_writes_need_matching_csrf(app_client, data, seg, wrong):
    """Feature: ooc-platform-enhancement, Property 7: CSRF required for cookie-authenticated writes.

    Validates: Requirements 3.5
    """
    container = app_client.app.state.container
    admin = next(u for u in container.auth.list_users() if u["username"] == "local-dev")
    tok = container.auth.open_session(admin["user_id"])
    writes = [(m, p) for m, p in api_routes(app_client.app) if m not in SAFE]
    method, template = data.draw(st.sampled_from(writes))
    assume_wrong = wrong is not None and wrong != tok.csrf_token
    client = TestClient(app_client.app)
    client.cookies.set(container.settings.session_cookie_name, tok.token)
    headers = {container.settings.csrf_header_name: wrong} if assume_wrong else {}
    r = client.request(method, fill(template, seg), headers=headers)
    assert r.status_code == 403, (method, template)
    assert "CSRF" in r.text


def test_property_7_reads_with_cookie_need_no_csrf(cookie_client):
    """Feature: ooc-platform-enhancement, Property 7: safe methods are not CSRF-gated.

    Validates: Requirements 3.5
    """
    client, _ = cookie_client
    assert client.get("/api/v1/system/status").status_code == 200
