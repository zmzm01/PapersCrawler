"""CLI checks with isolated recipients, reports and transport."""

from unittest.mock import Mock

import pytest

from extensions.email import delivery, send_report


@pytest.fixture
def report(tmp_path, monkeypatch):
    """Isolate the CLI from operator credentials and reports."""
    monkeypatch.setattr(send_report, "_load_environment", lambda: None)
    monkeypatch.setattr(send_report, "AUTO_REPORT_DIR", tmp_path / "auto")
    monkeypatch.setattr(send_report, "USER_REPORT_DIR", tmp_path / "user")
    monkeypatch.setattr(send_report, "_template_name", lambda: "default")
    monkeypatch.setattr(send_report, "load_email_recipients", lambda: ["default@example.org"])
    monkeypatch.setattr(delivery, "load_email_config", lambda: {"smtp_host": "fake"})
    monkeypatch.setattr(delivery, "EmailSender", Mock())
    path = tmp_path / "user" / "report.md"
    path.parent.mkdir()
    path.write_text("## Paper\n**DOI** 10/test", encoding="utf-8")
    return path


def test_missing_file(report, capsys):
    """A missing explicit attachment must not turn into a no-update message."""
    with pytest.raises(SystemExit) as error:
        send_report.main(["--report", str(report.with_name("missing.md"))])
    assert error.value.code == 2
    assert "Report not found" in capsys.readouterr().err
    delivery.EmailSender.assert_not_called()


def test_explicit_path_and_recipients(report):
    """Explicit recipients override defaults."""
    assert send_report.main([
        "--report", str(report), "--recipients", "one@example.org, two@example.org",
    ]) == 0
    assert delivery.EmailSender.call_args.kwargs["to_addrs"] == [
        "one@example.org", "two@example.org",
    ]
    assert delivery.EmailSender.return_value.send.call_args.kwargs["attachments"] == [str(report)]


def test_filename_and_default_recipients(report):
    """Bare filenames resolve to the user directory when absent from auto."""
    assert send_report.main(["--report", report.name]) == 0
    assert delivery.EmailSender.call_args.kwargs["to_addrs"] == ["default@example.org"]


def test_explicit_empty_recipients(report):
    """Never fall back to the whole recipient list after an empty override."""
    with pytest.raises(SystemExit) as error:
        send_report.main(["--report", report.name, "--recipients", ""])
    assert error.value.code == 2
    delivery.EmailSender.assert_not_called()


@pytest.mark.parametrize("template", ["default", "funny", "detailed"])
def test_dry_run(report, monkeypatch, capsys, template):
    """Render every shipped template without opening a connection."""
    monkeypatch.setattr(delivery, "DATA_DIR", report.parent)
    monkeypatch.setattr(delivery, "ROOT", report.parent)
    original = delivery._render_email_template

    def render(*args, **kwargs):
        body = original(*args, **kwargs)
        assert "<html" in body
        return body

    monkeypatch.setattr(delivery, "_render_email_template", render)
    assert send_report.main(["--report", report.name, "--template", template, "--dry-run"]) == 0
    assert "Dry-run" in capsys.readouterr().out
    assert not (report.parent / "papers.db").exists()
    delivery.EmailSender.assert_not_called()
