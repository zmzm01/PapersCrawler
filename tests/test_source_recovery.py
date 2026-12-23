"""Offline regressions for article readiness and independent OA recovery."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import requests

from common import Paper
from db.database import DatabaseClient
from pipeline import phase_e2
from pipeline.access import fetch_article, publisher_paused
from pipeline.phase_e2 import _openalex_pdf_candidates
from sources import open_pdf
from sources.openalex import OpenAlexClient, OpenAlexNotFoundError, OpenAlexRateLimited
from sources.publisher import (
    BasePublisherScraper,
    PageParseError,
    PublisherBotBlock,
    SourceAccessDenied,
)
from sources.retry import retry_after_seconds


def test_retry_after_accepts_seconds_and_http_date():
    """Both standard forms preserve waits longer than a local backoff cap."""
    assert retry_after_seconds("900") == 900
    expires = datetime.now(timezone.utc) + timedelta(seconds=900)
    assert 895 <= retry_after_seconds(format_datetime(expires, usegmt=True)) <= 900
    assert retry_after_seconds("bad header") is None


def test_openalex_cooldown_is_shared_with_other_dois():
    """A second DOI cannot send another request during the first DOI's cooldown."""
    session = Mock(headers={})
    response = requests.Response()
    response.url = "https://api.openalex.org/works/test"
    response.status_code = 429
    response.headers["Retry-After"] = "900"
    session.get.return_value = response
    with OpenAlexClient(session=session, backoff_max_seconds=5) as client:
        with pytest.raises(OpenAlexRateLimited) as first:
            client.fetch_by_doi("10.1000/rate")
        with pytest.raises(OpenAlexRateLimited) as second:
            client.fetch_by_doi("10.1000/another")
        assert first.value.seconds == 900
        assert second.value.seconds > 890
        assert client.request_count == 1
    session.get.assert_called_once()


@pytest.mark.parametrize("miss", [OpenAlexNotFoundError("missing"), None])
def test_e2_openalex_caches_completed_misses_only(tmp_path, miss):
    """A miss is durable while a DOI with approved data needs no negative entry."""
    paper = {"doi": "10.1000/miss", "publisher": "aps", "pdf_url": None}
    client = SimpleNamespace(
        fetch_by_doi=Mock(side_effect=miss, return_value=SimpleNamespace(locations=[])),
    )
    with DatabaseClient(tmp_path / "test.db") as db:
        db.init_db_papers()
        assert _openalex_pdf_candidates(db, paper, client) == []
        assert _openalex_pdf_candidates(db, paper, client) == []
        assert db.fulltext_oa_lookup_deferred(paper["doi"])
        client.fetch_by_doi.assert_called_once_with(paper["doi"])
        client.fetch_by_doi = Mock(side_effect=requests.ConnectionError())
        failed = {**paper, "doi": "10.1000/transient"}
        assert _openalex_pdf_candidates(db, failed, client) == []
        assert not db.fulltext_oa_lookup_deferred(failed["doi"])
        assert not publisher_paused(db, "openalex")


@pytest.mark.parametrize(
    ("headers", "status", "error"),
    [({"CF-Mitigated": "challenge"}, 403, PublisherBotBlock), ({}, 403, SourceAccessDenied)],
)
def test_main_document_access_decision_is_terminal(tmp_path, headers, status, error):
    """The access decision is made before reading or reloading the document."""
    scraper = BasePublisherScraper(tmp_path)
    scraper.page = Mock(url="https://example.test/article")
    scraper.page.goto.return_value = SimpleNamespace(
        headers=headers, status=status, url=scraper.page.url,
    )
    with pytest.raises(error):
        fetch_article(
            scraper, scraper.page.url, "10.1000/current",
            float("inf"), 30, need_abstract=True,
        )
    scraper.page.goto.assert_called_once()
    scraper.page.reload.assert_not_called()
    assert scraper.last_page_diagnostics["response"]["http_status"] == status
    assert scraper.last_page_diagnostics["response"]["final_host"] == "example.test"


def test_article_retries_transient_navigation_and_rejects_other_doi(tmp_path, monkeypatch):
    """An interrupted navigation may retry once but cannot return another paper."""
    clock = [0.0]
    fake_time = SimpleNamespace(monotonic=lambda: clock[0])
    for module in ("base", "pages"):
        monkeypatch.setattr(f"sources.publishers.{module}.time", fake_time)
    scraper = BasePublisherScraper(tmp_path)
    scraper.page = Mock(url="https://example.test/article")
    scraper.page.goto.side_effect = [TimeoutError("navigation"), None]
    scraper.page.content.return_value = "<title>Article</title>"
    scraper.page.title.return_value = "Article"

    def wait(milliseconds):
        clock[0] += milliseconds / 1000

    scraper.page.wait_for_timeout.side_effect = wait
    scraper.parse_page = lambda: Paper(doi="10.1000/other", title="Other", abstract="Abstract")
    with pytest.raises(PageParseError, match="fields unavailable.*missing=doi_mismatch"):
        fetch_article(
            scraper, scraper.page.url, "10.1000/current", 2, 2, need_abstract=True,
        )
    assert scraper.page.goto.call_count == 2
    assert scraper.source_request_count == 2


def test_e2_prefers_existing_publisher_pdf_to_author_manuscript(monkeypatch):
    """A known formal PDF is attempted before an accepted author copy."""
    formal = "https://journals.aps.org/example.pdf"
    manuscript = "https://repository.example/manuscript.pdf"
    paper = {
        "doi": "10.1000/ordering", "publisher": "aps", "pdf_url": formal,
    }
    monkeypatch.setattr(
        phase_e2, "resolve_candidates",
        lambda *_: [
            {"url": manuscript, "source": "openalex", "version": "acceptedVersion",
             "verified_oa": True},
            {"url": formal, "source": "publisher"},
        ],
    )
    download = Mock(return_value=(b"%PDF-1.7 formal", {}))
    monkeypatch.setattr(phase_e2, "_publisher_download", download)
    open_download = Mock(side_effect=AssertionError("Author copy must not be downloaded"))
    monkeypatch.setattr(phase_e2, "fetch_open_pdf", open_download)
    assert phase_e2._fetch_pdf(SimpleNamespace(), None, "aps", paper, (), False, lambda: None)[0]
    assert download.call_args.args[5] == [{"url": formal, "source": "publisher"}]
    open_download.assert_not_called()


def test_e2_defers_candidate_resolution_when_quota_is_full(tmp_path, monkeypatch):
    """Exhausted quota does not trigger metadata or publisher requests."""
    resolve = Mock(side_effect=AssertionError("Candidate resolution must be deferred"))
    monkeypatch.setattr(phase_e2, "resolve_candidates", resolve)
    monkeypatch.setattr(phase_e2.CFG, "FULLTEXT_DOWNLOAD_DAILY_MAX", 1)
    with DatabaseClient(tmp_path / "papers.db") as database:
        database.init_db_papers()
        assert database.reserve_fulltext_download("10/test/used", "aps").status == "reserved"
        paper = {"doi": "10/test/deferred", "publisher": "aps"}
        result = phase_e2._fetch_pdf(database, None, "aps", paper, (), True, lambda: None)
        assert result == (None, {"deferred": True})
        assert database.conn.execute("SELECT COUNT(*) FROM fulltext_download_events").fetchone()[0] == 1
    resolve.assert_not_called()


@pytest.mark.parametrize("payload", [b"%PDF-1.7\ntext", b"<html>Not a PDF</html>"])
def test_open_pdf_checks_pdf_signature(monkeypatch, payload):
    """A successful HTTP response must still have the PDF file signature."""
    session = MagicMock(headers={})
    session.__enter__.return_value = session
    response = Mock(status_code=200, is_redirect=False, headers={}, url="https://example.test/x")
    response.iter_content.return_value = [payload]
    session.get.return_value.__enter__.return_value = response
    monkeypatch.setattr(open_pdf.requests, "Session", lambda: session)
    monkeypatch.setattr(open_pdf, "_public_host", lambda _url: "example.test")
    if payload.startswith(b"%PDF-"):
        assert open_pdf.fetch_open_pdf("https://example.test/x", float("inf"), bool, {}) == payload
    else:
        with pytest.raises(ValueError, match="Invalid PDF signature"):
            open_pdf.fetch_open_pdf("https://example.test/x", float("inf"), bool, {})
    session.get.assert_called_once()


def test_daily_wait_uses_remaining_window_after_ready_work(tmp_path, monkeypatch):
    """Prior work shortens the wait. Manual and distant cases never extend it."""
    from db import metadata
    from pipeline import cooldowns

    now = 1000
    events = []

    def sleep(delay):
        nonlocal now
        events.append(delay)
        now += delay

    clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now, sleep=sleep)
    monkeypatch.setattr(metadata, "time", clock)
    monkeypatch.setattr(cooldowns, "time", clock)
    monkeypatch.setattr(phase_e2, "MINERU_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(phase_e2, "MinerUParser", Mock())
    monkeypatch.setattr(phase_e2.CFG, "MINERU_TOKEN", "test")
    monkeypatch.setattr(phase_e2.CFG, "SKIP_PHASE_E2", False)
    monkeypatch.setattr(phase_e2.CFG, "OPENALEX_ENABLED", False)

    def fetch(db, browser, publisher, paper, *args):
        nonlocal now
        events.append(publisher)
        if publisher == "iop":
            now += 90
        if db.publisher_rate_limited(publisher):
            return None, {"deferred": True}
        return None, {"failure_kind": "daily_limit"}

    monkeypatch.setattr(phase_e2, "_fetch_pdf", fetch)
    with DatabaseClient(tmp_path / "papers.db") as database:
        database.init_db_papers()
        for publisher, seconds, manual in (
            ("aps", 120, 0), ("aip", 300, 0), ("science", 900, 1), ("optica", 901, 0),
            ("iop", 0, 0),
        ):
            database.conn.execute(
                """INSERT INTO papers (doi, publisher, relevance_screen_status,
                   relevance_screen_category, mineru_pdf_manual)
                   VALUES (?, ?, 'success', 'B', ?)""",
                ("10/" + publisher, publisher, manual),
            )
            database.defer_publisher_until(publisher, 1000 + seconds)
        window = cooldowns.DailyCooldownWindow(1300)
        record = Mock(wraps=phase_e2._record_deferral)
        monkeypatch.setattr(phase_e2, "_record_deferral", record)
        phase_e2.phase_e2_mineru(database, window)
        assert events == ["iop", "aps", "aip", "science", "optica", 30, "aps", 180, "aip"]
        assert window.waited == 210
        assert record.call_count == 5
        assert [call.args[2] for call in record.call_args_list[-2:]] == ["daily_limit"] * 2


def test_renewed_cooldown_and_changed_eligibility(monkeypatch):
    """A renewed pause never extends the deadline or requeues completed work."""
    from pipeline import cooldowns

    class Queue:
        def publisher_cooldowns(self):
            return {"aps": 2500}

        def get_relevance_screen_candidates(self, **kwargs):
            return []

    clock = Mock()
    clock.time.return_value = 1100
    monkeypatch.setattr(cooldowns, "time", clock)
    window = cooldowns.DailyCooldownWindow(1300)
    for reason in ("daily_limit", "publisher_limit", "rate_limited"):
        assert not window.postpone("aps", {"doi": "test"}, reason, 1200)
    for flag in ("mineru_pdf_manual", "_quota_reserved"):
        assert not window.postpone("aps", {"doi": "test", flag: True}, "publisher_cooldown", 1200)
    assert window.postpone("aps", {"doi": "test"}, "publisher_cooldown", 1200)
    queue = Queue()
    queue.get_relevance_screen_candidates = Mock(return_value=[{"publisher": "aps", "doi": "test"}])
    assert len(list(window.retries(queue, bool))) == 1
    assert window.postpone("aps", {"doi": "test"}, "publisher_cooldown", 1200)
    queue.get_relevance_screen_candidates.return_value = []
    assert not list(window.retries(queue, bool))
    clock.sleep.assert_not_called()


def test_phase_c_only_charges_visited_papers(tmp_path, monkeypatch):
    """A paused publisher or interrupted group leaves capacity for other sources."""
    from pipeline import phase_c

    monkeypatch.setattr(phase_c.CFG, "MAX_PAPERS_PER_PHASE", 2)
    monkeypatch.setattr(phase_c.CFG, "SKIP_PHASE_C", False)
    monkeypatch.setattr(phase_c.CFG, "PREFETCH_NON_RESEARCH", False)
    monkeypatch.setattr(phase_c, "time", Mock())
    scrape = Mock(return_value=1)
    monkeypatch.setattr(phase_c, "_scrape_publisher", scrape)
    with DatabaseClient(tmp_path / "papers.db") as database:
        database.init_db_papers()
        publishers = ["aip", "aps", "iop"]
        for publisher in publishers:
            for i in range(2):
                database.insert_rss_basicinfo(
                    f"10/{publisher}{i}", "title", "url", "journal", publisher, "2026",
                )
        database.defer_publisher_until("aip", 9999999999)
        phase_c.phase_c_publisher(database, [{"publisher": name} for name in publishers])
    assert [(call.args[1], len(call.args[2])) for call in scrape.call_args_list] == [
        ("aps", 2), ("iop", 1),
    ]
    phase_c.time.sleep.assert_called_once_with(15)


def test_cooldown_refreshes_known_oa_for_independent_repository(monkeypatch):
    """A blocked publisher location must not hide a new repository copy."""
    known = {"url": "https://journals.aps.org/a.pdf", "verified_oa": True,
             "version": "publishedVersion"}
    new = dict(known, url="https://repository.example/a.pdf", version="acceptedVersion")
    monkeypatch.setattr(phase_e2, "resolve_candidates", lambda *_: [known])
    monkeypatch.setattr(phase_e2, "publisher_paused", lambda _, name: name == "aps")
    monkeypatch.setattr(phase_e2, "_openalex_pdf_candidates", lambda *_: [known, new])
    monkeypatch.setattr(phase_e2, "_claim_download", lambda *_: True)
    download = Mock(return_value=b"%PDF-1.7")
    monkeypatch.setattr(phase_e2, "fetch_open_pdf", download)
    paper = {"doi": "10/test", "publisher": "aps", "pdf_url": known["url"]}
    result = phase_e2._fetch_pdf(
        SimpleNamespace(), None, "aps", paper, (), False, lambda: None, Mock(),
    )
    assert result[0] == b"%PDF-1.7"
    assert download.call_count == 1
    assert download.call_args.args[0] == new["url"]


def test_navigation_identifies_proxy_failure(tmp_path):
    """An explicit proxy error is distinct from an ordinary slow document."""
    from pipeline.phase_c import _page_failure_kind
    from sources.publisher import ArticleNavigationError

    scraper = BasePublisherScraper(tmp_path)
    scraper.page = Mock(url="https://example.test/article")
    scraper.page.goto.side_effect = RuntimeError("net::ERR_PROXY_CONNECTION_FAILED")
    with pytest.raises(ArticleNavigationError) as caught:
        fetch_article(scraper, scraper.page.url, "10/test", float("inf"), 30)
    assert _page_failure_kind(caught.value) == "proxy_connection"
    scraper.page.goto.assert_called_once()


def test_http_429_persists_deferral_reason(tmp_path, monkeypatch):
    """The first rate-limited DOI retains its reason after cooldown expires."""
    monkeypatch.setattr(phase_e2, "MINERU_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(
        phase_e2, "_fetch_pdf", Mock(side_effect=phase_e2.SourceRateLimited("60")),
    )
    counts = {"deferred": 0}
    with DatabaseClient(tmp_path / "papers.db") as database:
        database.init_db_papers()
        database.conn.execute(
            """INSERT INTO papers (doi, publisher, relevance_screen_status,
               relevance_screen_category) VALUES ('10/test', 'aps', 'success', 'A')"""
        )
        phase_e2._process_group(
            database, None, "aps", [{"doi": "10/test"}],
            SimpleNamespace(route=None), (), False, counts,
        )
        database.conn.execute("DELETE FROM publisher_rate_limits")
        rows, total, _ = database.get_e2_failures("", 1, 10)
        assert total == counts["deferred"] == 1
        assert rows[0]["defer_reason"] == "rate_limited"
