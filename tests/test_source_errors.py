"""Regression coverage for source error evidence and the WebUI listing."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from starlette.requests import Request

from db.database import DatabaseClient
from pipeline import phase_c, phase_e2
from pipeline.access import AccessRoute
from sources.publisher import BasePublisherScraper, PublisherBotBlock
from sources.response_evidence import response_evidence
from web import app as web_app
from web import shared

RAY_ID = "0a1b2c3d4e5f6789-IAD"


def _challenge(url):
    response = requests.Response()
    response.url = url
    response.status_code = 403
    response.headers.update({
        "CF-Mitigated": "challenge",
        "CF-RAY": RAY_ID,
        "Set-Cookie": "secret-cookie",
    })
    return response


def test_response_evidence_tracks_login_without_retaining_secrets():
    """Retain safe headers and recognize a login destination in a redirect."""
    redirect = requests.Response()
    redirect.url = "https://publisher.test/doi"
    redirect.status_code = 302
    redirect.headers["Location"] = "https://login.test/sign-in?code=secret-login"
    assert response_evidence(redirect) == {
        "http_status": 302, "final_host": "publisher.test", "login_redirect": True,
    }
    response = _challenge("https://name:secret@hostname.test/sign-in?token=secret-token")
    assert response_evidence(response) == {
        "http_status": 403,
        "final_host": "hostname.test",
        "login_redirect": True,
        "cf_ray": RAY_ID,
        "cf_mitigated": "challenge",
    }


def test_access_evidence_reaches_phase_events_and_filtered_page(tmp_path, monkeypatch):
    """A blocked prewarm and a blocked PDF request have distinct audit operations."""
    database_path = tmp_path / "papers.db"
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    monkeypatch.setattr(phase_c.CFG, "PREFETCH_NON_RESEARCH", False)

    class PrewarmScraper(BasePublisherScraper):
        prewarm_url = "https://publisher.test"

    prewarm = PrewarmScraper(tmp_path)
    prewarm.page = Mock()
    prewarm.page.goto.return_value = _challenge(prewarm.prewarm_url)
    prewarm.close = Mock()
    monkeypatch.setattr(phase_c, "create_scraper", lambda *args, **kwargs: prewarm)

    downloader = BasePublisherScraper(tmp_path)

    def download(url, page_url=None):
        downloader._record_pdf_transport(route="requests_direct", requested_url=url)
        downloader._check_pdf_response(_challenge(url))

    downloader.download_pdf = download
    first_doi = "10.1000/prewarm"
    second_doi = "10.1000/pdf#part"
    with DatabaseClient(database_path) as db:
        db.init_db_papers()
        db.insert_rss_basicinfo(first_doi, "Title", "https://publisher.test/paper", "J", "aip", "2026")
        phase_c._scrape_publisher(db, "aip", [{
            "doi": first_doi, "title": "Title", "page_url": "https://publisher.test/paper",
        }])
        browser = SimpleNamespace(open=lambda *args: downloader)
        with pytest.raises(PublisherBotBlock):
            phase_e2._download_candidates(
                db, browser, "aps", {"doi": second_doi},
                AccessRoute("camoufox", None, "direct"),
                [{"url": "https://pdf.test/sign-in?token=secret-pdf"}],
            )
        db.record_browser_backend_event(
            "C", "nature", "10.1000/old", "page_fetch", "camoufox", "failed",
            error="Historical URL https://host.test/?token=old-secret",
        )
        rows = db.get_source_errors()
        assert {row["operation"] for row in rows} == {"prewarm", "page_fetch", "pdf_download"}
        pdf = next(row for row in rows if row["operation"] == "pdf_download")
        assert json.loads(pdf["response_json"])["final_host"] == "pdf.test"
        assert "secret-pdf" not in pdf["response_json"]
        assert all(row["operation"] != "page_fetch" for row in rows if row["doi"] == first_doi)

    request = Request({"type": "http", "method": "GET", "path": "/source-errors", "headers": []})
    listing = web_app.source_errors_page(request).body.decode()
    assert "来源预热" in listing and "PDF 请求" in listing
    assert "requests_direct" in listing
    assert "没有响应证据" in listing and "old-secret" not in listing
    filtered = web_app.source_errors_page(request, phase="E2", doi=second_doi.upper()).body.decode()
    assert "HTTP 403" in filtered and RAY_ID in filtered
    assert "检测到登录地址" in filtered and first_doi not in filtered
    assert "secret-pdf" not in filtered
