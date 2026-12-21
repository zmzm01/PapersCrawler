"""Coverage for WebUI helpers and read-only/report routes."""

import asyncio
import time
from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse

import web.app as web_app
from web import shared
from web.routes import dashboard, reviews
from web.routes import reports as report_routes


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("cloudflare challenge", "Bot / Cloudflare"),
        ("NonResearchPageError", "Non-research article"),
        ("connection refused", "Network / Timeout"),
        ("HTTP 429", "LLM API Error"),
        ("MinerU parse_pdf failed", "MinerU Error"),
        ("No dc.type metadata", "Page Parse Error"),
        ("404 not found", "Data Missing"),
        ("publisher disabled", "Publisher Disabled"),
        ("other", "Other"),
        ("", "Unknown"),
    ],
)
def test_classify_error_categories(message, expected):
    """Dashboard error classification maps representative messages."""
    assert dashboard._classify_error(message) == expected


def test_timeago_and_safe_fulltext_resolution(tmp_path, monkeypatch):
    """Relative times and MinerU paths handle all boundary cases."""
    now = time.time()
    assert report_routes._timeago(0) == ""
    assert report_routes._timeago(now - 10) == "just now"
    assert report_routes._timeago(now - 120).endswith("m ago")
    assert report_routes._timeago(now - 7200).endswith("h ago")
    assert report_routes._timeago(now - 172800).endswith("d ago")
    assert report_routes._timeago(now - 1209600).endswith("w ago")
    data_dir = tmp_path / "data"
    fulltext = data_dir / "mineru" / "paper" / "full.md"
    fulltext.parent.mkdir(parents=True)
    fulltext.write_text("full", encoding="utf-8")
    monkeypatch.setattr(reviews, "DATA_DIR", data_dir)
    assert reviews._resolve_mineru_fulltext("mineru/paper") == fulltext
    assert reviews._resolve_mineru_fulltext("") is None
    assert reviews._resolve_mineru_fulltext("../outside") is None
    fulltext.unlink()
    assert reviews._resolve_mineru_fulltext("mineru/paper") is None


def test_database_initialization_is_cached_per_path(tmp_path, monkeypatch):
    """Repeated WebUI requests do not rerun expensive database migrations."""
    calls = []

    class FakeDatabase:
        def init_db_papers(self):
            calls.append("init")

    database_path = tmp_path / "papers.db"
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    shared._INITIALIZED_DATABASE_PATHS.discard(str(database_path.resolve()))

    shared._ensure_database_initialized(FakeDatabase())
    shared._ensure_database_initialized(FakeDatabase())

    assert calls == ["init"]


def test_pipeline_status_and_weekly_stats(tmp_path, monkeypatch):
    """Dashboard data functions close the database and classify errors."""

    class Cursor:
        def fetchone(self):
            return (2,)

        def fetchall(self):
            return []

    class FakeDB:
        def __init__(self, path):
            self.conn = SimpleNamespace(
                execute=lambda *args: Cursor(), close=lambda: None
            )

        def init_db_papers(self):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.conn.close()

        def get_phase_stats(self):
            return [
                {
                    "label": "Phase C",
                    "status_counts": {"failed": 1},
                    "error_texts": ["cloudflare"],
                }
            ]

    monkeypatch.setattr(shared, "DB_PATH", tmp_path / "fake.db")
    monkeypatch.setattr(shared, "DatabaseClient", FakeDB)
    result = dashboard._pipeline_status()
    assert result["total"] == 2
    assert result["pending_report"] == 2
    assert result["phases"]["Phase C"]["failed_breakdown"] == {"Bot / Cloudflare": 1}
    weekly = web_app.pipeline_weekly_stats()
    assert weekly["ok"] is True
    assert len(weekly["days"]) == 7


def test_basic_routes_and_report_file_routes(tmp_path, monkeypatch):
    """Redirect, report listing, data and download routes cover success/errors."""
    auto = tmp_path / "auto"
    user = tmp_path / "user"
    data = tmp_path / "data"
    auto.mkdir()
    user.mkdir()
    data.mkdir()
    report = auto / "report_20260824.md"
    report.write_text("## Paper\n**DOI** 10/x\n", encoding="utf-8")
    monkeypatch.setattr(report_routes, "AUTO_REPORT_DIR", auto)
    monkeypatch.setattr(report_routes, "USER_REPORT_DIR", user)
    monkeypatch.setattr(report_routes, "DATA_DIR", data)
    monkeypatch.setattr(
        report_routes,
        "templates",
        SimpleNamespace(TemplateResponse=lambda *args, **kwargs: args[2]),
    )
    reports = report_routes._list_reports()
    assert reports[0]["paper_count"] == 1
    assert asyncio.run(web_app.root_redirect()).status_code == 302
    assert web_app.report_list().body.startswith(b'{"ok":true')
    data_response = web_app.report_data(report.name)
    assert data_response.status_code == 200
    assert web_app.report_data("missing.md").status_code == 404
    assert web_app.report_data("../secret.md").status_code == 400
    download_response = web_app.download_report(report.name)
    assert download_response.filename == report.name
    assert web_app.download_report("missing.md").status_code == 404
    assert web_app.download_report("../secret.md").status_code == 400
    page = web_app.report_page(SimpleNamespace(), show="")
    assert page["selected_filename"] == report.name


def test_review_validation_and_missing_detail(tmp_path, monkeypatch):
    """Review API rejects malformed payloads and missing papers cleanly."""

    class FakeDB:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def init_db_papers(self):
            return None

        def get_relevance_review_detail(self, doi):
            return None

    monkeypatch.setattr(shared, "DB_PATH", tmp_path / "fake.db")
    monkeypatch.setattr(shared, "DatabaseClient", lambda path: FakeDB())
    request = SimpleNamespace()
    missing = web_app.relevance_review_detail(request, "10/missing")
    assert missing.status_code == 404
    empty = web_app.save_relevance_review(
        web_app.RelevanceReviewPayload(doi="", decision="A")
    )
    assert empty.status_code == 422
    long_notes = web_app.save_relevance_review(
        web_app.RelevanceReviewPayload(doi="x", decision="A", notes="x" * 20001)
    )
    assert long_notes.status_code == 422
    long_reviewer = web_app.save_relevance_review(
        web_app.RelevanceReviewPayload(doi="x", decision="A", reviewer="x" * 201)
    )
    assert long_reviewer.status_code == 422
    invalid_scope = web_app.save_relevance_review(
        web_app.RelevanceReviewPayload(
            doi="x", decision="A", scope="unknown",
        )
    )
    assert invalid_scope.status_code == 422


def test_security_headers_middleware():
    """HTTP middleware adds all security response headers."""

    async def call_next(_request):
        return JSONResponse({"ok": True})

    response = asyncio.run(
        web_app.security_headers_middleware(SimpleNamespace(), call_next)
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in response.headers["permissions-policy"]


def test_report_count_cache_refresh(tmp_path, monkeypatch):
    """Reuse counts until a report changes and drop deleted files from the list."""
    monkeypatch.setattr(report_routes, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(report_routes, "AUTO_REPORT_DIR", tmp_path)
    monkeypatch.setattr(report_routes, "USER_REPORT_DIR", tmp_path / "user")
    report = tmp_path / "report_test.md"
    report.write_text("**DOI**", encoding="utf-8")
    assert report_routes._list_reports()[0]["paper_count"] == 1
    hits = report_routes._report_paper_count.cache_info().hits
    assert report_routes._list_reports()[0]["paper_count"] == 1
    assert report_routes._report_paper_count.cache_info().hits == hits + 1
    report.write_text("**DOI**\n**DOI**", encoding="utf-8")
    assert report_routes._list_reports()[0]["paper_count"] == 2
    report.unlink()
    assert report_routes._list_reports() == []


def test_report_source_selection_and_broken_entries(tmp_path, monkeypatch):
    """Same-name reports retain their origin across selection, preview and download."""
    auto = tmp_path / "auto"
    user = tmp_path / "user"
    monkeypatch.setattr(report_routes, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(report_routes, "AUTO_REPORT_DIR", auto)
    monkeypatch.setattr(report_routes, "USER_REPORT_DIR", user)
    name = "report_today.md"
    for directory in (auto, user):
        directory.mkdir()
        (directory / name).write_text(directory.name, encoding="utf-8")
    (user / "report_bad.md").write_bytes(b"\xff")
    (user / "report_link.md").symlink_to(auto / name)
    (user / "report_dir.md").mkdir()
    assert len(report_routes._list_reports()) == 2
    request = SimpleNamespace(url=SimpleNamespace(path="/report"))
    page = web_app.report_page(request, show=name, source="user")
    assert 'value="?source=user&amp;show=report_today.md" selected' in page.body.decode()
    assert b'"content":"user"' in web_app.report_data(name, "user").body
    assert b'"content":"auto"' in web_app.report_data(name).body
    assert web_app.download_report(name, "user").path == str(user / name)
    assert web_app.report_data("report_bad.md", "user").status_code == 422
    assert web_app.report_data("report_link.md", "user").status_code == 400
    assert web_app.report_data(name, "unknown").status_code == 400
    (user / name).unlink()
    assert web_app.download_report(name, "user").status_code == 404


def test_weekly_chart_counts_recovered_paper_once(tmp_path, monkeypatch):
    """A reportable paper can retain a failure without inflating the chart."""
    from datetime import date

    monkeypatch.setattr(shared, "DB_PATH", tmp_path / "weekly.db")
    today = date.today().strftime("%Y%m%d")
    with shared.open_database() as database:
        database.insert_rss_basicinfo(
            "10/test", "Recovered", "https://example.org", "Journal", "Press", today,
            created_date=today,
        )
        database.conn.execute(
            """UPDATE papers SET publisher_page_fetched_status='failed',
               llm_summary_status='success', llm_relevance_status='success',
               llm_relevance_category='B', llm_relevance_basis='fulltext'"""
        )
        database.conn.commit()
    day = web_app.pipeline_weekly_stats()["days"][-1]
    assert day["total"] == day["reportable"] == 1
    assert day["publisher_failed"] == day["total_failed"] == 1
    assert day["failed_not_reportable"] == 0
