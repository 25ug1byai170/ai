"""Property 33: the Event_Log is append-only and survives a restart."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text

from app.database.base import Database
from app.database.models import EVENT_LOG_CATEGORIES
from app.services.event_log import EventLogService
from tests.property.helpers import fresh_db_path

PROP = settings(max_examples=100, deadline=None)

event = st.fixed_dictionaries({
    "category": st.sampled_from(EVENT_LOG_CATEGORIES),
    "key": st.text(alphabet="abcdefghij_", min_size=1, max_size=20).map(lambda s: f"events.{s}"),
    "severity": st.sampled_from(["info", "warning", "critical"]),
    "params": st.dictionaries(st.text(alphabet="abcxyz", min_size=1, max_size=6),
                              st.one_of(st.integers(), st.text(max_size=12), st.booleans()), max_size=3),
    "prev": st.one_of(st.none(), st.text(max_size=8)),
    "new": st.one_of(st.none(), st.text(max_size=8)),
})


def snapshot(db: Database):
    with db.engine.connect() as c:
        return [tuple(r) for r in c.execute(text("select * from event_logs order by id")).fetchall()]


@PROP
@given(events=st.lists(event, min_size=1, max_size=8), data=st.data())
def test_property_33_event_log_is_append_only_and_durable(events, data):
    """Feature: ooc-platform-enhancement, Property 33: Event log is append-only.

    UPDATE and DELETE are rejected by the database, and all rows written before a restart
    are still present, unchanged, afterwards.

    Validates: Requirements 23.3, 23.4, 23.6
    """
    path = fresh_db_path()
    url = f"sqlite:///{path.as_posix()}"
    db = Database(url)
    try:
        log = EventLogService(db)
        for e in events:
            assert log.log(e["category"], e["key"], e["params"], severity=e["severity"], prev=e["prev"],
                           new=e["new"])
        written = snapshot(db)
        assert len(written) == len(events)

        target = data.draw(st.sampled_from(written))[0]
        statements = [
            ("update event_logs set severity = 'critical' where id = :i", {"i": target}),
            ("update event_logs set description_key = 'x'", {}),
            ("delete from event_logs where id = :i", {"i": target}),
            ("delete from event_logs", {}),
        ]
        for sql, params in statements:
            with pytest.raises(Exception, match="append-only"):
                with db.engine.begin() as c:
                    c.execute(text(sql), params)
        assert snapshot(db) == written
    finally:
        db.dispose()

    # "Restart": a new engine on the same file sees every row, and appending still works.
    reopened = Database(url)
    try:
        assert snapshot(reopened) == written
        assert EventLogService(reopened).log("system_error", "events.after_restart", {})
        after = snapshot(reopened)
        assert after[: len(written)] == written and len(after) == len(written) + 1
    finally:
        reopened.dispose()
