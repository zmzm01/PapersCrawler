"""Offline checks for source quality denominators and recovery events."""

from datetime import datetime, timedelta
from io import BytesIO

import pytest

from db.database import DatabaseClient
from web import pdf_identity
from web.source_quality import _report, _SHANGHAI


@pytest.mark.parametrize(("body", "expected"), [
    ("DOI: 10.1126/test", "matched"),
    ("https://doi.org/10.1126/other", "mismatch"),
    ("References\nDOI: 10.1126/other", "unknown"),
    ("DOI: 10.1126/abc\nDOI: 10.1126/test", "unknown"),
    ("Cover\f10.1126/Test", "matched"),
])
def test_pdf_doi(body, expected, monkeypatch):
    """Never leave the upload cursor at EOF after text extraction."""
    def extract(*args, stdin, stdout, **kwargs):
        stdin.read()
        stdout.write(body.encode())

    monkeypatch.setattr(pdf_identity.subprocess, "run", extract)
    upload = BytesIO(b"%PDF-")
    assert pdf_identity._pdf_identity(upload, "10.1126/test") == expected
    assert upload.tell() == 0


def test_source_quality(tmp_path):
    """Exclude skipped attempts and group retries separately from distinct papers."""
    with DatabaseClient(tmp_path / "db") as db:
        db.init_db_papers()
        doi = "10.1126/test"
        db.insert_rss_basicinfo(doi, "Example", "https://example.org", "Science", "science", "2026")
        now = datetime.now(_SHANGHAI)
        for age, result in [(9, "success"), (1, "failed"), (1, "skipped")]:
            db.record_browser_backend_event(
                "C", "science", doi, "page_fetch", "camoufox", result,
                failure_kind="bot_block" if result == "failed" else None,
                response={"transport": "browser"},
            )
            db.conn.execute("UPDATE browser_backend_events SET attempted_at=? WHERE id=last_insert_rowid()",
                            ((now - timedelta(days=age)).isoformat(),))
        for _ in range(2):
            db.record_e2_deferral(doi, "daily_limit")
        db.reset_mineru_parse(doi, imported_pdf=True)
        db.update_mineru_result(doi, "", "dir", "success", "now")
        report = _report(db.conn, 7, doi)
        assert report["trends"][0][3:] == ("0/1 · 0%", "1/1 · 100%", "1/1 · 100%", "0/1 · 0%")
        assert report["operations"]["skipped"] == 1
        assert report["summaries"][0][1:5] == (1, "1/1 · 100%", "1/1 · 100%", 1)
        assert len(report["history"]) == 6
        assert _report(db.conn, 7, doi.upper())["history"] == report["history"]
        assert not _report(db.conn, 7, "other")["history"]


def test_history_indexes_after_upgrade(tmp_path):
    """Use DOI and time bounds for both history queries after migration."""
    with DatabaseClient(tmp_path / "db") as db:
        db.init_db_papers()
        db.conn.execute("DROP INDEX e2_doi_nocase")
        db.conn.execute("DROP INDEX idx_browser_events_doi_nocase")
        db.conn.execute("CREATE INDEX e2_doi ON e2_events(doi, occurred_at)")
        db.init_db_papers()
        statements = []
        db.conn.set_trace_callback(statements.append)
        try:
            _report(db.conn, 90, "10.1126/TEST")
        finally:
            db.conn.set_trace_callback(None)
        plans = [
            row["detail"]
            for statement in statements
            for row in db.conn.execute("EXPLAIN QUERY PLAN " + statement)
        ]
        for index in ("e2_doi_nocase", "idx_browser_events_doi_nocase"):
            assert any(index in plan and "doi=?" in plan for plan in plans)
