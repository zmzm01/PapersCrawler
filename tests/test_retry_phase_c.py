"""Offline checks for targeted Phase C retries."""

from unittest.mock import Mock

from db.database import DatabaseClient
from tools import retry_phase_c


def test_targeted_retry_respects_cooldown_and_scope(tmp_path, monkeypatch):
    """Preview and cooldown do not launch a browser or reset unrelated rows."""
    path = tmp_path / "papers.db"
    monkeypatch.setattr(retry_phase_c, "DB_PATH", path)
    monkeypatch.setattr(retry_phase_c, "load_publishers", lambda: [{"publisher": "aps"}])
    with DatabaseClient(path) as database:
        database.init_db_papers()
        for doi in ("10/test", "10/other"):
            database.insert_rss_basicinfo(
                doi, "Title", "https://example.test/paper", "Journal", "aps", "2026",
            )
        database.defer_publisher_until("aps", 4102444800)

    def retry(database, publisher, papers, *, manual):
        assert manual and publisher == "aps"
        assert [row["doi"] for row in papers] == ["10/test"]
        database.update_publisher_page("10/test", "text", "[]", "", "", "success", "now")

    scraper = Mock(side_effect=retry)
    monkeypatch.setattr(retry_phase_c, "_scrape_publisher", scraper)
    assert retry_phase_c.main(["10/test", "--run"]) == 2
    with DatabaseClient(path) as database:
        database.conn.execute("DELETE FROM publisher_rate_limits")
        database.conn.commit()
    assert retry_phase_c.main(["10/TEST"]) == 0
    scraper.assert_not_called()
    assert retry_phase_c.main(["10/test", "--run"]) == 0
    assert retry_phase_c.main(["10/test", "--run"]) == 2
    scraper.assert_called_once()
    assert retry_phase_c.main(["10/other"]) == 0
