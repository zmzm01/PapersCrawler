"""Offline tests for long-lived, invocation-scoped pipeline summaries."""

import asyncio
import json
from datetime import datetime

from httpx import ASGITransport, AsyncClient

from db.database import DatabaseClient
from pipeline import runner
from pipeline.run_history import RunHistoryCapture, list_runs, save_run
from web import app as web_app


def _insert(database, doi):
    database.insert_rss_basicinfo(doi, "Title", "https://example.test/" + doi,
                                 "Journal", "aps", "2026-11-29")


def test_history_is_connection_local_and_idempotent(tmp_path, monkeypatch):
    """Interleaved writes and successful fallback do not inflate failures."""
    path = tmp_path / "papers.db"
    with DatabaseClient(path) as first, DatabaseClient(path) as second:
        first.init_db_papers()
        first_capture = RunHistoryCapture(first.conn)
        second_capture = RunHistoryCapture(second.conn)
        first_capture.phase = second_capture.phase = "A-RSS"
        _insert(first, "10/test/first")
        _insert(second, "10/test/second")
        _insert(second, "10/test/first")
        first_capture.phase = "E"
        first.update_relevance_screen_error(
            "10/test/first", "timeout with private text", "failed", "now",
        )
        first.update_relevance_screen("10/test/first", "A", "[]", "high", "",
                                      "success", "now")
        second_capture.phase = "E"
        second.update_relevance_screen_error(
            "10/test/second", "timeout with private text", "failed", "now",
        )
        first_capture.phase = "C"
        for outcome in ("failed", "success"):
            first.record_browser_backend_event(
                "C", "aps", "10/test/first", "page_fetch", "camoufox", outcome,
                proxy_route="direct" if outcome == "failed" else "fallback",
                duration_ms=40,
            )
        first_metrics, _ = first_capture.collect()
        second_metrics, _ = second_capture.collect()
        assert first_metrics["discovery"] == second_metrics["discovery"] == {
            "A-RSS": 1, "A-CR": 0,
        }
        assert first_metrics["categories"]["E"]["A"] == 1
        assert first_metrics["failure_counts"]["E"] == 0
        assert second_metrics["failure_kinds"]["E"] == {"timeout": 1}
        assert len(first_metrics["browser"]) == 2
        assert not second_metrics["browser"]
        instant = datetime(2026, 11, 29, 18)
        result = runner.PipelineRunResult(
            "daily", instant, instant, history_metrics=first_metrics,
        )
        save_run(first.conn, result)
        save_run(first.conn, result)
        second_result = runner.PipelineRunResult(
            "custom", instant, instant, history_metrics=second_metrics,
        )
        save_run(second.conn, second_result)

    rotated_log = tmp_path / "PaperCrawler-2026-11-29.log"
    rotated_log.write_text("Short-lived diagnostics")
    rotated_log.unlink()
    page = list_runs(path, start="2026-11-29", end="2026-11-29", limit=1)
    assert page["has_more"]
    assert len(list_runs(path, mode="daily")["runs"]) == 1
    assert "private text" not in json.dumps(list_runs(path))
    monkeypatch.setattr(web_app, "DB_PATH", path)
    async def check_endpoint():
        async with AsyncClient(transport=ASGITransport(app=web_app.app),
                               base_url="http://testserver") as client:
            result = await client.get("/pipeline/run-history?mode=daily")
            assert result.json() == list_runs(path, mode="daily")
            dashboard = await client.get("/dashboard")
            assert dashboard.status_code == 200
            assert "run-history.js" in dashboard.text
            assert (await client.get("/pipeline/run-history?start=invalid")).status_code == 422

    asyncio.run(check_endpoint())


def test_runner_records_partial_run(tmp_path, monkeypatch):
    """The normal runner stores per-phase results even after a phase error."""
    path = tmp_path / "papers.db"
    monkeypatch.setattr(runner, "DB_PATH", path)
    for directory in ("REPORT_DIR", "AUTO_REPORT_DIR", "USER_REPORT_DIR"):
        monkeypatch.setattr(runner, directory, tmp_path)
    monkeypatch.setattr(runner, "load_publishers", lambda: [])
    monkeypatch.setattr(runner, "load_keywords", lambda: {})
    monkeypatch.setattr(runner, "phase_a_rss", lambda database, *_: _insert(database, "10/test"))
    monkeypatch.setattr(runner.CFG, "SKIP_PHASE_A_RSS", False)
    monkeypatch.setattr(runner.CFG, "SKIP_PHASE_E", False)

    def fail(_database):
        raise RuntimeError("payload that must stay out of history")

    monkeypatch.setattr(runner, "phase_e_llm_relevance", fail)
    result = runner.run_phases(["A-RSS", "E"])
    assert result.status == "partial"
    record = list_runs(path)["runs"][0]
    assert record["run_id"] == result.run_id
    assert record["phases"][1]["failure_kind"] == "RuntimeError"
    assert record["metrics"]["discovery"]["A-RSS"] == 1
    assert "payload" not in json.dumps(record)
