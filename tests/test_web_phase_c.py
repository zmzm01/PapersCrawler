"""Offline tests for the Phase C recovery UI."""

import asyncio
import time
from unittest.mock import Mock

from httpx import ASGITransport, AsyncClient
from parsel import Selector

from db.database import DatabaseClient
from web import app as web_app
from web import phase_c, shared
from web.routes import phase_c as phase_c_routes


def test_phase_c_manual_center(tmp_path, monkeypatch):
    """Validate scope, preview, cooldown, guarded saves and repeat requests."""
    path = tmp_path / "queue.db"
    monkeypatch.setattr(shared, "DB_PATH", path)
    monkeypatch.setattr(phase_c_routes, "load_publishers", lambda: [{"publisher": "science"}])
    async def inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(phase_c_routes, "run_in_threadpool", inline)
    monkeypatch.setattr("fastapi.routing.run_in_threadpool", inline)
    runner = Mock()
    monkeypatch.setattr(phase_c.subprocess, "run", runner)
    with DatabaseClient(path) as database:
        database.init_db_papers()
        for doi in ("10.1126/test", "10.1126/other", "10.1126/new"):
            database.insert_rss_basicinfo(
                doi, doi, "https://www.science.org/doi/" + doi, "Science", "science", "2026",
            )
        for doi in ("10.1126/test", "10.1126/other"):
            database.record_publisher_page_failure(doi, "failure", "now", "bot_block")
        database.conn.execute(
            "UPDATE papers SET publisher_page_fetched_status='pending' WHERE doi='10.1126/other'"
        )
        database.defer_publisher_until("science", time.time() + 900)

    async def check():
        async with AsyncClient(
            transport=ASGITransport(app=web_app.app), base_url="http://testserver",
        ) as client:
            listing = await client.get("/phase-c?state=cooling")
            assert listing.status_code == 200
            assert "共 2 篇" in listing.text and "10.1126/new" not in listing.text
            assert "当前筛选 0 篇" in (await client.get("/phase-c?state=ready")).text
            page = await client.get("/phase-c?search=10.1126/test")
            card = Selector(text=page.text).css("article.pc-entry")[0]
            url = "/api/phase-c/" + card.attrib["data-id"] + "/"
            headers = {"X-Paper-Version": card.attrib["data-version"]}
            assert (await client.post(url + "retry")).status_code == 403
            assert (await client.post(url + "retry", headers=headers)).status_code == 409
            runner.assert_not_called()
            html = """<meta name="dc.Type" content="research-article">
                <meta name="dc.Identifier" scheme="doi" content="10.1126/test">
                <section id="abstract"><div role="paragraph">Preview text</div></section>"""
            wrong = html.replace("10.1126/test", "10.1126/other")
            assert (await client.post(url + "preview", headers=headers, content=wrong)).status_code == 422
            preview = await client.post(url + "preview", headers=headers, content=html)
            assert preview.json()["abstract"] == "Preview text"
            bad = {"pdf_url": "https://www.science.org.example.com/fake.pdf"}
            assert (await client.post(url + "save", headers=headers, json=bad)).status_code == 422
            fields = {"pdf_url": "https://www.science.org/doi/pdf/10.1126/test"}
            partial = await client.post(url + "save", headers=headers, json=fields)
            assert partial.json()["complete"] is False
            assert (await client.post(url + "save", headers=headers, json=fields)).status_code == 409
            headers["X-Paper-Version"] = partial.json()["version"]
            saved = await client.post(url + "save", headers=headers, json=preview.json())
            assert saved.json()["complete"]
            assert (await client.post(url + "save", headers=headers, json=fields)).status_code == 409
            assert "共 1 篇" in (await client.get("/phase-c")).text

    asyncio.run(check())
    with DatabaseClient(path) as database:
        row = database.conn.execute("SELECT * FROM papers WHERE doi='10.1126/test'").fetchone()
        assert row["publisher_page_fetched_status"] == "success"
        assert row["abstract_source"] == "manual"
        assert row["pdf_url"].endswith("10.1126/test")
        assert database.publisher_rate_limited("science")
