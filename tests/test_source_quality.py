"""Offline checks for source quality denominators and recovery events."""

from datetime import datetime, timedelta

from db.database import DatabaseClient
from web.source_quality import _report, _SHANGHAI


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
        assert not _report(db.conn, 7, "other")["history"]
