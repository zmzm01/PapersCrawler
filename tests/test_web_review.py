"""Integration tests for the manual relevance review WebUI."""

import html
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from starlette.requests import Request

from db.database import DatabaseClient, FetchStatus
from web import app as web_app
from web import shared
from web.routes import reviews


def _seed_review_paper(
    database_path, data_dir, doi="10.0000/web-review",
):
    """Create one full-text relevance paper in a temporary database."""
    output_dir = "mineru_output/web-review"
    with DatabaseClient(database_path) as database:
        database.init_db_papers()
        database.insert_rss_basicinfo(
            doi, "Web Review Paper", "https://example.com/paper",
            "Journal", "publisher", "2026-08-20",
        )
        database.update_relevance_screen(
            doi, "B", "[]", "medium", "screen reason",
            FetchStatus.SUCCESS.value, "2026-08-20",
        )
        database.update_mineru_result(
            doi, "# Full text", output_dir,
            FetchStatus.SUCCESS.value, "2026-08-20",
        )
        database.update_llm_relevance(
            doi, "B", "[]", "medium", "final reason",
            FetchStatus.SUCCESS.value, "2026-08-20", basis="fulltext",
        )
    fulltext_path = data_dir / output_dir / "full.md"
    fulltext_path.parent.mkdir(parents=True)
    fulltext_path.write_text("# Full text evidence", encoding="utf-8")
    return doi


def _make_request(path):
    """Build the minimal Starlette request scope used by route tests."""
    return Request({
        "type": "http",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
        "root_path": "",
        "http_version": "1.1",
    })


def test_manual_review_queue_and_detail_render(tmp_path, monkeypatch):
    """Queue and detail pages show the seeded paper and safe full text."""
    database_path = tmp_path / "papers.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    doi = _seed_review_paper(database_path, data_dir)
    with DatabaseClient(database_path) as database:
        database.conn.execute("UPDATE papers SET pdf_url = ?", ("file:///invalid.pdf",))
        database.conn.commit()
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    monkeypatch.setattr(reviews, "DATA_DIR", data_dir)

    queue_response = web_app.relevance_review_page(_make_request("/relevance-review"))
    detail_response = web_app.relevance_review_detail(
        _make_request(f"/relevance-review/{doi}"), doi,
    )

    assert queue_response.status_code == 200
    assert "Web Review Paper" in queue_response.body.decode()
    assert detail_response.status_code == 200
    assert "Full text evidence" in detail_response.body.decode()
    assert "file:///invalid.pdf" not in detail_response.body.decode()
    assert "https://example.com/paper" in detail_response.body.decode()


def test_manual_review_post_appends_audit_record(tmp_path, monkeypatch):
    """POST saves a review while leaving the LLM category unchanged."""
    database_path = tmp_path / "papers.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    doi = _seed_review_paper(database_path, data_dir)
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    monkeypatch.setattr(reviews, "DATA_DIR", data_dir)

    response = web_app.save_relevance_review(
        web_app.RelevanceReviewPayload(
            doi=doi,
            decision="A",
            reviewer="alice",
            notes="正文证据支持直接相关",
        )
    )

    assert response.status_code == 200
    assert response.body == b'{"ok":true,"review_id":1}'
    with DatabaseClient(database_path) as database:
        row = database.get_relevance_review_queue(status_filter="reviewed")[0]
        assert row["review_decision"] == "A"
        assert row["llm_relevance_category"] == "B"


def test_screen_audit_renders_and_saves_without_production_override(
    tmp_path, monkeypatch,
):
    """The old-D audit is usable in WebUI and remains report-isolated."""
    database_path = tmp_path / "papers.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    doi = _seed_review_paper(database_path, data_dir)
    with DatabaseClient(database_path) as database:
        database.register_relevance_audit_cohort("legacy-d-200", [{
            "doi": doi,
            "predicted_category": "D",
            "predicted_confidence": "high",
            "predicted_reason": "old screen rejection",
            "predicted_model": None,
        }])
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    monkeypatch.setattr(reviews, "DATA_DIR", data_dir)

    queue_response = web_app.relevance_review_page(
        _make_request("/relevance-review"),
        scope="screen-audit", cohort="legacy-d-200",
    )
    detail_response = web_app.relevance_review_detail(
        _make_request(f"/relevance-review/{doi}"), doi,
        scope="screen-audit", cohort="legacy-d-200",
    )
    save_response = web_app.save_relevance_review(
        web_app.RelevanceReviewPayload(
            doi=doi, decision="B", notes="漏检", reviewer="alice", expected_review_id=0,
            scope="screen-audit", cohort="legacy-d-200",
        )
    )

    assert "随机 D 抽查" in queue_response.body.decode()
    detail_html = detail_response.body.decode()
    assert "old screen rejection" in detail_html
    assert "Full text evidence" not in detail_html
    assert save_response.status_code == 200
    stale = web_app.RelevanceReviewPayload(
        doi=doi, decision="C", scope="screen-audit", cohort="legacy-d-200",
        expected_review_id=0,
    )
    assert web_app.save_relevance_review(stale).status_code == 409
    with DatabaseClient(database_path) as database:
        assert database.count_relevance_audit_queue(
            "legacy-d-200", "reviewed",
        ) == 1
        production_review_count = database.conn.execute(
            "SELECT COUNT(*) FROM relevance_reviews WHERE doi = ?", (doi,),
        ).fetchone()[0]
        assert production_review_count == 0


def test_random_review_redirect_preserves_scope(tmp_path, monkeypatch):
    """Random audit navigation targets a pending item in the same cohort."""
    database_path = tmp_path / "papers.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    doi = _seed_review_paper(database_path, data_dir)
    with DatabaseClient(database_path) as database:
        database.register_relevance_audit_cohort("legacy-d-200", [{
            "doi": doi, "predicted_category": "D",
        }])
    monkeypatch.setattr(shared, "DB_PATH", database_path)

    response = web_app.random_relevance_review(
        scope="screen-audit", cohort="legacy-d-200",
        return_to=(
            "/relevance-review?scope=screen-audit&cohort=legacy-d-200"
            "&status=reviewed&search=laser"
        ),
    )

    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith(f"/relevance-review/{doi}?")
    assert "return_to=%2Frelevance-review%3Fscope%3Dscreen-audit" in location


def test_review_links_encode_doi_and_preserve_filters(tmp_path, monkeypatch):
    """Queue/detail navigation keeps filters and safely encodes DOI suffixes."""
    database_path = tmp_path / "papers.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    doi = _seed_review_paper(
        database_path, data_dir, doi="10.0000/review?source=ui#item",
    )
    with DatabaseClient(database_path) as database:
        database.update_relevance_screen(
            doi, "A", "[]", "medium", "different screen result",
            FetchStatus.SUCCESS.value, "2026-08-20",
        )
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    monkeypatch.setattr(reviews, "DATA_DIR", data_dir)

    queue_response = web_app.relevance_review_page(
        _make_request("/relevance-review"), status="all", category="B",
        confidence="medium", disagreement=True, search="review",
        sort="summary", page=1, per_page=100,
    )
    body = html.unescape(queue_response.body.decode())

    assert "/relevance-review/10.0000/review%3Fsource%3Dui%23item?" in body
    assert "status%3Dall" in body
    assert "category%3DB" in body
    assert "confidence%3Dmedium" in body
    assert "disagreement%3DTrue" in body
    assert "search%3Dreview" in body
    assert "sort%3Dsummary" in body
    assert 'class="review-row"' in body
    assert ">清空筛选</a>" in body
    assert ">审核</a>" in body

    return_to = (
        "/relevance-review?scope=fulltext&status=all&category=B"
        "&confidence=medium&disagreement=True&search=review&sort=summary"
    )
    detail_response = web_app.relevance_review_detail(
        _make_request(f"/relevance-review/{doi}"), doi, return_to=return_to,
    )
    detail_body = html.unescape(detail_response.body.decode())
    assert f'href="{return_to}"' in detail_body
    assert 'data-next-url="/relevance-review/random?' in detail_body
    assert "Ctrl Enter" in detail_body
    assert 'data-review-id="0"' in detail_body


def test_papers_summary_filter_queries_before_pagination(tmp_path, monkeypatch):
    """The WebUI summary filter excludes pending summaries and keeps counts aligned."""
    database_path = tmp_path / "papers.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    doi = _seed_review_paper(database_path, data_dir)
    with DatabaseClient(database_path) as database:
        database.update_llm_summary(
            doi, '{"one_sentence":"done"}', FetchStatus.SUCCESS.value, "2026-08-20",
        )
        database.insert_rss_basicinfo(
            "10.0000/web-pending", "Pending Summary Paper",
            "https://example.com/pending", "Journal", "publisher", "2026-08-20",
        )
        database.update_llm_relevance(
            "10.0000/web-pending", "B", "[]", "medium", "reason",
            FetchStatus.SUCCESS.value, "2026-08-20", basis="fulltext",
        )
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    monkeypatch.setattr(reviews, "DATA_DIR", data_dir)

    response = web_app.papers_page(
        _make_request("/papers?category=all&has_summary=true"),
        category="all", has_summary=True, search="web Journal", page=10**25,
    )

    body = response.body.decode()
    assert response.status_code == 200
    assert "Web Review Paper" in body
    assert "Pending Summary Paper" not in body


def test_review_preview_character_limit(tmp_path, monkeypatch):
    """Keep the last allowed Unicode character and exclude the remainder."""
    database_path = tmp_path / "papers.db"
    doi = _seed_review_paper(database_path, tmp_path)
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    monkeypatch.setattr(reviews, "DATA_DIR", tmp_path)
    path = tmp_path / "mineru_output/web-review/full.md"
    path.write_text("文" * 199_999 + "末尾", encoding="utf-8")
    response = web_app.relevance_review_detail(
        _make_request(f"/relevance-review/{doi}"), doi,
    )
    assert response.context["fulltext"] == "文" * 199_999 + "末"


def test_concurrent_review_saves_and_retries(tmp_path, monkeypatch):
    """Serialize stale tabs, accept identical retries and allow intentional edits."""
    database_path = tmp_path / "papers.db"
    doi = _seed_review_paper(database_path, tmp_path)
    monkeypatch.setattr(shared, "DB_PATH", database_path)
    ready = Barrier(2)

    def submit(decision):
        ready.wait(timeout=5)
        return web_app.save_relevance_review(web_app.RelevanceReviewPayload(
            doi=doi, decision=decision, expected_review_id=0,
        ))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, ["A", "B"]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    with DatabaseClient(database_path) as database:
        latest = database.get_relevance_review_detail(doi)
    retry = web_app.save_relevance_review(web_app.RelevanceReviewPayload(
        doi=doi, decision=latest["review_decision"], expected_review_id=0,
    ))
    assert json.loads(retry.body) == {
        "ok": True, "review_id": latest["review_id"], "unchanged": True,
    }
    edit = web_app.save_relevance_review(web_app.RelevanceReviewPayload(
        doi=doi, decision="C", expected_review_id=latest["review_id"],
    ))
    assert edit.status_code == 200
    with DatabaseClient(database_path) as database:
        assert database.conn.execute("SELECT COUNT(*) FROM relevance_reviews").fetchone()[0] == 2
        assert database.get_relevance_review_detail(doi)["review_decision"] == "C"


def test_paper_search_literal_terms_and_pagination(tmp_path, monkeypatch):
    """Match terms across fields, treat SQL wildcards literally and stabilize ties."""
    monkeypatch.setattr(shared, "DB_PATH", tmp_path / "papers.db")
    with shared.open_database() as database:
        for index in range(52):
            database.insert_rss_basicinfo(
                f"10.1234/item-{index}", f"Laser {index} 10%_test", "https://example.org",
                "Optics", "Example Press", "2026-12-21",
            )
        filters = {"category_filter": "all", "search": "OPTICS 10%_test press item-"}
        assert database.get_papers_count(**filters) == 52
        assert database.get_papers_count(search="10%_other") == 0
        assert database.get_papers_count(search="10%test") == 0
        first = database.get_papers(limit=50, **filters)
        assert first[0]["doi"] == "10.1234/item-51"
    page = web_app.papers_page(
        _make_request("/papers"), search=filters["search"], category="all",
        page=10**30, per_page=50,
    )
    assert page.context["page"] == 2
    assert [row["doi"] for row in page.context["papers"]] == ["10.1234/item-1", "10.1234/item-0"]
