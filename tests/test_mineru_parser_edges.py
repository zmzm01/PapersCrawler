"""Coverage for MinerU polling, extraction and convenience APIs."""

import io
import zipfile
from types import SimpleNamespace

import pytest
import requests

import processors.mineru_paper_parser as mineru


def test_request_retry_context_and_parse_flow(tmp_path, monkeypatch):
    """Retry helper, context manager and parse orchestration are deterministic."""
    parser = mineru.MinerUParser("token")
    responses = [type("Response", (), {"raise_for_status": lambda self: None})()]

    def request_with_one_failure(*args, **kwargs):
        if len(responses) == 1:
            responses.append(None)
            raise requests.ConnectionError("offline")
        return responses.pop(0)

    monkeypatch.setattr(parser._session, "request", request_with_one_failure)
    monkeypatch.setattr(
        mineru, "time", SimpleNamespace(sleep=lambda _delay: None, time=lambda: 0.0)
    )
    assert parser._request_with_retry("get", "https://example") is not None
    parser.close()
    parser.close()

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
    output = tmp_path / "out"
    parser = mineru.MinerUParser("token")
    parser._create_batch = lambda filename: ("batch", ["upload"])
    parser._upload_file = lambda url, path: None
    parser._poll_batch = lambda batch, filename: "zip"
    parser._download_and_extract = lambda url, directory: (
        directory / "full.md"
    ).write_text("full", encoding="utf-8")
    assert parser.parse_pdf(pdf, output) == output
    with pytest.raises(FileNotFoundError):
        parser.parse_pdf(tmp_path / "missing.pdf")
    monkeypatch.setattr(mineru, "MinerUParser", lambda token: parser)
    assert mineru.parse_paper(pdf, "token", output) == output


def test_mineru_batch_poll_and_zip_extract(tmp_path, monkeypatch):
    """Batch errors, pending progress, success and zip extraction are covered."""
    parser = mineru.MinerUParser("token")
    parser._request_with_retry = lambda *args, **kwargs: type(
        "Response",
        (),
        {
            "json": lambda self: {"code": 1, "msg": "bad"},
        },
    )()
    with pytest.raises(RuntimeError, match="获取上传地址"):
        parser._create_batch("paper.pdf")

    states = iter(
        [
            {
                "code": 0,
                "data": {
                    "extract_result": [
                        {
                            "file_name": "paper.pdf",
                            "state": "running",
                            "extract_progress": {
                                "extracted_pages": 1,
                                "total_pages": 2,
                            },
                        }
                    ]
                },
            },
            {
                "code": 0,
                "data": {
                    "extract_result": [
                        {
                            "file_name": "paper.pdf",
                            "state": "done",
                            "full_zip_url": "https://zip",
                        }
                    ]
                },
            },
        ]
    )
    parser._request_with_retry = lambda *args, **kwargs: type(
        "Response", (), {"json": lambda self: next(states)}
    )()
    fake_clock = SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _delay: None)
    monkeypatch.setattr(mineru, "time", fake_clock)
    assert parser._poll_batch("batch", "paper.pdf") == "https://zip"

    failed = {
        "code": 0,
        "data": {
            "extract_result": [
                {
                    "file_name": "paper.pdf",
                    "state": "failed",
                    "err_code": "E",
                    "err_msg": "bad pdf",
                }
            ]
        },
    }
    parser._request_with_retry = lambda *args, **kwargs: type(
        "Response", (), {"json": lambda self: failed}
    )()
    fake_clock.monotonic = lambda: 0.0
    with pytest.raises(RuntimeError, match="bad pdf"):
        parser._poll_batch("batch", "paper.pdf")

    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("full.md", "# full")
        archive.writestr("images/x.txt", "image")
    response = type(
        "Response",
        (),
        {
            "raise_for_status": lambda self: None,
            "iter_content": lambda self, chunk_size: [payload.getvalue(), b""],
        },
    )()
    parser._request_with_retry = lambda *args, **kwargs: response
    destination = tmp_path / "extract"
    parser._download_and_extract("https://zip", destination)
    assert (destination / "full.md").read_text(encoding="utf-8") == "# full"


def test_mineru_rejects_unsafe_result_archive(tmp_path):
    """MinerU result archives cannot write outside their output directory."""
    parser = mineru.MinerUParser("token")
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("../escaped.txt", "unsafe")
    response = type(
        "Response",
        (),
        {
            "raise_for_status": lambda self: None,
            "iter_content": lambda self, chunk_size: [payload.getvalue()],
        },
    )()
    parser._request_with_retry = lambda *args, **kwargs: response

    with pytest.raises(RuntimeError, match="unsafe path"):
        parser._download_and_extract("https://zip", tmp_path / "extract")
    assert not (tmp_path / "escaped.txt").exists()
    parser.close()


def test_mineru_rejects_oversized_result_archive(tmp_path, monkeypatch):
    """MinerU extraction enforces the configured uncompressed size limit."""
    parser = mineru.MinerUParser("token")
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("full.md", "oversized")
    response = type(
        "Response",
        (),
        {
            "raise_for_status": lambda self: None,
            "iter_content": lambda self, chunk_size: [payload.getvalue()],
        },
    )()
    parser._request_with_retry = lambda *args, **kwargs: response
    monkeypatch.setattr(mineru, "MAX_RESULT_UNCOMPRESSED_BYTES", 1)

    with pytest.raises(RuntimeError, match="extraction size limit"):
        parser._download_and_extract("https://zip", tmp_path / "extract")
    parser.close()


@pytest.mark.parametrize("failure", [TimeoutError("poll timeout"), requests.ConnectionError("offline")])
def test_parse_resumes_uploaded_task_after_transient_error(tmp_path, failure):
    """A later parser instance resumes the same batch without uploading again."""
    from unittest.mock import Mock
    import json

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.7 original\n%%EOF\n")
    output = tmp_path / "out"
    with mineru.MinerUParser("token") as parser:
        parser._create_batch = Mock(return_value=("old-batch", ["upload"]))
        parser._upload_file = Mock()
        parser._poll_batch = Mock(side_effect=failure)
        with pytest.raises(type(failure)):
            parser.parse_pdf(pdf, output)
    task_path = output / ".mineru-task.json"
    assert json.loads(task_path.read_text())["batch_id"] == "old-batch"
    assert "token" not in task_path.read_text()
    with mineru.MinerUParser("token") as resumed:
        resumed._create_batch = Mock(side_effect=AssertionError("duplicate task"))
        resumed._upload_file = Mock(side_effect=AssertionError("duplicate upload"))
        resumed._poll_batch = Mock(return_value="zip")
        resumed._download_and_extract = lambda _url, directory: (
            directory / "full.md"
        ).write_text("full")
        assert resumed.parse_pdf(pdf, output) == output
        resumed._poll_batch.assert_called_once_with("old-batch", "paper.pdf")
    assert not task_path.exists()


@pytest.mark.parametrize("scenario", ["failed", "changed", "download_error", "auth_error"])
def test_resumption_replacement_policy(tmp_path, scenario):
    """Only changed input or confirmed terminal tasks allow a new upload."""
    import hashlib
    from unittest.mock import Mock

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
    output = tmp_path / "out"
    output.mkdir()
    task_path = output / ".mineru-task.json"
    with mineru.MinerUParser("token") as parser:
        parser._save_task(task_path, {
            "batch_id": "old", "filename": pdf.name,
            "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        })
        parser._create_batch = Mock(return_value=("new", ["upload"]))
        parser._upload_file = Mock()
        parser._download_and_extract = lambda _url, directory: (
            directory / "full.md"
        ).write_text("full")
        if scenario == "failed":
            parser._poll_batch = Mock(side_effect=[mineru._TerminalBatchError("failed"), "zip"])
        elif scenario == "changed":
            pdf.write_bytes(b"%PDF-1.7 changed\n%%EOF\n")
            parser._poll_batch = Mock(return_value="zip")
        elif scenario == "auth_error":
            parser._poll_batch = Mock(side_effect=RuntimeError("no permission"))
        else:
            parser._poll_batch = Mock(return_value="zip")
            parser._download_and_extract = Mock(side_effect=requests.ConnectionError("zip offline"))
        if scenario in ("failed", "changed"):
            parser.parse_pdf(pdf, output)
            parser._create_batch.assert_called_once()
            parser._upload_file.assert_called_once()
            assert not task_path.exists()
        else:
            with pytest.raises((RuntimeError, requests.ConnectionError)):
                parser.parse_pdf(pdf, output)
            parser._create_batch.assert_not_called()
            parser._upload_file.assert_not_called()
            assert task_path.exists()


@pytest.mark.parametrize("code,terminal", [(-60012, True), (-60013, False), (503, False)])
def test_poll_classifies_only_confirmed_missing_tasks(code, terminal):
    """Permission and service errors must not trigger a duplicate submission."""
    with mineru.MinerUParser("token") as parser:
        parser._request_with_retry = lambda *_args, **_kwargs: SimpleNamespace(
            json=lambda: {"code": code, "msg": "error"},
        )
        with pytest.raises(RuntimeError) as caught:
            parser._poll_batch("batch", "paper.pdf")
        assert isinstance(caught.value, mineru._TerminalBatchError) is terminal


def test_poll_budget_includes_http_retries(monkeypatch):
    """A stalled polling request cannot restart its timeout for every retry."""
    elapsed = [0.0]
    calls = []

    def sleep(delay):
        elapsed[0] += delay

    def request(*_args, **kwargs):
        calls.append(kwargs["timeout"])
        elapsed[0] += kwargs["timeout"][1]
        raise requests.Timeout("slow")

    monkeypatch.setattr(mineru, "time", SimpleNamespace(
        monotonic=lambda: elapsed[0], sleep=sleep,
    ))
    monkeypatch.setattr(mineru, "POLL_TIMEOUT", 5)
    with mineru.MinerUParser("token") as parser:
        monkeypatch.setattr(parser._session, "request", request)
        with pytest.raises(TimeoutError):
            parser._poll_batch("batch", "paper.pdf")
    assert elapsed[0] == 5
    assert calls == [(5, 5)]


def test_truncated_pdf_rejected_before_batch(tmp_path):
    """Reject incomplete input before requesting a remote batch."""
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.7\ntruncated")
    with mineru.MinerUParser("token") as parser, pytest.raises(ValueError, match="不完整"):
        parser.parse_pdf(pdf)
