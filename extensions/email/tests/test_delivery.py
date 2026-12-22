"""Offline template and delivery tests."""

import pytest

from extensions.email import delivery


def test_template_fallback(monkeypatch, tmp_path):
    """Handle missing or incomplete templates."""
    template_dir = tmp_path / "email"
    template_dir.mkdir()
    monkeypatch.setattr(delivery, "EMAIL_TEMPLATE_DIR", template_dir)
    assert (
        delivery._render_email_template("missing", report_title="fallback") == "fallback"
    )
    (template_dir / "bad.html").write_text("{missing}", encoding="utf-8")
    assert delivery._render_email_template("bad", report_title="fallback") == "fallback"
    (template_dir / "ok.html").write_text("Hello {name}", encoding="utf-8")
    assert delivery._render_email_template("ok", name="world") == "Hello world"


def test_delivery_sends_report_and_no_update(monkeypatch, tmp_path):
    """Delivery renders metadata and covers both message variants."""
    sent = []

    class FakeSender:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def send(self, *args, **kwargs):
            sent.append((args, kwargs))

    def stats():
        return {
            "aps": {"failed": 3, "success": 1},
            "disabled": {"failed": 0, "success": 2},
        }

    monkeypatch.setattr(delivery, "_publisher_stats", stats)
    monkeypatch.setattr(delivery, "_read_yaml", lambda path: {})
    config = {
        "username": "user@example.com",
        "password": "secret",
        "smtp_host": "smtp",
        "smtp_port": 25,
        "from_addr": "user@example.com",
    }
    monkeypatch.setattr(delivery, "load_email_config", lambda: config)
    monkeypatch.setattr(
        delivery,
        "_load_publishers",
        lambda: [
            {"id": "a", "name": "J", "publisher": "aps"},
            {"id": "b", "name": "J", "publisher": "aps"},
            {"id": "off", "enabled": False, "publisher": "disabled"},
        ],
    )
    monkeypatch.setattr(
        delivery,
        "_load_keywords",
        lambda: {
            "scope_definition": {"s": {"topics": ["laser — topic"]}},
            "keyword_catalog": [{"terms": ["<plasma>"]}],
        },
    )
    monkeypatch.setattr(delivery, "EmailSender", FakeSender)
    report = tmp_path / "report.md"
    report.write_text("## Paper\n**DOI** 10/x\n", encoding="utf-8")
    delivery._deliver(report, ["to@example.com"], "detailed")
    assert sent and sent[-1][1]["attachments"] == [str(report)]
    sent.clear()
    delivery._deliver(None, ["to@example.com"], "default")
    assert sent and "No Updates" in sent[-1][0][0]


def test_delivery_propagates_smtp_failure(monkeypatch, tmp_path):
    """An actual SMTP failure must make delivery fail."""
    class FailingSender:
        def __init__(self, **kwargs):
            pass

        def send(self, *args, **kwargs):
            raise RuntimeError("SMTP unavailable")


    monkeypatch.setattr(
        delivery,
        "load_email_config",
        lambda: {
            "username": "user@example.com",
            "password": "secret",
            "smtp_host": "smtp",
            "smtp_port": 25,
            "from_addr": "user@example.com",
        },
    )
    monkeypatch.setattr(delivery, "_load_publishers", list)
    monkeypatch.setattr(delivery, "_load_keywords", dict)
    monkeypatch.setattr(delivery, "EmailSender", FailingSender)

    with pytest.raises(RuntimeError, match="SMTP unavailable"):
        delivery._deliver(None, ["to@example.com"], "default")
