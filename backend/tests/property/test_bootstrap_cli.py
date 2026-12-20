"""Unit tests for the first-admin bootstrap: the CLI (hidden prompt) and the environment path."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app import cli
from app.database.base import Database
from app.services.auth_service import AuthService
from app.services.bootstrap import ENV_EMAIL, ENV_PASSWORD, ENV_USERNAME, bootstrap_admin_from_env
from app.services.events import EventRecorder
from tests.conftest import make_settings

PW = "cli-admin-password-1"


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def prompts(monkeypatch):
    """Replace getpass.getpass with a scripted, recording prompt."""
    state = {"answers": [], "asked": []}

    def fake(prompt: str = "Password: ", stream=None):
        state["asked"].append(prompt)
        return state["answers"].pop(0)

    monkeypatch.setattr(cli.getpass, "getpass", fake)
    return state


def users_of(settings):
    db = Database(settings.database_url)
    try:
        return AuthService(db).list_users()
    finally:
        db.dispose()


def all_text(settings) -> str:
    db = Database(settings.database_url)
    try:
        out = []
        with db.engine.connect() as c:
            for t in ("auth_events", "audit_events", "system_events", "event_logs"):
                out += [str(v) for row in c.execute(text(f"select * from {t}")).fetchall() for v in row]
        return "\n".join(out)
    finally:
        db.dispose()


def test_create_admin_reads_hidden_password_twice(settings, prompts, capsys):
    prompts["answers"] = [PW, PW]
    assert cli.create_admin("alice", "alice@example.org", False, settings) == cli.EXIT_OK
    assert len(prompts["asked"]) == 2  # hidden prompt asked twice (password, repeat)
    [u] = users_of(settings)
    assert u["username"] == "alice" and u["role"] == "admin" and u["active"]
    assert u["must_change_password"] is False  # the admin chose it themselves
    captured = capsys.readouterr()
    assert PW not in captured.out and PW not in captured.err and PW not in all_text(settings)
    db = Database(settings.database_url)
    try:
        assert AuthService(db).authenticate("alice", PW, "127.0.0.1").ok
    finally:
        db.dispose()


def test_create_admin_rejects_mismatched_or_short_password(settings, prompts):
    prompts["answers"] = [PW, PW + "x"]
    assert cli.create_admin("alice", "alice@example.org", False, settings) == cli.EXIT_INVALID
    prompts["answers"] = ["short", "short"]
    assert cli.create_admin("alice", "alice@example.org", False, settings) == cli.EXIT_INVALID
    assert users_of(settings) == []


def test_create_admin_cancelled_prompt_creates_nothing(settings, monkeypatch):
    def interrupted(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.getpass, "getpass", interrupted)
    assert cli.create_admin("alice", "alice@example.org", False, settings) == cli.EXIT_INVALID
    assert users_of(settings) == []


def test_create_admin_refuses_when_an_active_admin_exists(settings, prompts, capsys):
    prompts["answers"] = [PW, PW]
    assert cli.create_admin("alice", "alice@example.org", False, settings) == cli.EXIT_OK
    prompts["asked"].clear()
    prompts["answers"] = [PW, PW]
    assert cli.create_admin("bob", "bob@example.org", False, settings) == cli.EXIT_REFUSED
    assert prompts["asked"] == []  # refused before any prompt
    assert "--additional" in capsys.readouterr().err
    assert [u["username"] for u in users_of(settings)] == ["alice"]


def test_create_admin_additional_adds_second_admin_with_must_change(settings, prompts):
    prompts["answers"] = [PW, PW, PW + "2", PW + "2"]
    assert cli.create_admin("alice", "alice@example.org", False, settings) == cli.EXIT_OK
    assert cli.create_admin("bob", "bob@example.org", True, settings) == cli.EXIT_OK
    users = {u["username"]: u for u in users_of(settings)}
    assert set(users) == {"alice", "bob"}
    assert users["bob"]["role"] == "admin" and users["bob"]["must_change_password"] is True
    assert users["alice"]["must_change_password"] is False


def test_main_parses_arguments(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "create_admin", lambda u, e, a, settings=None: seen.update(u=u, e=e, a=a) or 0)
    assert cli.main(["create-admin", "--username", "al", "--email", "a@b.co", "--additional"]) == 0
    assert seen == {"u": "al", "e": "a@b.co", "a": True}


# ---------------------------------------------------------------- environment bootstrap
@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{(tmp_path / 'boot.db').as_posix()}")
    d.upgrade()
    yield d
    d.dispose()


ENV = {ENV_USERNAME: "boot-admin", ENV_EMAIL: "boot@example.org", ENV_PASSWORD: "env-admin-password-1"}


def test_env_bootstrap_creates_admin_with_must_change(db):
    user = bootstrap_admin_from_env(db, EventRecorder(db), environ=ENV)
    assert user["username"] == "boot-admin" and user["role"] == "admin"
    assert user["must_change_password"] is True
    with db.engine.connect() as c:
        dump = "\n".join(str(v) for t in ("auth_events", "audit_events", "system_events", "event_logs")
                         for row in c.execute(text(f"select * from {t}")).fetchall() for v in row)
    assert ENV[ENV_PASSWORD] not in dump
    assert "admin_bootstrap" in dump


def test_env_bootstrap_does_nothing_when_a_user_exists(db):
    assert bootstrap_admin_from_env(db, EventRecorder(db), environ=ENV) is not None
    again = {**ENV, ENV_USERNAME: "second", ENV_EMAIL: "second@example.org"}
    assert bootstrap_admin_from_env(db, EventRecorder(db), environ=again) is None
    assert [u["username"] for u in AuthService(db).list_users()] == ["boot-admin"]


@pytest.mark.parametrize("env", [
    {},  # nothing provided: silently skipped
    {ENV_USERNAME: "x-admin"},  # incomplete
    {**ENV, ENV_PASSWORD: "short"},  # invalid password
])
def test_env_bootstrap_skips_incomplete_or_invalid_input(db, env):
    assert bootstrap_admin_from_env(db, EventRecorder(db), environ=env) is None
    assert AuthService(db).user_count() == 0
