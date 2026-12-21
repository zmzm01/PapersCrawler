"""
Tests for tools/run_pipeline.py and tools/send_report.py.

覆盖:
  - run_pipeline --dry-run --all 不实际调用 run_pipeline
  - run_pipeline --phases A,B 解析为 ['A', 'B']
  - run_pipeline --phases "" 处理为无阶段
  - run_pipeline --daily 调用 run_daily
  - send_report --report missing.md 退出码 2 且日志含 "not found"
  - send_report 调用 phase_h_email 并传递正确的 to_addrs 和 report_path

测试策略:
  - 使用 subprocess 验证退出码和输出
  - 使用 unittest.mock.patch 验证函数调用
"""

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import call, patch

import pytest

# 项目根目录
ROOT = Path(__file__).resolve().parent.parent
# 确保 tools/ 可导入（namespace package）
sys.path.insert(0, str(ROOT))


# ===================================================================
# Helpers
# ===================================================================

def _run_cli(script: str, args: list[str]) -> subprocess.CompletedProcess:
    """通过 subprocess 运行 CLI 脚本并返回结果。

    Parameters
    ----------
    script : str
        脚本路径（相对项目根目录）。
    args : list of str
        命令行参数。

    Returns
    -------
    subprocess.CompletedProcess
    """
    env = {**os.environ, "LOG_LEVEL": "DEBUG"}
    # 确保子进程能找到 src/ 下的模块
    if "PYTHONPATH" in env:
        env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{env['PYTHONPATH']}"
    else:
        env["PYTHONPATH"] = str(ROOT / "src")

    return subprocess.run(
        [sys.executable, str(ROOT / script)] + args,
        capture_output=True, text=True,
        cwd=str(ROOT),
        env=env,
        timeout=30,
    )


@pytest.fixture
def isolated_report(tmp_path, monkeypatch):
    """Keep the report CLI and its database migrations inside a temporary directory."""
    import config
    from tools import send_report

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "papers.db")
    monkeypatch.setattr(send_report, "AUTO_REPORT_DIR", tmp_path / "auto")
    monkeypatch.setattr(send_report, "USER_REPORT_DIR", tmp_path / "user")
    send_report.AUTO_REPORT_DIR.mkdir()
    report = send_report.AUTO_REPORT_DIR / "report_test.md"
    report.write_text("# Test Report", encoding="utf-8")
    return report


# ===================================================================
# run_pipeline 测试
# ===================================================================

def test_run_pipeline_dry_run_all_prints_plan():
    """--dry-run --all 应打印执行计划而不实际调用 run_pipeline."""
    result = _run_cli("tools/run_pipeline.py", ["--all", "--dry-run"])
    assert result.returncode == 0
    # logging 输出到 stderr
    assert "Would run phases" in result.stderr
    assert "Dry-run mode" in result.stderr


def test_run_pipeline_phases_A_B_parsing():
    """--phases A,B 应解析为 ['A', 'B'] 并传递给 run_phases."""
    with patch("tools.run_pipeline.run_phases") as mock_run_phases:
        with patch("tools.run_pipeline._run_auto_reset"):
            # 需要重新导入，因为模块级代码在首次 import 时执行
            # 但 unittest.mock.patch 在 import 后修改引用，所以先 import
            import tools.run_pipeline  # noqa: F811
            # 清除模块级缓存以重新加载？不需要，patch 会替换引用
            tools.run_pipeline.main(["--phases", "A,B", "--no-reset-publisher", "--no-reset-mineru"])
            mock_run_phases.assert_called_once_with(phase_list=["A", "B"], force=False)


def test_run_pipeline_phases_empty_logs_warning():
    """--phases '' 应打印警告并安全返回."""
    result = _run_cli("tools/run_pipeline.py", ["--phases", ""])
    assert result.returncode == 0
    # 应包含空列表提示（logging 输出到 stderr）
    assert "空列表" in result.stderr


def test_run_pipeline_daily_calls_run_daily():
    """--daily 应调用 run_daily."""
    with patch("tools.run_pipeline.run_daily") as mock_run_daily:
        with patch("tools.run_pipeline._run_auto_reset"):
            import tools.run_pipeline
            tools.run_pipeline.main(["--daily", "--no-reset-publisher", "--no-reset-mineru"])
            mock_run_daily.assert_called_once()


def test_run_pipeline_dry_run_all_does_not_call_run_pipeline():
    """--dry-run --all 不应调用 run_pipeline 或 run_phases."""
    with patch("tools.run_pipeline.run_pipeline") as mock_run_pipeline:
        with patch("tools.run_pipeline.run_phases") as mock_run_phases:
            import tools.run_pipeline
            tools.run_pipeline.main(["--all", "--dry-run"])
            mock_run_pipeline.assert_not_called()
            mock_run_phases.assert_not_called()


def test_run_pipeline_dry_run_does_not_send_ntfy():
    """Dry-run must not publish a final ntfy notification."""
    with patch("tools.run_pipeline._send_final_notification") as mock_notify:
        import tools.run_pipeline
        tools.run_pipeline.main(["--daily", "--dry-run"])
        mock_notify.assert_not_called()


def test_run_pipeline_returns_nonzero_for_failed_result():
    """A failed PipelineRunResult must become a failing CLI exit code."""
    from pipeline.runner import PhaseRunResult, PipelineRunResult

    failed_result = PipelineRunResult(
        mode="custom",
        started_at=datetime.now(),
        finished_at=datetime.now(),
        phase_results=[PhaseRunResult("E", "failed", 0.1, "LLM unavailable")],
        errors=["Phase E: LLM unavailable"],
    )
    with patch("tools.run_pipeline._run_auto_reset"):
        with patch("tools.run_pipeline._send_final_notification"):
            with patch("tools.run_pipeline.run_phases", return_value=failed_result):
                import tools.run_pipeline
                exit_code = tools.run_pipeline.main([
                    "--phases", "E", "--no-reset-publisher",
                    "--no-reset-mineru",
                ])

    assert exit_code == 1


def test_run_pipeline_reset_relevance_flagged_off():
    """--no-reset-relevance 应使 _run_auto_reset 收到 reset_relevance=False."""
    with patch("tools.run_pipeline.run_phases") as mock_run_phases:
        with patch("tools.run_pipeline._run_auto_reset") as mock_auto_reset:
            import tools.run_pipeline
            tools.run_pipeline.main(["--phases", "A", "--no-reset-relevance"])
            mock_auto_reset.assert_called_once_with(
                True, True, False, dry_run=False,
                force_publisher_retry=False, daily=False,
            )
            mock_run_phases.assert_called_once_with(phase_list=["A"], force=False)


def test_run_pipeline_reset_relevance_enabled_flag():
    """默认（未指定 --no-reset-relevance）时 _run_auto_reset 收到 reset_relevance=True."""
    with patch("tools.run_pipeline.run_phases") as mock_run_phases:
        with patch("tools.run_pipeline._run_auto_reset") as mock_auto_reset:
            import tools.run_pipeline
            tools.run_pipeline.main(["--phases", "A"])
            mock_auto_reset.assert_called_once_with(
                True, True, True, dry_run=False,
                force_publisher_retry=False, daily=False,
            )
            mock_run_phases.assert_called_once_with(phase_list=["A"], force=False)


def test_auto_reset_retries_screen_and_final_relevance_failures():
    """The daily retry must cover both Phase E and Phase E3 failures."""
    import tools.run_pipeline

    with patch("tools.run_pipeline.DatabaseClient") as client_class:
        client = client_class.return_value
        client.batch_reset_status.return_value = 1
        tools.run_pipeline._run_auto_reset(
            False, False, True, dry_run=False,
        )

    assert client.batch_reset_status.call_args_list == [
        call(
            [("relevance_screen_status", "pending"),
             ("relevance_screen_error", None)],
            "relevance_screen_status = 'failed'",
        ),
        call(
            [("llm_relevance_status", "pending"),
             ("llm_relevance_error", None)],
            "llm_relevance_status = 'failed'",
        ),
    ]


def test_auto_reset_uses_bot_aware_publisher_reset():
    """Publisher reset delegates cooldown/quarantine filtering to the DB."""
    import tools.run_pipeline

    with patch("tools.run_pipeline.DatabaseClient") as client_class:
        client = client_class.return_value
        client.reset_retryable_publisher_pages.return_value = 2
        tools.run_pipeline._run_auto_reset(
            True, False, False, dry_run=False,
        )

    client.reset_retryable_publisher_pages.assert_called_once_with(
        tools.run_pipeline.CFG.PUBLISHER_BOT_MAX_RETRIES,
        force_bot_blocks=False,
    )


# ===================================================================
# send_report 测试
# ===================================================================

def test_send_report_missing_file_exit_code_2():
    """不存在的报告文件应导致退出码 2 且日志含 'not found'."""
    result = _run_cli(
        "tools/send_report.py",
        ["--report", "nonexistent_report_xyz.md"],
    )
    assert result.returncode == 2
    combined = (result.stdout + result.stderr).lower()
    assert "not found" in combined


def test_send_report_calls_phase_h_email_with_correct_args(isolated_report):
    """The CLI passes the report and explicitly selected recipients to Phase H."""
    from tools import send_report

    with patch.object(send_report, "phase_h_email") as mock_email:
        send_report.main([
            "--report", isolated_report.name,
            "--recipients", "a@x.com,b@y.com",
            "--log-level", "DEBUG",
        ])

    mock_email.assert_called_once()
    assert mock_email.call_args.kwargs["report_path"] == isolated_report
    assert mock_email.call_args.kwargs["to_addrs"] == ["a@x.com", "b@y.com"]


def test_send_report_default_recipients_fallback(isolated_report):
    """Only use configured recipients when the CLI omits the recipient list."""
    from tools import send_report

    recipients = ["default@x.com"]
    with (
        patch.object(send_report, "phase_h_email") as mock_email,
        patch.object(send_report, "load_email_recipients", return_value=recipients) as mock_load,
    ):
        send_report.main(["--report", isolated_report.name, "--log-level", "DEBUG"])

    mock_email.assert_called_once()
    mock_load.assert_called_once()
    assert mock_email.call_args.kwargs["to_addrs"] == recipients
