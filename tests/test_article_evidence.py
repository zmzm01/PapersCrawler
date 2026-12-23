"""Offline classification evidence, validation and recheck tests."""

import gzip
import json
import time

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from db.database import DatabaseClient
from sources.publisher import (
    AcceptedPaperError,
    APSScraper,
    NonResearchPageError,
    ScienceScraper,
)
from web import app, phase_c, shared

APS = """<html><script>Object.assign(window.apsPageData, {"pageType":"accepted_paper",
"content":{"id":"10.1103/test"}});</script><h1>Evidence for a result</h1></html>"""
SCIENCE = """<html><meta name="dc.Identifier" content="10.1126/test">
<meta property="article:section" content="Careers | Working Life">
<script>alert('NOT_FOR_WEB')</script></html>"""


def _insert(db, doi, publisher):
    db.insert_rss_basicinfo(doi, "Evidence for a result", "https://doi.org/" + doi,
                            "Journal", publisher, "2026")
    db.record_publisher_page_failure(doi, "challenge", "now", "bot_block")


def _act(path, action, **fields):
    with DatabaseClient(path) as db:
        paper = phase_c._entry(db.conn.execute(phase_c._QUEUE).fetchone())
    return phase_c._process(path, paper["id"], action, paper["version"], json.dumps(fields).encode())


def test_aps_embedded_type_pending_then_recheck(tmp_path):
    """An accepted article has a real DOI and is checked again after publication."""
    scraper = APSScraper(tmp_path)
    scraper.html = APS
    scraper.page_url = "https://doi.org/10.1103/test"
    assert scraper.article_citation_doi() == "10.1103/test"
    with pytest.raises(AcceptedPaperError):
        scraper.parse_page()
    with DatabaseClient(tmp_path / "db") as db:
        db.init_db_papers()
        _insert(db, "10.1103/test", "aps")
        db.defer_accepted("10.1103/test", APS)
        db.release_accepted()
        row = db.conn.execute("SELECT * FROM papers").fetchone()
        assert row["article_filter"] == "accepted" and row["accepted_until"] > time.time()
        assert not db.get_pendings("relevance_screen_status")
        assert db.conn.execute("SELECT verification FROM article_reviews").fetchone()[0] == "matched"
        db.conn.execute("UPDATE papers SET accepted_until=0")
        db.release_accepted()
        assert db.get_pending_publisher_papers("aps")[0]["doi"] == "10.1103/test"


def test_archive_validates_and_deduplicates(tmp_path, monkeypatch):
    """Exclude and restore are separate immutable events; raw pages remain private."""
    path = tmp_path / "db"
    monkeypatch.setattr(shared, "DB_PATH", path)
    with DatabaseClient(path) as db:
        db.init_db_papers()
        _insert(db, "10.1126/test", "science")
    reason = "Careers · Working Life"
    for payload in ({}, {"reason": "其他非研究内容"},
                    {"reason": reason, "html": SCIENCE.replace("1126", "1103"), "confirm": True},
                    {"reason": reason, "html": "<title>Just a moment...</title>", "confirm": True},
                    {"reason": reason, "html": "<html>unverified</html>"}):
        with pytest.raises(HTTPException) as failed:
            _act(path, "exclude", **payload)
        assert failed.value.status_code == 422
    _act(path, "exclude", reason=reason, note="Checked heading", html=SCIENCE)
    _act(path, "restore", reason="需要重新核对", html=SCIENCE)
    with DatabaseClient(path) as db:
        rows = db.conn.execute("SELECT * FROM article_reviews ORDER BY id").fetchall()
        assert [row["action"] for row in rows] == ["exclude", "restore"]
        assert rows[0]["note"] == "Checked heading"
        assert "Working Life" in rows[0]["sections"]
        assert rows[1]["previous_filter"] == "人工 · " + reason
        blobs = db.conn.execute("SELECT html_gzip FROM article_review_html").fetchall()
        assert len(blobs) == 1 and gzip.decompress(blobs[0][0]).decode() == SCIENCE
    request = Request({"type": "http", "path": "/phase-c/reviews", "headers": []})
    body = app.article_reviews(request, search="working life").body.decode()
    assert "Checked heading" in body and "NOT_FOR_WEB" not in body
    _act(path, "accepted", reason="Accepted Paper")
    assert "待正式发表" in app.phase_c_page(request, state="accepted").body.decode()


@pytest.mark.parametrize("section", ["Careers | Working Life", "Policy Forum", "Working Life"])
def test_science_section(section, tmp_path):
    """Use explicit Science section metadata even if the title has no cue."""
    scraper = ScienceScraper(tmp_path)
    scraper.html = SCIENCE.replace("Careers | Working Life", section)
    with pytest.raises(NonResearchPageError, match="Science section"):
        scraper.parse_page()


def test_supplement_archive_requires_confirmation_on_save(tmp_path):
    """Preview alone never archives a file; an opted-in save stores the HTML."""
    path = tmp_path / "db"
    with DatabaseClient(path) as db:
        db.init_db_papers()
        _insert(db, "10.1126/test", "science")
        body = """<html><meta name="dc.Type" content="research-article">
        <meta name="dc.Identifier" scheme="doi" content="10.1126/test">
        <section id="abstract"><div role="paragraph">Text</div></section></html>"""
        paper = phase_c._entry(db.conn.execute(phase_c._QUEUE).fetchone())
        result = phase_c._preview(paper, body.encode())
        assert not db.conn.execute("SELECT * FROM article_reviews").fetchall()
        _act(path, "save", **result, html=body)
        assert db.conn.execute("SELECT action FROM article_reviews").fetchone()[0] == "sample"
        assert db.conn.execute("SELECT abstract FROM papers").fetchone()[0] == "Text"


def test_standalone_sample_without_metadata(tmp_path):
    """Store a confirmed unparseable article without changing its queue state."""
    path = tmp_path / "db"
    with DatabaseClient(path) as db:
        db.init_db_papers()
        _insert(db, "10.1126/test", "science")
    fields = dict(reason="DOI 无法解析", html="<article>Unparsed content</article>")
    with pytest.raises(HTTPException):
        _act(path, "sample", **fields)
    _act(path, "sample", confirm=True, **fields)
    with DatabaseClient(path) as db:
        assert db.conn.execute(phase_c._QUEUE).fetchone()["article_filter"] is None
        assert db.conn.execute("SELECT verification FROM article_reviews").fetchone()[0] == "unverified"


@pytest.mark.parametrize("source", [
    '<link rel="canonical" href="https://www.science.org/doi/10.1126/test">'
    '<section id="abstract"><p>New <i>result</i></p></section>',
    '<meta name="citation_doi" content="10.1126/test">'
    '<meta name="citation_abstract" content="New result">',
])
def test_science_fallbacks(tmp_path, source):
    """Recover alternative Science metadata and paragraph layouts."""
    scraper = ScienceScraper(tmp_path)
    scraper.html = '<meta name="dc.Type" content="research-article">' + source
    paper = scraper.parse_page()
    assert paper.doi == "10.1126/test"
    assert " ".join(paper.abstract.split()) == "New result"


@pytest.mark.parametrize(("section", "reason"), [
    ("Introduction to Special Issue", "introduction to special issue"),
    ("Books et al.", "books et al"),
    ("Policy Forum", "policy forum"),
    ("Research Highlights", "research highlights"),
])
def test_science_article_header(tmp_path, section, reason):
    """Read the main section even when dc.Type only says introduction."""
    scraper = ScienceScraper(tmp_path)
    scraper.html = f"""<meta name="dc.Type" content="introduction">
    <header><div class="meta-panel__type"><span>{section}</span></div></header>"""
    with pytest.raises(NonResearchPageError, match="Science section: " + reason):
        scraper.parse_page()


def test_science_print_story(tmp_path):
    """Identify the print version independently from the online news DOI."""
    from article_evidence import _inspect_html
    from pipeline.phase_c import _has_bot_markers

    scraper = ScienceScraper(tmp_path)
    scraper.html = """<html><meta name="publication_doi" content="10.1126/science.web">
    <ul class="news-article__hero__top-meta"><li><a>Careers</a></li>
    <li><a>Working Life</a></li></ul><h1>Title</h1>
    <div><span>A version of this story appeared in Science, Vol 394.</span>
    <a href="/doi/epdf/10.1126/science.print">PDF</a></div>
    <a href="/doi/epdf/10.1126/science.other">Related</a>
    <script src="/challenge-platform"></script></html>"""
    assert not scraper._is_bot_page(scraper.html)
    assert not _has_bot_markers(scraper.html)
    assert scraper.article_citation_doi() == "10.1126/science.print"
    assert _inspect_html(scraper.html, "10.1126/science.print")[1] == "matched"
    with pytest.raises(ValueError):
        _inspect_html(scraper.html, "10.1126/science.other")
    with pytest.raises(NonResearchPageError, match="working life"):
        scraper.parse_page()


def test_science_embedded_script_and_related_links(tmp_path):
    """A shared script and related column links do not override article evidence."""
    from pipeline.phase_c import _has_bot_markers

    scraper = ScienceScraper(tmp_path)
    scraper.html = """<html><meta name="dc.Type" content="research-article">
    <meta name="dc.Identifier" content="aef6880">
    <meta name="publication_doi" content="10.1126/sciadv.aef6880">
    <header><div class="meta-panel__type"><span>Research Article</span></div></header>
    <h1>Challenges in biology</h1><section id="abstract"><p>Results</p></section>
    <aside><a>Working Life</a></aside><script src="/challenge-platform"></script></html>"""
    assert not scraper._is_bot_page(scraper.html, "Challenges in biology")
    assert not _has_bot_markers(scraper.html)
    assert scraper.parse_page().doi == "10.1126/sciadv.aef6880"
    for check in (scraper._is_bot_page, _has_bot_markers):
        assert check(scraper.html, "Just a moment...")
        assert check(scraper.html + "<script>_cf_chl_opt</script>")


def test_replay_sample_does_not_commit_fields(tmp_path):
    """Reparse stored HTML for the same paper without changing queue status."""
    path = tmp_path / "db"
    with DatabaseClient(path) as db:
        db.init_db_papers()
        _insert(db, "10.1126/test", "science")
    html = """<meta name="dc.Type" content="research-article">
    <meta name="citation_doi" content="10.1126/test">
    <section id="abstract"><p>New result</p></section>"""
    _act(path, "sample", reason="页面结构异常", html=html)
    assert _act(path, "replay")["abstract"] == "New result"
    with DatabaseClient(path) as db:
        assert not db.conn.execute(phase_c._QUEUE).fetchone()["abstract"]
        assert db.conn.execute("SELECT COUNT(*) FROM article_reviews").fetchone()[0] == 1


def test_aps_abstract_only_waits_for_publication_check(tmp_path):
    """An OpenAlex landing page and a preprint do not confirm APS publication."""
    doi = "10.1103/test"
    with DatabaseClient(tmp_path / "papers.db") as db:
        db.init_db_papers()
        db.insert_paper_basicinfo(
            doi, "Evidence", "https://doi.org/" + doi, "Journal", "aps", "2026", "crossref",
        )
        db.conn.execute(
            """UPDATE papers SET cr_metadata_fetched_status='success', abstract='Abstract',
               abstract_source='openalex', mineru_defer_reason='publisher_cooldown'"""
        )
        db.add_fulltext_locations(doi, [
            {"url": "https://doi.org/" + doi, "version": "publishedVersion"},
            {"pdf_url": "https://example.org/preprint.pdf", "version": "submittedVersion",
             "is_oa": True},
        ], source="openalex")
        assert not db.get_pending_publisher_papers("aps", skip_crossref_abstract=True)
        db.update_relevance_screen(doi, "B", "[]", "high", "", "success", "now")
        assert not db.get_relevance_screen_candidates(require_pdf_url=False)
        assert db.get_e2_failures("", 1, 25)[1] == 0
        assert db.get_pending_publisher_papers("aps", skip_crossref_abstract=True)
        item = phase_c._entry(db.conn.execute(phase_c._QUEUE).fetchone())
        assert item["reason"] == "待核实出版状态" and not item["accepted"]
        assert not db.conn.execute("SELECT 1 FROM article_reviews").fetchone()
        db.add_fulltext_locations(doi, [
            {"pdf_url": "https://example.org/final.pdf", "version": "publishedVersion",
             "is_oa": True},
        ], source="openalex")
        assert db.get_relevance_screen_candidates(require_pdf_url=False)
        assert db.get_e2_failures("", 1, 25)[1] == 1
        assert not db.get_pending_publisher_papers("aps", skip_crossref_abstract=True)


def test_accepted_recheck_survives_abstract_and_failed_attempt(tmp_path):
    """After seven days a stored abstract must not suppress the publication check."""
    doi = "10.1103/test"
    with DatabaseClient(tmp_path / "papers.db") as db:
        db.init_db_papers()
        _insert(db, doi, "aps")
        db.conn.execute(
            """UPDATE papers SET abstract='Evidence', cr_metadata_fetched_status='success',
               pdf_url='https://journals.aps.org/pdf/old'"""
        )
        db.update_relevance_screen(doi, "A", "[]", "high", "", "success", "now")
        db.update_mineru_error(doi, "not_yet_published: Accepted Paper", "skipped", "now")
        db.defer_accepted(doi, APS)
        db.conn.execute("UPDATE papers SET accepted_until=0")
        db.release_accepted()
        assert db.get_pending_publisher_papers("aps", skip_crossref_abstract=True)
        assert not db.get_relevance_screen_candidates(require_pdf_url=False)
        db.record_publisher_page_failure(doi, "timeout", "now", "navigation_timeout")
        assert not db.get_relevance_screen_candidates(require_pdf_url=False)
        db.update_publisher_page(doi, "Abstract", "[]", "https://journals.aps.org/pdf/final",
                                 "2026", "success", "now")
        assert db.get_relevance_screen_candidates(require_pdf_url=False)[0]["doi"] == doi


def test_due_aps_crossref_priority_and_manual_abstract(tmp_path, monkeypatch):
    """Only a matching VOR promotes a recheck and an abstract cannot release E2."""
    from types import SimpleNamespace

    from pipeline import phase_b

    path = tmp_path / "recheck.db"
    first, second = "10.1103/first", "10.1103/second"
    monkeypatch.setattr(phase_b.CFG, "SKIP_PHASE_B", False)
    monkeypatch.setattr(phase_b.CFG, "OPENALEX_ENABLED", False)
    monkeypatch.setattr(phase_b.CFG, "MAX_PAPERS_PER_PHASE", 1)
    calls = []

    def fetch(client, doi):
        calls.append(doi)
        return SimpleNamespace(raw={"DOI": doi.upper(), "link": [{
            "URL": "https://link.aps.org/article/" + doi,
            "content-version": "vor" if doi == second else "am",
        }]})

    monkeypatch.setattr(phase_b.CrossrefClient, "fetch_by_doi", fetch)
    with DatabaseClient(path) as db:
        db.init_db_papers()
        for doi in (first, second):
            _insert(db, doi, "aps")
            db.update_relevance_screen(doi, "B", "[]", "high", "", "success", "now")
            db.defer_accepted(doi)
        db.conn.execute("UPDATE papers SET cr_metadata_fetched_status='success'")
        assert not db.due_aps_rechecks(20)
        db.conn.execute("UPDATE papers SET accepted_until=0")
        phase_b.phase_b_crossref(db)
        assert calls == [first]
        db.release_accepted()
        phase_b.phase_b_crossref(db)
        assert calls == [first, second]
        assert not db.due_aps_rechecks(20)
        assert db.get_pending_publisher_papers("aps")[0]["doi"] == second
        assert not db.get_relevance_screen_candidates(require_pdf_url=False)
        context = phase_c._queue_context(db, "", "aps", "recheck", 1, {"aps"}, str)
        assert context["matched"] == 2
        assert not phase_c._queue_context(db, "", "aps", "review", 1, {"aps"}, str)["matched"]
        target = next(item for item in context["papers"] if item["doi"] == second)
        assert all(item["reason"] == "到期复查" for item in context["papers"])
        db.conn.execute("UPDATE papers SET aps_vor_checked_at=0")
        assert db.due_aps_rechecks(20) == [first]
        db.defer_accepted(first)
        db.conn.commit()

    result = phase_c._process(path, target["id"], "save",
                              target["version"],
                              json.dumps({"abstract": "Only an abstract"}).encode())
    assert result["needs_publication"] and not result["complete"]
    with DatabaseClient(path) as db:
        assert not db.get_relevance_screen_candidates(require_pdf_url=False)
        row = db.conn.execute(phase_c._QUEUE + " AND p.doi=?", (second,)).fetchone()
        assert row["abstract"] == "Only an abstract"
        assert row["aps_vor_url"].endswith(second)
    result = phase_c._process(
        path, row["id"], "save", result["version"],
        json.dumps({"pdf_url": "https://journals.aps.org/prl/pdf/" + second}).encode(),
    )
    assert result["complete"]
    with DatabaseClient(path) as db:
        assert db.get_relevance_screen_candidates()[0]["doi"] == second


def test_recheck_network_errors_and_manual_override(tmp_path, monkeypatch):
    """A failed refresh cannot replace metadata or override a later manual decision."""
    from types import SimpleNamespace

    import requests

    from pipeline import phase_b

    doi = "10.1103/test"
    url = "https://link.aps.org/article/" + doi
    with DatabaseClient(tmp_path / "test.db") as db:
        db.init_db_papers()
        _insert(db, doi, "aps")
        db.defer_accepted(doi)
        db.conn.execute(
            "UPDATE papers SET accepted_until=0, cr_metadata_fetched_status='success'"
        )
        db.release_accepted()

        def fail(client, identifier):
            raise requests.Timeout()

        monkeypatch.setattr(phase_b.CrossrefClient, "fetch_by_doi", fail)
        phase_b._refresh_aps_rechecks(db, 20)
        assert db.due_aps_rechecks(20) == [doi]
        with pytest.raises(ValueError):
            phase_b._aps_vor_url(doi, SimpleNamespace(raw={"DOI": "10.1103/other"}))
        assert not phase_b._aps_vor_url(doi, SimpleNamespace(raw={
            "DOI": doi, "link": [{"URL": url + "2", "content-version": "vor"}],
        }))
        db.conn.execute("UPDATE papers SET article_filter='keep'")
        db.record_aps_recheck(doi, url)
        assert not db.conn.execute("SELECT aps_vor_url FROM papers").fetchone()[0]
