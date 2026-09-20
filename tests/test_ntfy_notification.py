"""Offline tests for the single ntfy Markdown run summary."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from db.database import DatabaseClient, FetchStatus
from pipeline.runner import PipelineRunResult, PhaseRunResult
from processors.ntfy_notifier import (
    NtfyNotifier,
    format_pipeline_summary,
    truncate_utf8,
)


def _result():
    """Build a representative result without running external services."""
    now = datetime(2026, 8, 18, 2, 18)
    return PipelineRunResult(
        mode="daily",
        started_at=now - timedelta(minutes=18),
        finished_at=now,
        phase_results=[
            PhaseRunResult("E", "success", 4.2),
            PhaseRunResult("E3", "failed", 8.1, "LLM token sk-secret leaked"),
            PhaseRunResult("F", "success", 2.0),
        ],
        metrics={
            "relevance_screen": {
                "status_counts": {"success": 12, "failed": 1, "skipped": 0, "pending": 2},
                "category_counts": {"A": 3, "B": 4, "C": 2, "D": 3},
            },
            "final_relevance": {
                "status_counts": {"success": 6, "failed": 1, "skipped": 0, "pending": 1},
                "category_counts": {"A": 2, "B": 2, "C": 1, "D": 1},
            },
            "summary": {
                "status_counts": {"success": 4, "failed": 1, "skipped": 1, "pending": 0},
                "category_counts": {"A": 0, "B": 0, "C": 0, "D": 0},
            },
            "error_samples": [
                {
                    "stage": "E3", "doi": "10.1234/e3",
                    "message": "Authorization: Bearer sk-secret",
                },
                {
                    "stage": "C", "doi": "10.1234/c",
                    "message": "GET https://private.example/a failed",
                },
            ],
            "mineru_download_failures": [],
        },
        errors=[],
    )


def test_ntfy_sends_one_markdown_request_without_public_link():
    """The request uses Markdown/Bearer headers and no click/dashboard link."""
    response = MagicMock()
    notifier = NtfyNotifier(
        enabled=True,
        base_url="https://ntfy.internal",
        topic="private_topic",
        token="tk_real_secret",
    )
    with patch("processors.ntfy_notifier.requests.post", return_value=response) as post:
        assert notifier.send("## summary") is True

    post.assert_called_once()
    url, kwargs = post.call_args.args[0], post.call_args.kwargs
    assert url == "https://ntfy.internal/private_topic"
    assert kwargs["headers"]["Authorization"] == "Bearer tk_real_secret"
    assert kwargs["headers"]["Markdown"] == "yes"
    assert kwargs["headers"]["Content-Type"].startswith("text/markdown")
    assert "Click" not in kwargs["headers"]
    assert b"## summary" == kwargs["data"]


def test_ntfy_failure_is_contained():
    """A request failure returns False and does not raise to the pipeline."""
    notifier = NtfyNotifier(enabled=True, base_url="https://ntfy.internal", topic="t")
    with patch(
        "processors.ntfy_notifier.requests.post",
        side_effect=__import__("requests").RequestException("offline"),
    ):
        assert notifier.send("summary") is False


def test_summary_is_compact_fenced_and_redacted():
    """Summary is compact, fenced, and redacted before publication."""
    message = format_pipeline_summary(_result(), token="sk-secret")
    assert "partial" in message
    assert "1080.0s" in message
    assert message.startswith("⚠️ **运行状态**：`partial`\n")
    assert "# " not in message
    assert "## " not in message
    assert "### " not in message
    assert "⚠️ **运行状态**：`partial`" in message
    assert "**阶段执行**" in message
    assert "✅ **E** · `success` · `4.2s`" in message
    assert "❌ **E3** · `failed` · `8.1s`" in message
    assert "**相关性判断**" in message
    assert "`E` 标题与摘要初筛" in message
    assert "`E3` 正文终审" in message
    assert "`F` 结构化总结" in message
    assert "❌ **E3 阶段异常**" in message
    assert "- C 示例" in message
    assert "```\nLLM token [redacted] leaked\n```" in message
    assert "10.1234/c: GET [URL] failed" in message
    assert "> **示例**" not in message
    assert "[redacted]" in message
    assert "sk-secret" not in message
    assert "private.example" not in message
    assert "[URL]" in message
    assert "| 阶段 | 结果 | 耗时 |" not in message
    assert len(message.encode("utf-8")) <= 3500
    assert len(truncate_utf8("论文" * 3000).encode("utf-8")) <= 3500


def test_summary_reports_warning_type_and_failure_streak(tmp_path):
    """Warnings are classified and same-DOI MinerU failures are flagged."""
    for log_date in ("2026-08-16", "2026-08-17", "2026-08-18"):
        path = tmp_path / f"PaperCrawler-{log_date}.log"
        path.write_text(
            f"{log_date} 02:10:00 [WARNING] pipeline.phase_c: "
            "Publisher request failed after retry\n"
            f"{log_date} 02:11:00 [WARNING] processors.prompt_explainer: "
            "scope definition is empty\n",
            encoding="utf-8",
        )

    result = _result()
    result.metrics["mineru_download_failures"] = [
        {"doi": "10.1234/mineru", "local_date": log_date, "error": "download failed"}
        for log_date in ("2026-08-16", "2026-08-17", "2026-08-18")
    ] + [
        {"doi": "10.1234/other", "local_date": log_date, "error": "download failed"}
        for log_date in ("2026-08-17", "2026-08-18")
    ]
    message = format_pipeline_summary(result, log_dir=tmp_path)

    assert "**运行期诊断日志（非失败项数）**" in message
    assert "❌ **C 抓取相关日志** · `1` 条" in message
    assert "⚠️ **F 其他提示** · `1` 条" in message
    assert "**连续失败提醒**" in message
    assert "```\nPublisher request failed after retry\n```" in message
    assert "```\nscope definition is empty\n```" in message
    assert "**E2 MinerU/PDF** · `10.1234/mineru` · 连续 **3 天** · **需人工干预**" in message
    assert "**E2 MinerU/PDF** · `10.1234/other` · 连续 **2 天** · **请关注**" in message


def test_summary_classifies_phase_e_and_reads_cross_midnight_logs(tmp_path):
    """Phase E and next-day warnings remain visible in the final summary."""
    (tmp_path / "PaperCrawler-2026-08-17.log").write_text(
        "2026-08-17 23:59:59 [WARNING] pipeline.phase_e: LLM request failed\n",
        encoding="utf-8",
    )
    (tmp_path / "PaperCrawler-2026-08-18.log").write_text(
        "2026-08-18 00:00:01 [WARNING] pipeline.phase_f: LLM request failed\n",
        encoding="utf-8",
    )
    result = PipelineRunResult(
        mode="daily",
        started_at=datetime(2026, 8, 17, 23, 59, 58),
        finished_at=datetime(2026, 8, 18, 0, 0, 2),
        metrics={"mineru_download_failures": []},
    )

    message = format_pipeline_summary(result, log_dir=tmp_path)

    assert "❌ **E LLM相关日志** · `1` 条" in message
    assert "❌ **F LLM相关日志** · `1` 条" in message


def test_summary_starts_with_success_icon_without_body_title():
    """A successful summary starts with an icon and has no duplicate title."""
    started_at = datetime(2026, 8, 18, 2, 0)
    result = PipelineRunResult(
        mode="weekly",
        started_at=started_at,
        finished_at=started_at + timedelta(seconds=1),
    )

    message = format_pipeline_summary(result)

    assert message.startswith("✅ **运行状态**：`success`\n")
    assert "# " not in message
    assert "`weekly`" in message
    assert "⚠️ 本次运行没有记录到 WARNING 或 ERROR。" not in message
    assert "✅ 本次运行没有记录到 WARNING 或 ERROR。" in message


def test_metrics_are_limited_to_current_run(tmp_path):
    """E/E3/F counters exclude older database history."""
    db = DatabaseClient(tmp_path / "metrics.db")
    db.init_db_papers()
    db.insert_rss_basicinfo("10.0000/new", "New", "http://new", "J", "pub", "2026")
    db.insert_rss_basicinfo("10.0000/old", "Old", "http://old", "J", "pub", "2026")
    db.update_relevance_screen(
        "10.0000/new", "A", "[]", "high", "ok", FetchStatus.SUCCESS.value,
        "2026-08-18 02:01:00",
    )
    db.update_llm_relevance(
        "10.0000/new", "B", "[]", "high", "ok", FetchStatus.SUCCESS.value,
        "2026-08-18 02:02:00", basis="fulltext",
    )
    db.update_llm_summary(
        "10.0000/new", "{}", FetchStatus.SUCCESS.value,
        "2026-08-18 02:03:00",
    )
    db.update_relevance_screen(
        "10.0000/old", "D", "[]", "low", "old", FetchStatus.SUCCESS.value,
        "2026-08-17 23:59:00",
    )

    metrics = db.get_run_metrics("2026-08-18 02:00:00")
    assert metrics["relevance_screen"]["category_counts"] == {"A": 1, "B": 0, "C": 0, "D": 0}
    assert metrics["final_relevance"]["category_counts"] == {"A": 0, "B": 1, "C": 0, "D": 0}
    assert metrics["summary"]["status_counts"]["success"] == 1
    db.close()


def test_metrics_count_failures_not_skip_reasons_or_sample_limit(tmp_path):
    """Expected skips and stale messages do not make a run partial."""
    with DatabaseClient(tmp_path / "metrics-status.db") as db:
        db.init_db_papers()
        timestamp = "2026-09-19 12:00:00"
        for index in range(25):
            doi = f"10/test-{index}"
            db.insert_rss_basicinfo(doi, "Title", "http://page", "J", "aps", "2026")
            db.update_mineru_error(doi, "download failed", "failed", timestamp)
        for status in ("skipped", "success", "pending"):
            doi = f"10/{status}"
            db.insert_rss_basicinfo(doi, "Title", "http://page", "J", "aps", "2026")
            db.update_mineru_error(doi, "not_yet_published or stale reason", status, timestamp)
        db.update_openalex_status("10/success", "failed", "service offline", timestamp)
        metrics = db.get_run_metrics("2026-09-19 11:00:00")
        assert metrics["failure_counts"]["E2"] == 25
        assert metrics["failure_counts"]["B"] == 1
        assert len([item for item in metrics["error_samples"] if item["stage"] == "E2"]) == 20
        assert not any("stale reason" in item["message"] for item in metrics["error_samples"])


def test_failure_counts_are_not_added_to_samples_or_retry_logs(tmp_path):
    """Full database counts remain independent of sampled and repeated logs."""
    result = _result()
    result.metrics["failure_counts"] = {"C": 25, "E2": 0}
    (tmp_path / "PaperCrawler-2026-08-18.log").write_text(
        "2026-08-18 02:10:00 [WARNING] pipeline.phase_c: retry failed\n" * 5,
        encoding="utf-8",
    )
    message = format_pipeline_summary(result, log_dir=tmp_path)
    assert "❌ **C** · `25` 项" in message
    assert "**C 抓取相关日志** · `5` 条" in message
    assert "完整失败计数不可用" not in message
    assert "`26` 项" not in message


def test_log_window_includes_start_second_and_rotated_files(tmp_path):
    """Second-resolution logs at run start survive microsecond timestamps."""
    result = _result()
    result.started_at = result.started_at.replace(microsecond=500000)
    (tmp_path / "PaperCrawler-2026-08-18.log.1").write_text(
        "2026-08-18 02:00:00 [WARNING] pipeline.phase_e: request failed\n"
        "2026-08-18 01:59:59 [WARNING] pipeline.phase_e: old failure\n",
        encoding="utf-8",
    )
    message = format_pipeline_summary(result, log_dir=tmp_path)
    assert "**E LLM相关日志** · `1` 条" in message
    assert "old failure" not in message
