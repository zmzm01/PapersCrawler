"""Opt-in Chromium checks against the ASGI app with isolated local data."""

import os
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from starlette.testclient import TestClient

from db.database import FetchStatus
from pipeline.run_history import save_run
from pipeline.runner import PhaseRunResult, PipelineRunResult
from web import runtime, shared
from web.app import app
from web.routes import e2, reports, reviews


def _seed(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(reviews, "DATA_DIR", tmp_path)
    monkeypatch.setattr(e2, "MINERU_OUTPUT_DIR", tmp_path / "pdf")
    monkeypatch.setattr(reports, "DATA_DIR", tmp_path)
    for origin in ("auto", "user"):
        directory = tmp_path / origin
        directory.mkdir()
        monkeypatch.setattr(reports, origin.upper() + "_REPORT_DIR", directory)
        (directory / "report_today.md").write_text(f"# {origin} <b>text</b>", encoding="utf-8")
    with shared.open_database() as database:
        for name in ("review", "first", "second"):
            doi = f"10.1234/{name}"
            database.insert_rss_basicinfo(
                doi, f"Optics {name}", "https://example.org", "Journal", "Lab", "2026-12-21",
                created_date=(date.today() - timedelta(days=int(name == "review"))).strftime("%Y%m%d"),
            )
            database.update_relevance_screen(
                doi, "B", "[]", "medium", "reason", FetchStatus.SUCCESS.value, "2026-12-21",
            )
        database.update_llm_relevance(
            "10.1234/review", "A", "[]", "high", "reason",
            FetchStatus.SUCCESS.value, "2026-12-21", basis="fulltext",
        )
        database.conn.execute(
            """UPDATE papers SET mineru_parse_status='failed', mineru_parse_error='timeout'
               WHERE doi != '10.1234/review'"""
        )
        database.conn.commit()
        finished = datetime.now().astimezone()
        save_run(database.conn, PipelineRunResult(
            "daily", finished - timedelta(seconds=90), finished,
            phase_results=[PhaseRunResult("E2", "success", 90)],
            history_metrics={"cooldown_wait_seconds": 35},
        ))


def _serve(client, route, calls):
    """Route same-origin requests in process and block all external traffic."""
    request = route.request
    url = urlsplit(request.url)
    if url.netloc != "testserver":
        route.abort()
        return
    calls.append(url.path)
    headers = {
        key: value for key, value in request.headers.items()
        if key in {"content-type", "x-confirm-doi", "x-paper-version"}
    }
    response = client.request(
        request.method, request.url, content=request.post_data_buffer,
        headers=headers, follow_redirects=False,
    )
    route.fulfill(
        status=response.status_code, body=response.content,
        headers={key: value for key, value in response.headers.items()
                 if key in {"content-type", "location"}},
    )


def _check_layout(page):
    width = page.evaluate("document.documentElement.scrollWidth")
    assert width <= page.viewport_size["width"], (page.url, width)


def _check_uploads(page, tmp_path):
    page.goto("http://testserver/e2-failures")
    _check_layout(page)
    files = page.locator('input[type="file"]')
    assert files.count() == 2
    complete = b"%PDF-1.7\n" + b"x" * 1048576 + b"\n%%EOF\n"
    for index, content in enumerate((b"%PDF-1.7", complete)):
        files.nth(index).set_input_files({
            "name": f"{index}.pdf", "mimeType": "application/pdf", "buffer": content,
        })
    page.locator("#e2-batch button").click()
    page.get_by_text("已入队 1 篇").wait_for()
    page.locator('.e2-upload [data-feedback="error"]').wait_for()
    assert len(list((tmp_path / "pdf").glob("*/paper.pdf"))) == 1
    files.first.set_input_files({
        "name": "fixed.pdf", "mimeType": "application/pdf", "buffer": complete,
    })
    page.locator("form.e2-upload button:visible").first.click()
    page.get_by_text("fixed.pdf · 已加入队列").wait_for()
    assert [path.read_bytes() for path in (tmp_path / "pdf").glob("*/paper.pdf")] == [
        complete, complete,
    ]
    _check_layout(page)


def test_web_ui(tmp_path, monkeypatch):
    """Exercise desktop and mobile workflows without network or production writes."""
    _seed(tmp_path, monkeypatch)
    calls = []
    errors = []
    with sync_playwright() as runner, TestClient(app) as client:
        browser = runner.chromium.launch(executable_path=os.getenv("WEBUI_CHROMIUM") or None)
        page = browser.new_page(viewport={"width": 1280, "height": 900}, service_workers="block")
        page.set_default_timeout(5000)
        page.route("**/*", lambda route: _serve(client, route, calls))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto("http://testserver/dashboard")
        assert page.locator("#phase-charts .chart-row").count() == 7
        assert page.locator("#phase-charts .chart-counts span.c-pending").count() == 8
        page.locator("#weekly-chart .chart-row").last.wait_for()
        widths = page.locator("#weekly-chart .chart-bar").evaluate_all(
            "bars => bars.map(bar => bar.style.width)"
        )
        assert widths == ["50%", "100%"]
        page.locator("#run-history-results summary").click()
        history = page.locator("#run-history-results").inner_text()
        assert "处理 55.0 秒" in history and "冷却等待 35.0 秒" in history
        assert "/pipeline/status" not in calls
        page.evaluate("Promise.all([refreshDashboard(), refreshDashboard()])")
        assert calls.count("/pipeline/status") == 1
        warning = page.locator("#runtime-warning")
        assert warning.is_hidden()
        with monkeypatch.context() as changes:
            changes.setattr(runtime, "_STARTUP_SOURCE", "old")
            page.evaluate("refreshDashboard()")
            assert warning.is_visible() and "重启" in warning.inner_text()
        page.evaluate("refreshDashboard()")
        assert warning.is_hidden()
        page.set_viewport_size({"width": 360, "height": 800})
        _check_layout(page)
        page.locator("#nav-toggle").click()
        page.locator('.sidebar-nav a[href="/papers"]').click()
        page.wait_for_url("**/papers")
        page.fill('input[name="search"]', "Optics review")
        page.press('input[name="search"]', "Enter")
        page.wait_for_url("**/*search=Optics*")
        assert page.locator(".papers-table tbody tr").count() == 1
        _check_layout(page)
        page.goto("http://testserver/relevance-review")
        _check_layout(page)
        page.locator(".review-row").first.press("Enter")
        page.wait_for_url("**/relevance-review/10.1234/review*")
        _check_layout(page)
        page.locator('input[value="A"]').check()
        page.keyboard.press("Control+s")
        page.locator('#review-save-status[data-feedback="ok"]').wait_for()
        page.keyboard.press("Control+Enter")
        page.wait_for_url("**/relevance-review?*")
        with shared.open_database() as database:
            assert database.conn.execute("SELECT COUNT(*) FROM relevance_reviews").fetchone()[0] == 1
        _check_uploads(page, tmp_path)
        with shared.open_database() as database:
            doi = "10.1103/test"
            database.insert_rss_basicinfo(
                doi, "Publication check", "https://doi.org/" + doi, "Journal", "aps", "2026",
            )
            database.defer_accepted(doi)
            database.conn.execute("UPDATE papers SET accepted_until=0 WHERE doi=?", (doi,))
            database.release_accepted()
        page.goto("http://testserver/phase-c?publisher=aps&state=recheck")
        _check_layout(page)
        page.locator('[data-action="edit"]').click()
        page.fill(".pc-editor textarea", "Only an abstract")
        page.locator('[data-action="save"]').click()
        page.get_by_text("摘要已保存。", exact=False).wait_for()
        page.fill('.pc-editor input[type="url"]', "https://journals.aps.org/prl/pdf/" + doi)
        page.locator('[data-action="save"]').click()
        page.locator(".pc-message a").click()
        page.get_by_text("没有符合条件的待处理论文。").wait_for()
        page.goto("http://testserver/report?source=user&show=report_today.md")
        assert page.locator("#report-content pre").inner_text() == "# user <b>text</b>"
        assert page.locator("#report-download-link").get_attribute("href").endswith("?source=user")
        _check_layout(page)
        assert not errors
        browser.close()
