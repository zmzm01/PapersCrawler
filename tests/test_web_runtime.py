"""Check startup metadata and deployment readiness without real source edits."""

from datetime import datetime

from web import runtime
from web.app import health_check


def test_source_changes_and_restart(tmp_path, monkeypatch):
    """Detect edits even when HEAD is unchanged and recover after a restart."""
    monkeypatch.setattr(runtime, "_SOURCE", tmp_path)
    source = tmp_path / "sql.py"
    source.write_text("version = 1")
    monkeypatch.setattr(runtime, "_STARTUP_SOURCE", runtime._fingerprint())
    monkeypatch.setattr(runtime, "_STARTUP_COMMIT", runtime._commit())
    (tmp_path / "README.md").write_text("docs only")
    status = runtime.runtime_status()
    assert status["commit"] is None
    assert datetime.fromisoformat(status["started_at"]).tzinfo
    assert status["state"] == "current"

    source.write_text("version = 2")
    assert health_check().status_code == 503
    assert runtime.runtime_status() == {**status, "state": "stale"}
    source.write_text("version = 1")
    source.rename(tmp_path / "new.py")
    assert runtime.runtime_status()["state"] == "stale"
    monkeypatch.setattr(runtime, "_STARTUP_SOURCE", runtime._fingerprint())
    assert health_check().status_code == 200


def test_unreadable_source(tmp_path, monkeypatch):
    """Fail readiness checks without leaking paths if the checkout disappears."""
    monkeypatch.setattr(runtime, "_SOURCE", tmp_path / "missing")
    response = health_check()
    assert response.status_code == 503
    assert runtime.runtime_status()["state"] == "unknown"
    assert str(tmp_path).encode() not in response.body
