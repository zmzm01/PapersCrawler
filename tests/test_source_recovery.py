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
    monkeypatch.setattr("sources.publisher.time", fake_time)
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
        "_pdf_candidates": [
            {"url": manuscript, "source": "openalex", "version": "acceptedVersion",
             "verified_oa": True},
            {"url": formal, "source": "publisher"},
        ],
    }
    download = Mock(return_value=(b"%PDF-1.7 formal", {}))
    monkeypatch.setattr(phase_e2, "_publisher_download", download)
    open_download = Mock(side_effect=AssertionError("Author copy must not be downloaded"))
    monkeypatch.setattr(phase_e2, "fetch_open_pdf", open_download)
    assert phase_e2._fetch_pdf(SimpleNamespace(), None, "aps", paper, (), False, lambda: None)[0]
    assert download.call_args.args[5] == [{"url": formal, "source": "publisher"}]
    open_download.assert_not_called()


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
