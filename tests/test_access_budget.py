"""Offline checks for shared publisher navigation and prewarm budgets."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from common import Paper
from config import CFG
import pipeline.access as access
import pipeline.phase_c as phase_c
import sources.publisher as publisher


@pytest.fixture
def clock(monkeypatch):
    """Provide a deterministic monotonic clock without real waiting."""
    elapsed = [0.0]

    def sleep(seconds):
        elapsed[0] += seconds

    fake = SimpleNamespace(monotonic=lambda: elapsed[0], sleep=sleep)
    for module in ("base", "pages", "pdf", "diagnostics"):
        monkeypatch.setattr(f"sources.publishers.{module}.time", fake)
    monkeypatch.setattr(phase_c, "time", fake)
    monkeypatch.setattr(access, "time", fake)
    return elapsed, sleep


def test_fetch_retries_share_deadline(tmp_path, monkeypatch, clock):
    """A second fetch consumes the first fetch's remaining budget."""
    elapsed, sleep = clock
    scraper = publisher.BasePublisherScraper(tmp_path)
    scraper._paper_deadline = 12
    scraper.page = Mock()
    scraper.page.goto.side_effect = lambda *_args, **_kwargs: sleep(2)
    scraper.page.wait_for_timeout.side_effect = lambda delay: sleep(delay / 1000)
    scraper.page.content.return_value = "<title>Article</title>"
    scraper.page.title.return_value = "Article"
    monkeypatch.setattr(CFG, "PUBLISHER_CHALLENGE_MAX_RELOADS", 0)
    scraper.fetch_page("https://example.test", timeout=5000)
    assert elapsed[0] == 7
    with pytest.raises(publisher.AccessBudgetExceeded):
        scraper.fetch_page("https://example.test", timeout=5000)
    assert elapsed[0] == 12
    assert scraper._operation_deadline is None
    assert all(call.kwargs["timeout"] > 0 for call in scraper.page.goto.call_args_list)


def test_pdf_prewarm_exhaustion_still_downloads(tmp_path, monkeypatch, clock, caplog):
    """A slow auxiliary article page must not prevent a reachable PDF."""
    elapsed, sleep = clock
    monkeypatch.setattr(CFG, "PUBLISHER_PREWARM_BUDGET_SECONDS", 5)
    scraper = publisher.BasePublisherScraper(tmp_path)
    scraper.page = Mock()

    def goto(*_args, **kwargs):
        sleep(kwargs["timeout"] / 1000)
        raise TimeoutError("navigation slow")

    scraper.page.goto.side_effect = goto
    scraper.page.content.return_value = "<title>Article</title>"
    scraper.page.url = "https://example.test/article"
    scraper.page.evaluate.return_value = "ua"
    scraper._http_get_with_cookies = Mock(return_value=b"%PDF-1.7")
    assert scraper.download_pdf(
        "https://example.test/file.pdf", page_url=scraper.page.url,
    ) == b"%PDF-1.7"
    assert elapsed[0] == 5
    scraper._http_get_with_cookies.assert_called_once()
    assert scraper._operation_deadline is None
    assert "论文页预热失败（时间上限 5 秒），继续尝试 PDF URL" in caplog.text


def test_challenge_reload_wait_is_bounded(tmp_path, monkeypatch, clock):
    """Challenge reloads cannot independently restart the paper budget."""
    elapsed, sleep = clock
    monkeypatch.setattr(CFG, "PUBLISHER_PAPER_BUDGET_SECONDS", 12)
    monkeypatch.setattr(CFG, "PUBLISHER_CHALLENGE_MAX_RELOADS", 5)
    scraper = publisher.BasePublisherScraper(tmp_path)
    scraper.page = Mock()
    scraper.page.wait_for_timeout.side_effect = lambda delay: sleep(delay / 1000)
    scraper.page.content.return_value = "<title>Just a moment...</title>"
    scraper.page.title.return_value = "Just a moment..."
    scraper._is_cf_challenge_page = lambda *_args: True
    with pytest.raises(publisher.AccessBudgetExceeded):
        scraper.fetch_page("https://example.test", timeout=5000)
    assert elapsed[0] == 12
    scraper.page.reload.assert_called_once()


def test_phase_c_stops_after_explicit_challenge(monkeypatch, clock):
    """A challenge must not be replayed through another route."""
    elapsed, sleep = clock
    launches = []
    budget = 60

    def factory(publisher_key, **kwargs):
        launches.append((publisher_key, kwargs["browser_backend"], kwargs["proxy_override"]))
        scraper = Mock(html="<title>Just a moment...</title>")
        scraper.fetch_page.side_effect = lambda *_args, **_kwargs: fail(scraper)
        return scraper

    def fail(scraper):
        assert scraper._paper_deadline - elapsed[0] == budget
        sleep(budget)
        raise publisher.AccessBudgetExceeded("Publisher article page access", budget)

    db = Mock()
    db.get_pending_publisher_papers.return_value = [{
        "doi": "10/test", "page_url": "https://example.test/10/test",
        "title": "research",
    }]
    db.get_papers_by_status_and_publisher.return_value = []
    db.record_publisher_page_failure.return_value = 1
    monkeypatch.setattr(phase_c, "create_scraper", factory)
    for setting, value in {
        "SKIP_PHASE_C": False, "MAX_PAPERS_PER_PHASE": 0,
        "PHASE_C_ATTEMPT_BUDGET_SECONDS": budget,
        "BROWSER_PRIMARY_BACKEND": "camoufox",
        "BROWSER_FALLBACK_BACKEND": "cloakbrowser",
        "BROWSER_FALLBACK_ON_TASK_FAILURE": True,
        "PUBLISHER_FALLBACK_PROXY_URL": "http://fallback",
        "PUBLISHER_PROXY": {}, "PREFETCH_NON_RESEARCH": False,
        "PUBLISHER_PAGE_DELAY_MIN": 0, "PUBLISHER_PAGE_DELAY_MAX": 0,
    }.items():
        monkeypatch.setattr(CFG, setting, value)
    phase_c.phase_c_publisher(db, [{"publisher": "aps", "enabled": True}])
    assert launches == [("aps", "camoufox", None)]
    failure = db.record_publisher_page_failure.call_args
    assert failure.kwargs["failure_kind"] == "bot_block"
    assert failure.kwargs["retry_after"] is not None


@pytest.mark.parametrize("ready_at", [0, 4, 12])
def test_article_readiness_polls_after_commit(tmp_path, clock, ready_at):
    """A committed article can become ready before all scripts load."""
    elapsed, sleep = clock
    scraper = publisher.BasePublisherScraper(tmp_path)
    scraper.page = Mock()
    scraper.page.url = "https://example.test/10/test"
    scraper.page.goto.return_value = None
    scraper.page.reload.return_value = None
    scraper.page.wait_for_timeout.side_effect = lambda delay: sleep(delay / 1000)
    scraper.page.content.side_effect = lambda: (
        "<title>Loading article</title>" if elapsed[0] < ready_at else "<title>Article</title>"
    )
    scraper.page.title.side_effect = lambda: "Loading article" if elapsed[0] < ready_at else "Article"
    scraper.parse_page = lambda: (
        Paper() if elapsed[0] < ready_at else Paper(doi="10/test", title="Article", abstract="Ready")
    )
    parsed = access.fetch_article(
        scraper, scraper.page.url, "10/test", 30, 30, need_abstract=True,
    )
    assert parsed.abstract == "Ready"
    assert elapsed[0] == ready_at
    scraper.page.reload.assert_not_called()
    assert scraper.page.goto.call_args.kwargs["wait_until"] == "commit"


@pytest.mark.parametrize("navigated", [False, True])
def test_failed_navigation_does_not_reuse_previous_html(tmp_path, monkeypatch, clock, navigated):
    """A stuck old page is excluded; a new challenge remains available."""
    scraper = publisher.BasePublisherScraper(tmp_path)
    scraper.html = "<title>Previous paper</title> _cf_chl_opt"
    scraper.page = Mock()
    scraper.page.url = "https://example.test/previous"
    scraper.page.is_closed.return_value = False
    scraper.page.content.return_value = "<title>Current challenge</title> _cf_chl_opt"
    scraper.page.wait_for_timeout.side_effect = lambda delay: clock[1](delay / 1000)
    monkeypatch.setattr("sources.publishers.pages.RAW_PAGE_DIR", tmp_path)

    def goto(url, **kwargs):
        if navigated:
            scraper.page.url = "https://example.test/current"
        raise TimeoutError("navigation timeout")

    scraper.page.goto.side_effect = goto
    with pytest.raises(publisher.PageParseError):
        scraper.fetch_page("https://example.test/current")
    assert [call.args[0] for call in scraper.page.goto.call_args_list] == [
        "https://example.test/current", "https://example.test/current",
    ]
    snapshots = list((tmp_path / "error").glob("*.html"))
    if navigated:
        assert "Current challenge" in scraper.html
        assert len(snapshots) == 1
        assert "Current challenge" in snapshots[0].read_text()
    else:
        assert scraper.html == ""
        assert not snapshots


def test_publisher_429_pauses_other_routes_and_runs(tmp_path):
    """A real 429 persists a source-wide hold and unrelated sources can proceed."""
    from db.database import DatabaseClient

    class Response:
        status = 429
        headers = {"retry-after": "90"}

    scraper = publisher.BasePublisherScraper(tmp_path)
    scraper.page = Mock()
    scraper.page.goto.return_value = Response()
    with pytest.raises(publisher.SourceRateLimited) as failure:
        access.fetch_article(scraper, "https://example.test/10/test", "10/test",
                             access.time.monotonic() + 30, 30)
    scraper.page.reload.assert_not_called()
    scraper.page.content.assert_not_called()

    path = tmp_path / "papers.db"
    with DatabaseClient(path) as db:
        db.init_db_papers()
        access.pause_publisher(db, "aps", failure.value.seconds)
    with DatabaseClient(path) as db:
        assert access.publisher_paused(db, "aps")
        assert not access.publisher_paused(db, "optica")
