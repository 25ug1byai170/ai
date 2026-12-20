"""Shared helpers for the property tests: cheap Argon2 hasher and fast per-example SQLite copies."""

from __future__ import annotations

import itertools
import shutil
import tempfile
from pathlib import Path

from argon2 import PasswordHasher

from app.database.base import Database

# Low-cost Argon2id parameters (argon2 requires memory_cost >= 8 * parallelism).
FAST_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)

_ROOT = Path(tempfile.mkdtemp(prefix="ooc_prop_"))
_counter = itertools.count()
_template: Path | None = None


def _template_path() -> Path:
    """A fully migrated (head) database file, built once per process."""
    global _template
    if _template is None:
        path = _ROOT / "template.db"
        db = Database(f"sqlite:///{path.as_posix()}")
        db.upgrade()
        db.dispose()
        _template = path
    return _template


def fresh_db_path() -> Path:
    """A new copy of the migrated template (much cheaper than running Alembic per example)."""
    dest = _ROOT / f"db_{next(_counter)}.db"
    shutil.copyfile(_template_path(), dest)
    return dest


def fresh_db() -> Database:
    return Database(f"sqlite:///{fresh_db_path().as_posix()}")


def scratch_path(name: str) -> Path:
    p = _ROOT / f"{next(_counter)}_{name}"
    return p
