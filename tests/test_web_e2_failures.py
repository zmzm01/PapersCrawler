"""Regression tests for the Phase E2 manual PDF workflow."""

import asyncio
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from db.database import DatabaseClient
from web import app as web_app
from web import shared
from web.routes import e2

PDF = b"%PDF-1.7\ntest document\n%%EOF\n"


async def _request(method, url, *, content=b"", headers=None):
    """Call a recovery route with a browser-shaped request."""
    parsed = urlsplit(url)
    scope = {
        "type": "http",
        "scheme": "http",
        "method": method,
        "path": parsed.path,
        "query_string": parsed.query.encode(),
        "headers": [
            (key.lower().encode(), value.encode())
            for key, value in (headers or {}).items()
        ],
        "server": ("testserver", 80),
    }
    async def receive():
        return {"type": "http.request", "body": content}

    request = Request(scope, receive)
    if method == "GET":
        response = web_app.e2_failures_page(
            request,
            search=request.query_params.get("search", ""),
            page=int(request.query_params.get("page", 1)),
        )
        return SimpleNamespace(status_code=response.status_code, text=response.body.decode())
    paper_id = int(parsed.path.split("/")[3])
    try:
        result = await web_app.upload_e2_pdf(
            request, paper_id, reuse=request.query_params.get("reuse") == "true",
        )
    except HTTPException as error:
        return SimpleNamespace(status_code=error.status_code)
    return SimpleNamespace(status_code=200, json=lambda: result)


@pytest.fixture
def e2_queue(tmp_path, monkeypatch):
    """Build representative current and historical E2 records."""
    database_path = tmp_path / "papers.db"
    output_dir = tmp_path / "mineru_output"
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    monkeypatch.setattr(e2, "MINERU_OUTPUT_DIR", output_dir)
    monkeypatch.setattr(e2, "E2_PAGE_SIZE", 2)

    async def run_inline(function, *args):
        return function(*args)

    monkeypatch.setattr(e2, "run_in_threadpool", run_inline)
    with DatabaseClient(database_path) as database:
        database.init_db_papers()
        database.conn.executemany(
            """
            INSERT INTO papers (
                id, doi, title, page_url, pdf_url,
                mineru_parse_status, mineru_parse_error, mineru_parse_date,
                relevance_screen_status, relevance_screen_category,
                relevance_screen_confidence
            ) VALUES (
                ?, ?, ?, 'https://example.com/article', 'javascript:alert(1)',
                ?, ?, '2026-12-04 09:00:00', 'success', ?, 'high'
            )
            """,
            [
                (1, "10.1234/first#part", "Upload Paper", "failed", "PDF 403", "A"),
                (2, "10.1234/retry", "Retry Paper", "pending", "MinerU timeout", "B"),
                (3, "10.1234/old", "Old Paper", "pending", "Missing PDF", "D"),
                (4, "10.1234/skipped", "Skipped Paper", "pending",
                 "NonResearchPageError: not an article", "B"),
                (5, "10.1234/clear", "Clear Paper", "pending", None, "B"),
                (6, "10.1234/success", "Successful Paper", "success", None, "C"),
            ],
        )
        database.conn.commit()
        database.add_fulltext_locations("10.1234/first#part", [{
            "url": "https://repository.example/preprint.pdf",
            "pdf_url": "https://repository.example/preprint.pdf",
            "source": "openalex", "is_oa": True, "version": "submittedVersion",
        }])
    client = SimpleNamespace(
        get=lambda url: asyncio.run(_request("GET", url)),
        post=lambda url, **options: asyncio.run(_request("POST", url, **options)),
    )
    return client, database_path, output_dir


def _parse_state(database_path, paper_id):
    """Read the persisted E2 status, error and date."""
    with DatabaseClient(database_path) as database:
        return tuple(database.conn.execute(
            """
            SELECT mineru_parse_status, mineru_parse_error, mineru_parse_date
            FROM papers WHERE id = ?
            """,
            (paper_id,),
        ).fetchone())


def test_failure_queue_lists_current_and_retained_errors(e2_queue):
    """Retried errors remain visible, and skipped or unattempted rows stay out."""
    client, _, _ = e2_queue
    first_page = client.get("/e2-failures").text
    assert "共 3 篇" in first_page
    assert "Old Paper" in first_page
    assert "未满足当前 E2 初筛条件" in first_page
    assert "Retry Paper" in first_page
    assert "MinerU timeout" in first_page
    assert "Skipped Paper" not in first_page
    assert "Clear Paper" not in first_page
    second_page = client.get("/e2-failures?page=2").text
    assert "Upload Paper" in second_page
    assert "https://example.com/article" in second_page
    assert "https://doi.org/10.1234/first%23part" in second_page
    assert "javascript:alert" not in second_page
    assert "https://repository.example/preprint.pdf" in second_page
    assert "预印本 · repository.example" in second_page
    assert "Upload Paper" in client.get("/e2-failures?search=10.1234/FIRST").text


def test_upload_queues_pdf_and_rejects_duplicate(e2_queue):
    """A browser upload installs the pipeline file and clears the stale error."""
    client, database_path, output_dir = e2_queue
    endpoint = "/api/e2-failures/1/pdf"
    headers = {"Content-Type": "application/pdf", "X-Confirm-DOI": "yes"}
    assert client.post(endpoint, content=PDF).status_code == 415
    assert client.post(endpoint, content=b"<html>", headers=headers).status_code == 422
    assert _parse_state(database_path, 1)[:2] == ("failed", "PDF 403")
    response = client.post(endpoint, content=PDF, headers=headers)
    assert response.json() == {"ok": True}
    destination = output_dir / "10.1234_first#part" / "paper.pdf"
    assert destination.read_bytes() == PDF
    assert _parse_state(database_path, 1) == ("pending", None, None)
    assert "Upload Paper" not in client.get("/e2-failures?search=Upload").text
    assert client.post(endpoint, content=PDF.replace(b"test", b"different"), headers=headers).status_code == 409
    assert destination.read_bytes() == PDF


def test_retry_existing_pdf_and_reject_ineligible_paper(e2_queue):
    """A saved PDF can be queued again while current screening remains enforced."""
    client, database_path, output_dir = e2_queue
    path = output_dir / "10.1234_retry" / "paper.pdf"
    path.parent.mkdir(parents=True)
    path.write_bytes(PDF)
    headers = {"Content-Type": "application/pdf", "X-Confirm-DOI": "yes"}
    assert "?reuse=true" in client.get("/e2-failures?search=Retry").text
    assert client.post(
        "/api/e2-failures/2/pdf", headers=headers, content=PDF,
    ).status_code == 409
    assert client.post(
        "/api/e2-failures/2/pdf?reuse=true", headers=headers,
    ).status_code == 200
    assert _parse_state(database_path, 2) == ("pending", None, None)
    assert path.read_bytes() == PDF
    for paper_id in (3, 4, 5, 6):
        assert client.post(
            f"/api/e2-failures/{paper_id}/pdf", content=PDF, headers=headers,
        ).status_code == 409


def test_upload_size_and_disk_error_preserve_failed_state(e2_queue, monkeypatch):
    """An oversized or unwritable upload leaves the failure available to retry."""
    client, database_path, _ = e2_queue
    endpoint = "/api/e2-failures/1/pdf"
    headers = {"Content-Type": "application/pdf", "X-Confirm-DOI": "yes"}
    monkeypatch.setattr(e2, "PDF_UPLOAD_LIMIT", len(PDF) - 1)
    assert client.post(endpoint, content=PDF, headers=headers).status_code == 413
    monkeypatch.setattr(e2, "PDF_UPLOAD_LIMIT", len(PDF))

    def write_error(*args):
        raise OSError("test filesystem failure")

    monkeypatch.setattr(e2, "store_pdf_if_missing", write_error)
    with pytest.raises(OSError, match="test filesystem failure"):
        client.post(endpoint, content=PDF, headers=headers)
    assert _parse_state(database_path, 1)[:2] == ("failed", "PDF 403")


@pytest.mark.parametrize("legacy", [True, False])
def test_deferred_pdf_upload(e2_queue, legacy):
    """Expose cooldown and quota rows until a single successful upload."""
    client, database_path, _ = e2_queue
    with DatabaseClient(database_path) as database:
        database.conn.execute("UPDATE papers SET publisher = 'aps' WHERE id = 5")
        database.conn.execute(
            "INSERT INTO publisher_rate_limits VALUES ('aps', 4102444800)"
        )
        if not legacy:
            database.record_e2_deferral("10.1234/clear", "daily_limit")
        database.conn.commit()
    page = "/e2-failures?search=clear"
    html = client.get(page).text
    assert "Clear Paper" in html
    assert ("出版社当前处于冷却期" if legacy else "当日下载总额已用完") in html
    endpoint = "/api/e2-failures/5/pdf"
    headers = {"Content-Type": "application/pdf", "X-Confirm-DOI": "yes"}
    assert client.post(endpoint, content=PDF, headers=headers).status_code == 200
    assert "Clear Paper" not in client.get(page).text
    assert client.post(endpoint, content=PDF, headers=headers).status_code == 409
    assert _parse_state(database_path, 5) == ("pending", None, None)


def test_unknown_and_conflicting_doi(e2_queue, monkeypatch):
    """Require confirmation for ambiguous files and reject explicit conflicts."""
    client, path, output = e2_queue
    endpoint = "/api/e2-failures/1/pdf"
    headers = {"Content-Type": "application/pdf"}
    monkeypatch.setattr(e2, "_pdf_identity", lambda *_: "unknown")
    assert client.post(endpoint, content=PDF, headers=headers).status_code == 428
    monkeypatch.setattr(e2, "_pdf_identity", lambda *_: "mismatch")
    headers["X-Confirm-DOI"] = "yes"
    assert client.post(endpoint, content=PDF, headers=headers).status_code == 422
    assert _parse_state(path, 1)[:2] == ("failed", "PDF 403")
    assert not list(output.rglob("paper.pdf"))
    with DatabaseClient(path) as db:
        assert db.conn.execute("SELECT COUNT(*) FROM e2_events").fetchone()[0] == 0
    monkeypatch.setattr(e2, "_pdf_identity", lambda *_: "matched")
    headers.pop("X-Confirm-DOI")
    assert client.post(endpoint, content=PDF, headers=headers).status_code == 200
    with DatabaseClient(path) as db:
        assert [row[0] for row in db.conn.execute(
            "SELECT action FROM e2_events ORDER BY id"
        )] == ["manual", "identity"]


def test_page_locations_use_one_query(e2_queue):
    """Batch mixed-case keys while preserving priority and filtering sources."""
    _, database_path, _ = e2_queue
    with DatabaseClient(database_path) as database:
        database.conn.executemany(
            """INSERT INTO paper_fulltext_locations
               (doi, url, source, is_oa, priority, discovered_at)
               VALUES ('10.test/mixed', ?, ?, ?, ?, 'today')""",
            [
                ("later", "openalex", 1, 20),
                ("first", "openalex", 1, 1),
                ("closed", "openalex", 0, 2),
                ("other", "publisher", 1, 3),
            ],
        )
        statements = []
        database.conn.set_trace_callback(statements.append)
        assert database.get_openalex_locations_for_page([]) == {}
        locations = database.get_openalex_locations_for_page(
            ["10.test/Mixed", "10.test/empty", "10.1234/first#part"]
        )
        assert len(statements) == 1
        assert [row["url"] for row in locations["10.test/Mixed"]] == ["first", "later"]
        assert not locations["10.test/empty"]
        assert len(locations["10.1234/first#part"]) == 1


def test_large_upload_survives_shared_descriptor(e2_queue, monkeypatch):
    """A child process consuming the descriptor must not truncate a replacement."""
    import os

    client, database_path, output_dir = e2_queue
    endpoint = "/api/e2-failures/1/pdf"
    headers = {"Content-Type": "application/pdf", "X-Confirm-DOI": "yes"}
    destination = output_dir / "10.1234_first#part" / "paper.pdf"
    destination.parent.mkdir(parents=True)
    partial = b"%PDF-1.7\nstartxref\n0\n%%EOF\n".ljust(4096, b"x")
    destination.write_bytes(partial)
    assert "本地 PDF 未通过首尾检查" in client.get("/e2-failures?search=Upload").text
    assert client.post(endpoint, content=partial, headers=headers).status_code == 422
    assert _parse_state(database_path, 1)[:2] == ("failed", "PDF 403")
    assert destination.read_bytes() == partial

    def consume_descriptor(*args, stdin, stdout, **kwargs):
        descriptor = stdin.fileno()
        assert os.read(descriptor, 5) == b"%PDF-"
        os.lseek(descriptor, 0, os.SEEK_END)
        stdout.write(b"DOI: 10.1234/first#part")

    monkeypatch.setattr("web.pdf_identity.subprocess.run", consume_descriptor)
    complete = partial + b"x" * (1024 * 1024) + b"\n%%EOF\n"
    assert client.post(endpoint, content=complete, headers=headers).status_code == 200
    assert destination.read_bytes() == complete
