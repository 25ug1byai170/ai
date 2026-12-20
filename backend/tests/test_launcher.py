"""Pure helpers of tools/launch.py (imported by path): DB backup + rotation, migration detection,
sqlite URL parsing, user counting and the check_site freshness helper."""

from __future__ import annotations

import importlib.util
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"_tool_{name}", TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


launch = _load("launch")
check_site = _load("check_site")


def make_db(path: Path, revision: str | None = None, users: int = 0) -> Path:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    for _ in range(users):
        con.execute("INSERT INTO users DEFAULT VALUES")
    if revision is not None:
        con.execute("CREATE TABLE alembic_version (version_num TEXT)")
        con.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
    con.commit()
    con.close()
    return path


def test_backup_copies_database_contents(tmp_path):
    db = make_db(tmp_path / "organ_on_chip.db", "0001", users=2)
    target = launch.backup_database(db, tmp_path / "backups", revision="0001",
                                    now=datetime(2025, 1, 2, 3, 4, 5))
    assert target.name == "organ_on_chip-20250102-030405-0001.db"
    assert launch.count_users(target) == 2


def test_rotation_keeps_only_the_newest_five(tmp_path):
    db = make_db(tmp_path / "organ_on_chip.db", "0001")
    backups = tmp_path / "backups"
    for minute in range(8):
        launch.backup_database(db, backups, now=datetime(2025, 1, 1, 10, minute, 0))
    names = sorted(p.name for p in backups.glob("*.db"))
    assert len(names) == 5
    assert names[0] == "organ_on_chip-20250101-100300.db"   # the three oldest were removed
    assert names[-1] == "organ_on_chip-20250101-100700.db"


def test_rotation_ignores_other_files(tmp_path):
    (tmp_path / "other-20200101-000000.db").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("keep")
    launch.rotate_backups(tmp_path, "organ_on_chip", keep=1)
    assert (tmp_path / "other-20200101-000000.db").exists() and (tmp_path / "notes.txt").exists()


def test_migration_pending_rules(tmp_path):
    assert launch.migration_pending(tmp_path / "missing.db", "0002") is False          # fresh install
    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    assert launch.migration_pending(empty, "0002") is False
    old = make_db(tmp_path / "old.db", "0001")
    assert launch.migration_pending(old, "0002") is True
    current = make_db(tmp_path / "current.db", "0002")
    assert launch.migration_pending(current, "0002") is False
    assert launch.migration_pending(old, None) is True                                # unknown head: back up


def test_head_revision_matches_shipped_migrations():
    head = launch.head_revision()
    assert head is not None and head >= "0002"


@pytest.mark.parametrize("url,expected", [
    ("sqlite:///C:/data/x.db", Path("C:/data/x.db")),
    ("sqlite:////var/lib/x.db", Path("/var/lib/x.db")),
    ("sqlite:///data/x.db?mode=rw", Path("data/x.db")),
    ("sqlite:///:memory:", None),
    ("postgresql://u@h/db", None),
])
def test_sqlite_path_from_url(url, expected):
    assert launch.sqlite_path_from_url(url) == expected


def test_sqlite_path_default_is_project_data_file():
    assert launch.sqlite_path_from_url(None) == launch.ROOT / "data" / "organ_on_chip.db"


def test_count_users_handles_missing_file_and_table(tmp_path):
    assert launch.count_users(tmp_path / "nope.db") == 0
    bare = tmp_path / "bare.db"
    sqlite3.connect(bare).close()
    assert launch.count_users(bare) == 0
    assert launch.count_users(make_db(tmp_path / "u.db", users=3)) == 3


def test_newest_point_age(tmp_path):
    body = {"parameters": {
        "ph": {"series": {"simulated": {"points": [{"t": "2025-01-01T00:00:00+00:00", "v": 7.0},
                                                    {"t": "2025-01-01T00:00:10", "v": 7.1}]}}},
        "temperature": {"series": {"simulated": {"points": []}}}}}
    now = datetime.fromisoformat("2025-01-01T00:00:15+00:00")
    assert check_site.newest_point_age_s(body, now) == 5.0
    assert check_site.newest_point_age_s({"parameters": {}}, now) is None
