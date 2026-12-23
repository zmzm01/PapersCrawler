"""Isolated snapshot, rotation and restore drills."""

import hashlib
import json
import sqlite3
import zipfile
from contextlib import closing
from datetime import date, timedelta
from unittest.mock import Mock

import pytest

from local_pdf import local_pdf_path
from tools import backup_data, run_pipeline

_DOI = "10.1234/manual"
_PDF = b"%PDF-1.7\nmanual\n%%EOF\n"


@pytest.fixture
def data(tmp_path, monkeypatch):
    """Keep every backup test independent of the user's configuration."""
    monkeypatch.delenv("PAPERSCRAWLER_BACKUP_DIR", raising=False)
    directory = tmp_path / "data"
    pdf = local_pdf_path(directory / "mineru_output", _DOI)
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(_PDF)
    with closing(sqlite3.connect(directory / "papers.db")) as database:
        database.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE papers(doi TEXT PRIMARY KEY, mineru_pdf_manual INTEGER);
            INSERT INTO papers VALUES ('10.1234/automatic', 0);
            CREATE TABLE reviews(doi TEXT REFERENCES papers(doi));
        """)
    return directory


def test_live_wal_round_trip(data, tmp_path):
    """Include committed WAL changes, private records and only flagged PDFs."""
    path = data / "papers.db"
    with closing(sqlite3.connect(path)) as database:
        database.execute("INSERT INTO papers VALUES (?,1)", (_DOI,))
        database.execute("INSERT INTO reviews VALUES (?)", (_DOI,))
        database.commit()
        database.execute("INSERT INTO papers VALUES ('not-committed',0)")
        archive = backup_data.create_backup(data)
        assert database.in_transaction
    assert archive.stat().st_mode & 0o077 == 0
    assert backup_data.verify_backup(archive) == (2, 1)
    restored = tmp_path / "restored"
    assert backup_data.main(["restore", str(archive), str(restored)]) == 0
    assert local_pdf_path(restored / "mineru_output", _DOI).read_bytes() == _PDF
    with closing(sqlite3.connect(restored / "papers.db")) as database:
        assert database.execute("SELECT * FROM reviews").fetchall() == [(_DOI,)]
        assert database.execute("SELECT count(*) FROM papers").fetchone()[0] == 2
    original = hashlib.sha256(path.read_bytes()).digest()
    assert backup_data.main(["restore", str(archive), str(data)]) == 1
    assert hashlib.sha256(path.read_bytes()).digest() == original


@pytest.mark.parametrize("damage", ["checksum", "extra", "missing", "mismatch"])
def test_reject_invalid_archive(data, tmp_path, damage):
    """Reject malformed inventories before exposing an output directory."""
    archive = backup_data.create_backup(data)
    with zipfile.ZipFile(archive) as bundle:
        contents = {key: bundle.read(key) for key in bundle.namelist()}
    manifest = json.loads(contents["manifest.json"])
    if damage == "checksum":
        contents["papers.db"] += b"tamper"
    elif damage == "extra":
        contents["../escape"] = b"escape"
    elif damage == "missing":
        del contents["papers.db"]
    else:
        manifest["papers"] += 1
        contents["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(archive, "w") as bundle:
        for key, payload in contents.items():
            bundle.writestr(key, payload)
    target = tmp_path / "target"
    assert backup_data.main(["restore", str(archive), str(target)]) == 1
    assert not target.exists() and not (tmp_path / "escape").exists()
    assert not list(tmp_path.glob(".pc-restore-*"))


def test_missing_manual_pdf_and_foreign_keys_abort_publication(data):
    """Never publish an incomplete archive or rotate on failure."""
    with closing(sqlite3.connect(data / "papers.db")) as database:
        database.execute("INSERT INTO papers VALUES ('missing',1)")
        database.commit()
        with pytest.raises(ValueError, match="manual PDF"):
            backup_data.create_backup(data, daily=True)
        database.execute("INSERT INTO reviews VALUES ('unknown')")
        database.commit()
        with pytest.raises(ValueError, match="foreign_key_check"):
            backup_data.create_backup(data, daily=True)
    assert not list((data / "backups").iterdir())


def test_daily_reuse_and_rotation(data, tmp_path, monkeypatch):
    """Keep manual, foreign and symlinked backups outside the pruning scope."""
    directory = tmp_path / "private"
    monkeypatch.setenv("PAPERSCRAWLER_BACKUP_DIR", str(directory))
    current = backup_data.create_backup(data, daily=True)
    modified = current.stat().st_mtime_ns
    assert backup_data.create_backup(data, daily=True).stat().st_mtime_ns == modified
    manual = backup_data.create_backup(data)
    today = date.fromisoformat(current.stem[6:])
    daily = [current]
    for offset in range(1, 56):
        path = directory / f"daily-{today - timedelta(days=offset)}.zip"
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.comment = f"{backup_data._FORMAT}:{path.name}".encode()
        daily.append(path)
    foreign = directory / "daily-1999-01-01.zip"
    with zipfile.ZipFile(foreign, "w"):
        pass
    link = directory / "daily-1999-01-02.zip"
    link.symlink_to(manual)
    backup_data._prune(directory, today)
    assert all(path.exists() for path in daily[:7])
    assert sum(path.exists() for path in daily) == 11
    assert manual.exists() and foreign.exists() and link.is_symlink()


def test_daily_failure_reports_but_does_not_cancel_pipeline(data, monkeypatch):
    """A cron job can detect failed protection even when all stages succeeded."""
    monkeypatch.setattr(run_pipeline, "DB_PATH", data / "papers.db")
    monkeypatch.setattr(run_pipeline, "_setup_logging", Mock())
    monkeypatch.setattr(run_pipeline, "_run_auto_reset", Mock())
    monkeypatch.setattr(run_pipeline, "_send_final_notification", Mock())
    monkeypatch.setattr(run_pipeline, "create_backup", Mock(side_effect=OSError("disk full")))
    monkeypatch.setattr(run_pipeline, "run_daily", Mock())
    assert run_pipeline.main(["--daily"]) == 1
    run_pipeline.run_daily.assert_called_once()
