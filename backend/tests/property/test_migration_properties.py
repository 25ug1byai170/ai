"""Property 35: migration 0002 preserves existing rows."""

from __future__ import annotations

import json
import shutil
from datetime import datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import inspect, text

from app.config.settings import BACKEND_DIR
from app.database.base import Database
from tests.property.helpers import scratch_path

PROP = settings(max_examples=100, deadline=None)


def upgrade_to(db: Database, revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db.url.replace("%", "%%"))
    cfg.attributes["engine"] = db.engine
    command.upgrade(cfg, revision)


@pytest.fixture(scope="module")
def template_0001():
    """A database migrated only to 0001, built once and copied for every example."""
    path = scratch_path("rev0001.db")
    db = Database(f"sqlite:///{path.as_posix()}")
    upgrade_to(db, "0001")
    with db.engine.connect() as c:
        assert c.execute(text("select version_num from alembic_version")).scalar() == "0001"
    db.dispose()
    return path


safe_text = st.text(alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
                    max_size=40)
ts = st.datetimes(min_value=datetime(2020, 1, 1), max_value=datetime(2035, 1, 1)).map(
    lambda d: d.strftime("%Y-%m-%d %H:%M:%S.%f"))
json_text = st.one_of(st.none(), st.dictionaries(st.text(alphabet="abcdef", min_size=1, max_size=5),
                                                 st.one_of(st.integers(), st.text(max_size=10), st.booleans()),
                                                 max_size=4).map(json.dumps))

ALERT = st.fixed_dictionaries({
    "severity": st.sampled_from(["info", "warning", "critical"]), "code": safe_text, "message": safe_text,
    "source": safe_text, "details": json_text, "status": st.sampled_from(["open", "acknowledged", "resolved"]),
    "occurrences": st.integers(1, 1000), "opened_at": ts, "last_seen_at": ts})
AUDIT = st.fixed_dictionaries({"actor": safe_text, "action": safe_text, "target": safe_text,
                               "details_json": json_text, "timestamp": ts})
DEVICE = st.fixed_dictionaries({"name": safe_text, "board": safe_text, "firmware_version": safe_text,
                                "simulated": st.integers(0, 1), "status": safe_text, "created_at": ts})
CONFIG = st.fixed_dictionaries({"config_hash": safe_text, "config_name": safe_text, "raw_text": safe_text,
                                "source": safe_text, "created_by": safe_text, "created_at": ts,
                                "active": st.integers(0, 1)})

TABLES = {"alerts": ALERT, "audit_events": AUDIT, "devices": DEVICE, "config_versions": CONFIG}


def insert(conn, table: str, row: dict) -> None:
    cols = ", ".join(row)
    params = ", ".join(f":{k}" for k in row)
    conn.execute(text(f"insert into {table} ({cols}) values ({params})"), row)


@PROP
@given(data=st.fixed_dictionaries({
    "alerts": st.lists(ALERT, max_size=6), "audit_events": st.lists(AUDIT, max_size=6),
    "devices": st.lists(DEVICE, max_size=4), "config_versions": st.lists(CONFIG, max_size=4)}))
def test_property_35_migration_preserves_existing_rows(template_0001, data):
    """Feature: ooc-platform-enhancement, Property 35: Migration preserves existing rows.

    Rows written under migration 0001 are present and unchanged after upgrading to 0002.

    Validates: Requirements 26.1, 26.2
    """
    path = scratch_path("mig.db")
    shutil.copyfile(template_0001, path)
    db = Database(f"sqlite:///{path.as_posix()}")
    try:
        # device_id is the primary key of devices; give each generated device a unique id.
        with db.engine.begin() as c:
            for table, rows in data.items():
                for i, row in enumerate(rows):
                    insert(c, table, {**row, "device_id": f"dev-{i}"} if table == "devices" else row)

        insp = inspect(db.engine)
        columns = {t: [col["name"] for col in insp.get_columns(t)] for t in data}
        pk = {t: ("device_id" if t == "devices" else "id") for t in data}

        def snapshot():
            with db.engine.connect() as c:
                return {t: [tuple(r) for r in c.execute(
                    text(f"select {', '.join(columns[t])} from {t} order by {pk[t]}")).fetchall()]
                    for t in data}

        before = snapshot()
        assert [len(v) for v in before.values()] == [len(v) for v in data.values()]
        upgrade_to(db, "head")
        with db.engine.connect() as c:
            assert c.execute(text("select version_num from alembic_version")).scalar() == "0002"
        assert snapshot() == before
    finally:
        db.dispose()
