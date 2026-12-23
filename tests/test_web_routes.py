"""Integration checks for the assembled FastAPI application."""

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from db.database import DatabaseClient
from web import shared
from web.app import app
from web.routes import reports


def test_registered_web_workflows(tmp_path, monkeypatch):
    """Exercise all router groups through HTTP with isolated data and reports."""
    monkeypatch.setattr(shared, "DB_PATH", tmp_path / "web.db")
    monkeypatch.setattr(reports, "DATA_DIR", tmp_path)
    monkeypatch.setattr(reports, "AUTO_REPORT_DIR", tmp_path / "auto")
    monkeypatch.setattr(reports, "USER_REPORT_DIR", tmp_path / "user")
    with shared.open_database() as database:
        database.insert_rss_basicinfo("10/test", "Title", "url", "journal", "pub", "2026")

    def reject_full_table_read(self):
        pytest.fail("The dashboard should count rows without loading all papers.")

    monkeypatch.setattr(DatabaseClient, "get_all_papers", reject_full_table_read)

    # Keep HTTP tests independent of worker-thread wakeups in restricted runners.
    async def inline(function, *args, **kwargs):
        return function(*args)

    monkeypatch.setattr("anyio.to_thread.run_sync", inline)

    async def check():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            for path in (
                "/dashboard", "/papers", "/phase-c", "/e2-failures",
                "/relevance-review", "/report", "/source-quality", "/static/css/style.css",
            ):
                response = await client.get(path)
                assert response.status_code == 200, path
                assert response.headers["x-frame-options"] == "DENY"
            status = (await client.get("/pipeline/status")).json()
            assert status["total"] == 1
            assert status["pending_report"] == 0
            health = await client.get("/healthz")
            assert health.status_code == 200
            assert health.headers["cache-control"] == "no-store"
            assert health.json() == status["runtime"]
            random_page = await client.get("/relevance-review/random")
            assert random_page.status_code == 303
            assert random_page.headers["location"].startswith("/relevance-review")
            assert (await client.get("/relevance-review/10/missing")).status_code == 404
            assert (await client.post("/api/relevance-reviews", json={})).status_code == 422
            assert (await client.post("/api/e2-failures/1/pdf")).status_code == 415

    asyncio.run(check())


def test_database_closes_after_route_error(tmp_path, monkeypatch):
    """An exception must release the current connection and permit the next request."""
    monkeypatch.setattr(shared, "DB_PATH", tmp_path / "web.db")
    with pytest.raises(RuntimeError, match="route failure"), shared.open_database() as database:
        raise RuntimeError("route failure")
    assert database.conn is None
    with shared.open_database() as next_database:
        assert next_database.get_papers_count() == 0
