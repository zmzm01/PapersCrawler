"""SMTP parsing and recipient selection."""

import pytest

from extensions.email import mail_config as config


def test_email_config(tmp_path, monkeypatch):
    """Validate SMTP settings and recipient precedence."""
    for name in (
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USERNAME",
        "SMTP_PASSWORD",
        "SMTP_FROM_ADDR",
        "SMTP_TO_ADDRS",
    ):
        monkeypatch.delenv(name, raising=False)
    assert config.load_email_config() == {}
    monkeypatch.setenv("SMTP_HOST", "smtp")
    monkeypatch.setenv("SMTP_PORT", "bad")
    monkeypatch.setenv("SMTP_USERNAME", "u")
    monkeypatch.setenv("SMTP_PASSWORD", "p")
    monkeypatch.setenv("SMTP_FROM_ADDR", "f")
    assert config.load_email_config() == {}
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USE_TLS", "no")
    monkeypatch.setenv("SMTP_TO_ADDRS", "a@example.com, b@example.com")
    assert config.load_email_config()["use_tls"] is False
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert config.load_email_recipients() == ["a@example.com", "b@example.com"]
    (tmp_path / "email.yaml").write_text(
        "recipients:\n  - email: enabled@example.com\n    enabled: true\n  - email: off@example.com\n    enabled: false\n",
        encoding="utf-8",
    )
    assert config.load_email_recipients() == ["enabled@example.com"]
    (tmp_path / "email.yaml").write_text("recipients: [", encoding="utf-8")
    assert config.load_email_recipients() == ["a@example.com", "b@example.com"]


@pytest.mark.parametrize("body", ["", "recipients: []", "recipients:\n  - enabled: false"])
def test_empty_recipient_file_does_not_enable_environment_list(tmp_path, monkeypatch, body):
    """An existing empty recipient list suppresses the environment fallback."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "load_email_config", lambda: {"to_addrs": ["fallback@example.org"]})
    assert config.load_email_recipients() == ["fallback@example.org"]
    (tmp_path / "email.yaml").write_text(body, encoding="utf-8")
    assert config.load_email_recipients() == []
