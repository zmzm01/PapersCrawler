"""Regression tests for local PDF import persistence."""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from db.database import DatabaseClient
import tools.import_local_pdf as import_local_pdf


def test_main_persists_pending_status_after_copying_pdf(tmp_path, monkeypatch, capsys):
    """Local import must commit the pending status, not only report rowcount."""
    database_path = tmp_path / "papers.db"
    output_dir = tmp_path / "mineru_output"
    source_pdf = tmp_path / "source.pdf"
    source_pdf.write_bytes(b"%PDF-1.7\nlocal test PDF\n%%EOF\n")

    with DatabaseClient(database_path) as database:
        database.init_db_papers()
        database.conn.execute(
            "INSERT INTO papers (doi, mineru_parse_status, mineru_parse_error) "
            "VALUES (?, ?, ?)",
            ("10.1103/test-local-import", "failed", "old error"),
        )
        database.conn.commit()

    monkeypatch.setattr(import_local_pdf, "DB_PATH", database_path)
    monkeypatch.setattr(import_local_pdf, "MINERU_OUTPUT_DIR", output_dir)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_local_pdf.py",
            "--doi",
            "10.1103/TEST-LOCAL-IMPORT",
            "--pdf",
            str(source_pdf),
        ],
    )

    import_local_pdf.main()

    destination = output_dir / "10.1103_test-local-import" / "paper.pdf"
    assert destination.read_bytes() == source_pdf.read_bytes()
    assert "影响行数=1" in capsys.readouterr().out

    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            "SELECT mineru_parse_status, mineru_parse_error, mineru_parse_date, mineru_pdf_manual "
            "FROM papers WHERE doi = ?",
            ("10.1103/test-local-import",),
        ).fetchone()

    assert row == ("pending", None, None, 1)


def test_import_rejects_unknown_doi_before_writing(tmp_path, monkeypatch):
    """An unknown DOI keeps exit code 3 and leaves no orphan PDF."""
    output_dir = tmp_path / "mineru_output"
    source = tmp_path / "paper.pdf"
    source.write_bytes(b"%PDF-1.7\nsource\n%%EOF\n")
    monkeypatch.setattr(import_local_pdf, "DB_PATH", tmp_path / "papers.db")
    monkeypatch.setattr(import_local_pdf, "MINERU_OUTPUT_DIR", output_dir)
    with pytest.raises(SystemExit) as error:
        import_local_pdf.import_pdf("10.1103/missing", source)
    assert error.value.code == 3
    assert not output_dir.exists()


def test_import_copy_failure_preserves_existing_pdf_and_status(tmp_path, monkeypatch):
    """A failed staged copy cannot replace the PDF or queue a partial file."""
    database_path = tmp_path / "papers.db"
    output_dir = tmp_path / "mineru_output"
    doi = "10.1103/copy-failure"
    with DatabaseClient(database_path) as database:
        database.init_db_papers()
        database.conn.execute(
            "INSERT INTO papers (doi, mineru_parse_status) VALUES (?, 'failed')", (doi,),
        )
        database.conn.commit()
    source = tmp_path / "source.pdf"
    source.write_bytes(b"%PDF-1.7\nreplacement\n%%EOF\n")
    previous = output_dir / "10.1103_copy-failure" / "paper.pdf"
    previous.parent.mkdir(parents=True)
    previous.write_bytes(b"%PDF-1.7\noriginal\n%%EOF\n")
    monkeypatch.setattr(import_local_pdf, "DB_PATH", database_path)
    monkeypatch.setattr(import_local_pdf, "MINERU_OUTPUT_DIR", output_dir)

    def fail_copy(_source, staged):
        staged.write_bytes(b"%PDF-partial")
        raise OSError("copy failed")

    monkeypatch.setattr(import_local_pdf.shutil, "copy2", fail_copy)
    with pytest.raises(OSError, match="copy failed"):
        import_local_pdf.import_pdf(doi, source)
    assert previous.read_bytes() == b"%PDF-1.7\noriginal\n%%EOF\n"
    assert list(previous.parent.iterdir()) == [previous]
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT mineru_parse_status FROM papers").fetchone() == ("failed",)
