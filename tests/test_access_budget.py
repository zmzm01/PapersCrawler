"""Offline checks for shared publisher navigation and prewarm budgets."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from common import Paper
from config import CFG
import pipeline.phase_c as phase_c
import sources.publisher as publisher


@pytest.fixture
def clock(monkeypatch):
    """Provide a deterministic monotonic clock without real waiting."""
    elapsed = [0.0]

    def sleep(seconds):
        elapsed[0] += seconds

    fake = SimpleNamespace(monotonic=lambda: elapsed[0], sleep=sleep)
    monkeypatch.setattr(publisher, "time", fake)
    monkeypatch.setattr(phase_c, "time", fake)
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


def test_phase_c_stops_fallback_after_budget_and_keeps_cooldown(monkeypatch, clock, caplog):
    """Budget exhaustion stops backend retries and retains bot cooldown."""
    elapsed, sleep = clock
    scraper = Mock()
    scraper.browser_backend = "camoufox"
    scraper.is_fallback_backend = False
    scraper.html = "<title>Just a moment...</title> cf-ray"
    scraper.parse_page.return_value = Paper()
    scraper.fetch_page.side_effect = lambda *_args, **_kwargs: sleep(10)
    factory = Mock(return_value=scraper)
    db = Mock()
    db.get_papers_by_status.return_value = []
    db.get_pending_publisher_papers.return_value = [{
        "doi": "10/test", "page_url": "https://example.test",
        "title": "research", "publisher": "fake",
    }]
    db.record_publisher_page_failure.return_value = 1
    monkeypatch.setattr(phase_c, "create_scraper", factory)
    monkeypatch.setattr(phase_c, "SCRAPER_MAP", {"fake": (None, None, None)})
    monkeypatch.setattr(CFG, "SKIP_PHASE_C", False)
    monkeypatch.setattr(CFG, "MAX_PAPERS_PER_PHASE", 0)
    monkeypatch.setattr(CFG, "PREFETCH_NON_RESEARCH", False)
    monkeypatch.setattr(CFG, "POSTFETCH_NON_RESEARCH", False)
    monkeypatch.setattr(CFG, "PUBLISHER_PAPER_BUDGET_SECONDS", 10)
    monkeypatch.setattr(CFG, "BROWSER_FALLBACK_ON_TASK_FAILURE", True)
    monkeypatch.setattr(CFG, "BROWSER_FALLBACK_BACKEND", "cloakbrowser")
    monkeypatch.setattr(CFG, "PUBLISHER_FALLBACK_PROXY_URL", "http://fallback")
    monkeypatch.setattr(CFG, "PUBLISHER_MAX_CONSECUTIVE_FAILURES", 1)
    phase_c.phase_c_publisher(db, [{"publisher": "fake", "enabled": True}])
    factory.assert_called_once()
    scraper.fetch_page.assert_called_once()
    failure = db.record_publisher_page_failure.call_args
    assert failure.kwargs["failure_kind"] == "bot_block"
    assert failure.kwargs["retry_after"] is not None
    assert "page access (per-paper) timed out (time limit: 10 s)" in failure.args[1]
    assert "for this run after 1 consecutive article page failures" in caplog.text


@pytest.mark.parametrize("fallback_kind", ["proxy", "backend", "none"])
def test_phase_c_skips_unaffordable_cooldown(monkeypatch, clock, fallback_kind):
    """Two slow attempts must leave the remaining budget for recovery."""
    elapsed, sleep = clock
    primary = Mock(browser_backend="camoufox", is_fallback_backend=False)
    primary.html = ""
    primary.parse_page.return_value = Paper(title="ok", abstract="abstract")
    fallback = Mock(browser_backend="cloakbrowser", is_fallback_backend=False)
    fallback.html = ""
    fallback.parse_page.return_value = Paper(title="recovered", abstract="abstract")
    attempts = []

    def fetch(url, **kwargs):
        attempts.append(url)
        if url.endswith("second"):
            sleep(63)
            raise publisher.PageParseError("navigation timeout")

    primary.fetch_page.side_effect = fetch
    fallback.fetch_page.side_effect = lambda *args, **kwargs: sleep(10)
    factory = Mock(side_effect=[primary, fallback, primary])
    db = Mock()
    db.get_papers_by_status.return_value = []
    db.get_pending_publisher_papers.return_value = [
        {"doi": f"10/{name}", "page_url": f"https://example.test/{name}",
         "title": "research", "publisher": "fake"}
        for name in ("first", "second")
    ]
    monkeypatch.setattr(phase_c, "create_scraper", factory)
    monkeypatch.setattr(phase_c, "SCRAPER_MAP", {"fake": (None, None, None)})
    for setting, value in {
        "SKIP_PHASE_C": False, "MAX_PAPERS_PER_PHASE": 0,
        "PREFETCH_NON_RESEARCH": False, "POSTFETCH_NON_RESEARCH": False,
        "PUBLISHER_PAPER_BUDGET_SECONDS": 180,
        "PUBLISHER_PREWARM_BUDGET_SECONDS": 30,
        "BROWSER_FALLBACK_ON_TASK_FAILURE": fallback_kind == "backend",
        "BROWSER_FALLBACK_BACKEND": "cloakbrowser",
        "PUBLISHER_FALLBACK_PROXY_URL": "http://fallback" if fallback_kind == "proxy" else "",
        "PUBLISHER_PAGE_DELAY_MIN": 0, "PUBLISHER_PAGE_DELAY_MAX": 0,
        "PUBLISHER_MAX_CONSECUTIVE_FAILURES": 3,
    }.items():
        monkeypatch.setattr(CFG, setting, value)
    monkeypatch.setattr(phase_c.random, "uniform", lambda low, high: low)
    phase_c.phase_c_publisher(db, [{"publisher": "fake", "enabled": True}])
    assert len(attempts) == 3  # first paper + two actual second-paper attempts
    if fallback_kind == "none":
        factory.assert_called_once()
        assert "navigation timeout" in str(db.record_publisher_page_failure.call_args)
    else:
        fallback.fetch_page.assert_called_once()
        fallback.prewarm.assert_not_called()
        assert db.update_publisher_page.call_count == 2
        db.record_publisher_page_failure.assert_not_called()
    assert elapsed[0] < 180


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
    monkeypatch.setattr(publisher, "RAW_PAGE_DIR", tmp_path)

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
