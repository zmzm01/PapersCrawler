"""Regression cases for article screening and reversible decisions."""

from unittest.mock import Mock

import json

import pytest
import requests

from config import CFG
from db.database import DatabaseClient
from pipeline import article_types as types
from sources.rss import RSSProcessor
from web import phase_c as center


@pytest.mark.parametrize("publisher,title", [
    ("aps", "Wang, Zhang, and Nestler Reply"),
    ("aps", "Mendonça, Jachymski, and Wang Reply"),
    ("aps", "Reply to “Comment on Something”"),
    ("aps", "Editorial: Closing the Collection"),
    ("aip", "Retraction: “A paper”"),
    ("aip", "Guest Editorial: Precision instruments"),
    ("science", "EDITOR’S NOTE on the Research Article “Example”"),
    ("science", "Editorial expression of concern for the Research Article"),
    ("science", "New Products"),
    ("science", "In Science Journals"),
])
def test_notices(publisher, title):
    """Detect explicit notices without consulting an external index."""
    assert types._title_reason(publisher, title)


@pytest.mark.parametrize("title", [
    "Evidence for itinerant electron-local moment interaction in Li-doped α-MnTe",
    "Response to external magnetic fields in thin films",
    "Correction of wavefront aberrations by feedback",
    "Letter recognition by recurrent networks", "Retraction dynamics of liquid jets",
])
def test_research_titles(title):
    """Scientific words alone do not establish the publication type."""
    assert types._title_reason("aps", title) is None


def test_section_and_notice_direction():
    """Only a matching journal or the notice itself should be excluded."""
    assert not types._section("aps", ["Letter"])
    assert not types._section("aip", ["Letter"])
    assert not types._section("science", ["Letter", "research-article"])
    assert not types._section("science", ["Journal Article"])
    assert types._section("science", ["Policy Forum"])
    assert types._section("science", ["ScienceInsider"])
    notice = {"DOI": "10/new", "update-to": [{"type": "retraction", "DOI": "10/original"}]}
    assert types._crossref_notice(notice, "10/new")
    assert not types._crossref_notice(notice, "10/original")


def test_rss_and_decisions(tmp_path, monkeypatch):
    """An RSS decision can be reversed and survives later source refreshes."""
    monkeypatch.setattr(CFG, "PREFETCH_NON_RESEARCH", True)
    xml = """<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
    <channel><item><title>Policy topic</title><dc:type>Policy Forum</dc:type>
    <link>https://www.science.org/doi/10.1126/science.test</link>
    <dc:identifier>doi:10.1126/science.test</dc:identifier></item></channel></rss>"""
    with RSSProcessor() as rss:
        paper = rss.parse_rss(xml, {"publisher": "science"})[0]
    assert paper.article_type == "Policy Forum"
    path = tmp_path / "papers.db"
    with DatabaseClient(path) as db:
        db.init_db_papers()
        db.insert_rss_basicinfo(paper.doi, paper.title, paper.url, "Science", "science", "2026")
        types._screen_rss(db, paper, "science")
        row = center._entry(db.conn.execute(center._QUEUE).fetchone())
        assert row["article_filter"] == "RSS · Policy Forum"
        assert not db.get_pending_publisher_papers("science")
        assert not db.get_pendings("relevance_screen_status")
        center._process(path, row["id"], "restore", row["version"],
                        json.dumps({"reason": "需要重新核对"}).encode())
        types._screen_rss(db, paper, "science")
        assert db.get_pending_publisher_papers("science")[0]["article_filter"] == "keep"
        assert len(db.get_pendings("relevance_screen_status")) == 1


def test_classify_keeps_uncertain_and_manual_decisions(tmp_path, monkeypatch):
    """An outage is retryable, while a completed lookup is cached."""
    monkeypatch.setattr(CFG, "SCIENCE_TYPE_LOOKUP", True)
    path = tmp_path / "papers.db"
    with DatabaseClient(path) as db:
        db.init_db_papers()
        for doi in ("10.1126/science.one", "10.1126/science.two"):
            db.insert_rss_basicinfo(doi, "Title", "https://science.org", "Science", "science", "2026")
            db.record_publisher_page_failure(doi, "challenge", "now", "bot_block")
        assert not types._classify(db, lookup=Mock(side_effect=requests.Timeout()), apply=True)
        lookup = Mock(return_value={"10.1126/science.one": ["Letter"],
                                    "10.1126/science.two": ["Journal Article"]})
        assert types._classify(db, lookup=lookup, apply=True) == {
            "10.1126/science.one": "Europe PMC · Letter",
        }
        assert not types._classify(db, lookup=lookup, apply=True)
        lookup.assert_called_once()
        row = center._entry(db.conn.execute(center._QUEUE + " AND p.article_filter IS NULL").fetchone())
        center._process(path, row["id"], "exclude", row["version"],
                        json.dumps({"reason": "Letter"}).encode())
        assert not db.get_pendings("relevance_screen_status")
        row = center._entry(db.conn.execute(center._QUEUE + " AND p.id=?", (row["id"],)).fetchone())
        center._process(path, row["id"], "restore", row["version"],
                        json.dumps({"reason": "需要重新核对"}).encode())
        assert len(db.get_pendings("relevance_screen_status")) == 1


def test_highlights_without_rss_label(tmp_path, monkeypatch):
    """Filter the recurring Science column before relevance screening."""
    from types import SimpleNamespace

    monkeypatch.setattr(CFG, "PREFETCH_NON_RESEARCH", True)
    paper = SimpleNamespace(doi="10.1126/test", title="In Other Journals")
    with DatabaseClient(tmp_path / "db") as db:
        db.init_db_papers()
        db.insert_rss_basicinfo(paper.doi, paper.title, "https://doi.org/" + paper.doi,
                                "Science", "science", "2026")
        types._screen_rss(db, paper, "science")
        assert "Research Highlights" in db.conn.execute("SELECT article_filter FROM papers").fetchone()[0]
    assert types._section("science", ["Research Highlights"])
    assert not types._title_reason("science", "In other journals and databases")
