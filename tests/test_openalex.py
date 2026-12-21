"""Unit tests for OpenAlex fallback and full-text candidate handling."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from db.database import DatabaseClient
from sources.fulltext import is_probable_pdf_url, resolve_candidates
from sources.openalex import OpenAlexClient, OpenAlexNotFoundError


class _Response:
    """Small requests response double."""

    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.headers = {}
        self.url = "https://api.openalex.org/works/test"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return self._payload


def test_openalex_rebuilds_abstract_and_locations():
    """OpenAlex inverted index and external OA locations are normalized."""
    work = {
        "id": "https://openalex.org/W1",
        "title": "A title",
        "publication_date": "2026-01-02",
        "abstract_inverted_index": {"first": [1], "abstract": [0]},
        "authorships": [{"author": {"display_name": "A", "orcid": "o"}}],
        "locations": [{
            "pdf_url": "https://repository.test/a.pdf",
            "landing_page_url": "https://repository.test/a",
            "version": "acceptedVersion",
            "is_oa": True,
        }],
    }
    metadata = OpenAlexClient.parse_work(work, "10.1000/x")
    assert metadata.abstract == "abstract first"
    assert metadata.authors == [{"name": "A", "orcid": "o"}]
    assert metadata.locations[0]["pdf_url"].endswith("a.pdf")


def test_openalex_client_404_is_not_retried():
    """A missing DOI is terminal and does not trigger retry sleeps."""
    class Session:
        headers = {}

        def get(self, *args, **kwargs):
            return _Response({}, 404)

        def close(self):
            pass

    client = OpenAlexClient(session=Session(), max_retries=3, requests_per_second=1000)
    try:
        try:
            client.fetch_by_doi("10.1000/missing")
        except OpenAlexNotFoundError:
            pass
        else:
            raise AssertionError("expected OpenAlexNotFoundError")
    finally:
        client.close()


def test_openalex_metadata_merge_and_external_location(tmp_path):
    """OpenAlex only fills empty Crossref fields and filters hosted content."""
    db = DatabaseClient(str(Path(tmp_path) / "papers.db"))
    db.init_db_papers()
    db.insert_rss_basicinfo("10.1000/x", "Crossref title", "https://page",
                            "J", "aps", "2026")
    metadata = SimpleNamespace(
        title="OpenAlex title", authors=[{"name": "A"}], journal="JA",
        published="2026-02-01", abstract="OpenAlex abstract",
        openalex_id="W1", locations=[
            {"url": "https://content.openalex.org/x", "source": "openalex"},
            {"url": "https://repository.test/x.pdf", "source": "openalex",
             "is_oa": True},
        ],
    )
    db.update_openalex_metadata("10.1000/x", metadata, "now")
    paper = db.get_all_papers()[0]
    assert paper["title"] == "Crossref title"
    assert paper["abstract"] == "OpenAlex abstract"
    assert json.loads(paper["metadata_provenance_json"])["abstract"] == "openalex"
    assert [item["url"] for item in db.get_fulltext_locations("10.1000/x")] == [
        "https://repository.test/x.pdf"
    ]
    assert resolve_candidates(db, paper)[0]["source"] == "openalex"


def test_fulltext_candidates_prefer_crossref_then_openalex(tmp_path):
    """Entitled Crossref URLs precede OA and legacy Publisher fallbacks."""
    db = DatabaseClient(str(Path(tmp_path) / "papers.db"))
    db.init_db_papers()
    db.insert_rss_basicinfo(
        "10.1000/order", "Title", "https://publisher.test/article",
        "J", "aps", "2026",
    )
    db.add_fulltext_locations(
        "10.1000/order",
        [{"url": "https://oa.test/paper.pdf", "source": "openalex"}],
    )
    db.add_fulltext_locations(
        "10.1000/order",
        [{"url": "https://crossref.test/paper.pdf", "source": "crossref"}],
    )
    paper = dict(db.get_all_papers()[0])
    paper["pdf_url"] = "https://publisher.test/paper.pdf"

    assert [item["source"] for item in resolve_candidates(db, paper)] == [
        "crossref", "openalex", "publisher",
    ]


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.nature.com/articles/s41467-026-77754-z", False),
        ("https://www.nature.com/articles/s41467-026-77754-z_reference.pdf", True),
        ("https://www.cambridge.org/content/view/x.pdf/div-title", True),
        ("https://www.science.org/doi/pdf/10.1126/test?download=true", True),
        ("https://doi.org/10.1038/s41467-026-77754-z", False),
        ("https://iopscience.iop.org/article/10.1088/1361-6587/aeb0c9", False),
        ("https://iopscience.iop.org/article/10.1088/1361-6587/aeb0c9/pdf", True),
        ("https://iopscience.iop.org/article/10.1088/1361-6587/aeb0c9/pdf/", True),
    ],
)
def test_probable_pdf_url_distinguishes_landing_pages(url, expected):
    """Direct PDF endpoints are separated from article and DOI landing URLs."""
    assert is_probable_pdf_url(url) is expected


def test_fallback_logs_merged_metadata_quality(tmp_path, monkeypatch, caplog):
    """Fallback diagnostics distinguish complete, incomplete and unavailable data."""
    import logging
    from unittest.mock import Mock

    import pipeline.phase_b as phase_b

    with DatabaseClient(tmp_path / "fallback.db") as db:
        db.init_db_papers()
        for name in ("complete", "incomplete", "missing", "failed"):
            db.insert_rss_basicinfo(f"10/{name}", "RSS title", "http://page", "J", "aps", "2026")
        timestamp = "2026-09-19 12:00:00"
        db.update_error_message(
            "10/complete", "cr_metadata_fetched_status", "failed",
            "cr_metadata_fetched_error", "Crossref missing",
            "cr_metadata_fetched_date", timestamp,
        )
        client = Mock()
        client.fetch_many.return_value = ({
            "10/complete": {"authors": [{"name": "Alice"}], "published": "2026-09-19", "abstract": "Full abstract"},
            "10/incomplete": {"authors": [{"name": "Bob"}]},
        }, {"10/missing": OpenAlexNotFoundError("not found"),
            "10/failed": requests.ConnectionError("offline")})
        monkeypatch.setattr(phase_b, "OpenAlexClient", lambda **_kwargs: client)
        monkeypatch.setattr(phase_b.CFG, "OPENALEX_ENABLED", True)
        caplog.set_level(logging.INFO)
        phase_b._fetch_openalex_fallbacks(db, [
            (f"10/{name}", timestamp)
            for name in ("complete", "incomplete", "missing", "failed")
        ])
        assert db.get_metadata_gaps("10/complete") == []
        assert db.get_metadata_gaps("10/incomplete") == ["published", "abstract"]
        assert "1 complete, 1 incomplete, 1 not found, 1 failed" in caplog.text
        assert "missing fields: published, abstract" in caplog.text
        assert db.conn.execute(
            "SELECT cr_metadata_fetched_status FROM papers WHERE doi='10/complete'"
        ).fetchone()[0] == "failed"
        client.close.assert_called_once()


@pytest.mark.parametrize("recover", [True, False])
def test_mismatch_retry_is_bounded_and_diagnosed(recover, caplog):
    """Never return a mismatched work, including after exhausting retries."""
    from unittest.mock import Mock

    wrong = _Response({"doi": "https://doi.org/10/test-other", "id": "W2"})
    right = _Response({"doi": "https://doi.org/10/TEST", "id": "W1"})
    session = Mock(headers={})
    session.get.side_effect = [wrong, right if recover else wrong]
    with OpenAlexClient(
        session=session, max_retries=2, backoff_max_seconds=0,
        requests_per_second=1000,
    ) as client:
        if recover:
            assert client.fetch_by_doi("10/test").openalex_id == "W1"
        else:
            with pytest.raises(ValueError, match="attempt=2/2"):
                client.fetch_by_doi("10/test")
        assert client.request_count == 2
    assert "observed='10/test-other' work='W2' http=200" in caplog.text


def test_phase_b_retries_only_older_mismatches_without_crossref(tmp_path, monkeypatch):
    """A retry is independent of today's Crossref discovery queue."""
    from datetime import datetime
    from unittest.mock import Mock

    from pipeline import phase_b

    monkeypatch.setattr(phase_b.CFG, "SKIP_PHASE_B", False)
    monkeypatch.setattr(phase_b.CFG, "OPENALEX_ENABLED", True)
    fallback = Mock()
    monkeypatch.setattr(phase_b, "_fetch_openalex_fallbacks", fallback)
    with DatabaseClient(tmp_path / "papers.db") as database:
        database.init_db_papers()
        database.conn.executemany(
            """INSERT INTO papers (doi, cr_metadata_fetched_status,
               openalex_metadata_fetched_status, openalex_metadata_fetched_error,
               openalex_metadata_fetched_date)
               VALUES (?, 'success', 'failed', 'OpenAlex returned a different DOI', ?)""",
            [("10/old", "2001-01-01"), ("10/recent", str(datetime.now()))],
        )
        phase_b.phase_b_crossref(database)
        assert [doi for doi, _ in fallback.call_args.args[1]] == ["10/old"]


def test_bad_location_does_not_overwrite_other_fallbacks(tmp_path, monkeypatch):
    """Keep successful merges before and after a malformed OpenAlex record."""
    from unittest.mock import Mock

    from pipeline import phase_b

    client = Mock()
    client.fetch_many.return_value = ({
        "10/first": {"abstract": "first"},
        "10/bad": {
            "abstract": "reject",
            "locations": [{"url": "https://example.org/bad.pdf", "priority": "bad"}],
        },
        "10/last": {"abstract": "last"},
    }, {})
    monkeypatch.setattr(phase_b, "OpenAlexClient", lambda **kwargs: client)
    monkeypatch.setattr(phase_b.CFG, "OPENALEX_ENABLED", True)
    tasks = [(doi, "now") for doi in ("10/first", "10/bad", "10/last")]
    with DatabaseClient(tmp_path / "batch.db") as database:
        database.init_db_papers()
        for doi, _ in tasks:
            database.insert_rss_basicinfo(doi, "RSS", "url", "J", "aps", "2026")
        phase_b._fetch_openalex_fallbacks(database, tasks)
        rows = database.conn.execute(
            "SELECT doi, openalex_metadata_fetched_status, abstract FROM papers ORDER BY id"
        )
        assert [tuple(row) for row in rows] == [
            ("10/first", "success", "first"),
            ("10/bad", "failed", None),
            ("10/last", "success", "last"),
        ]
    client.close.assert_called_once()
