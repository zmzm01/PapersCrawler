"""Regression test for HIGH #4 (2026-07-24 Pipeline Review).

DatabaseClient must support context manager protocol and close() must be
idempotent. SQLite connections leak when clients are not released.
"""
import sys
import sqlite3
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from db.database import DatabaseClient  # noqa: E402


def _make_db_path() -> Path:
    """Return a fresh tmpfile path for an isolated DB."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    return Path(tmp.name)


def test_context_manager_closes_connection():
    """`with DatabaseClient(...) as db:` must close conn on exit."""
    db_path = _make_db_path()
    try:
        with DatabaseClient(str(db_path)) as db:
            assert db.conn is not None
            conn_ref = db.conn
        # After exit, conn must be None (closed)
        assert db.conn is None
        # The connection object should be closed
        # sqlite3 raises ProgrammingError on operations against closed conn
        with pytest.raises(sqlite3.ProgrammingError):
            conn_ref.execute("SELECT 1")
    finally:
        db_path.unlink(missing_ok=True)


def test_close_is_idempotent():
    """close() called twice must not raise."""
    db_path = _make_db_path()
    try:
        db = DatabaseClient(str(db_path))
        db.close()
        db.close()  # second call must not raise
        assert db.conn is None
    finally:
        db_path.unlink(missing_ok=True)


def test_explicit_close_with_context_manager():
    """close() inside `with` block must not raise on __exit__."""
    db_path = _make_db_path()
    try:
        with DatabaseClient(str(db_path)) as db:
            db.close()
        # __exit__ should handle already-closed gracefully
        assert db.conn is None
    finally:
        db_path.unlink(missing_ok=True)


def test_database_methods_have_one_owner():
    """Prevent a mixin from silently overriding another database method."""
    owners = {}
    for component in DatabaseClient.__mro__:
        if component is object:
            continue
        for name, method in vars(component).items():
            if not (callable(method) or isinstance(method, (classmethod, staticmethod))):
                continue
            assert name not in owners, (
                f"{component.__name__}.{name} conflicts with {owners[name]}.{name}"
            )
            owners[name] = component.__name__


def test_database_exports_share_types_with_implementations(tmp_path):
    """Keep exceptions, statuses and PDF results usable via the original imports."""
    from db.database import DataBaseDOINotExists, FetchStatus, PdfDownloadReservation

    with DatabaseClient(tmp_path / "papers.db") as database:
        database.init_db_papers()
        with pytest.raises(DataBaseDOINotExists):
            database.update_llm_summary("10/missing", "{}", FetchStatus.SUCCESS.value, "now")
        result = database.check_fulltext_download("10/test", "test")
        assert isinstance(result, PdfDownloadReservation)
