"""Offline regression tests for screening queues and persistent PDF quotas."""

import json
import os
import tempfile
from types import SimpleNamespace

import pytest

from config import CFG
from db.database import DatabaseClient
from pipeline.phase_e import phase_e_llm_relevance
from pipeline.phase_e3 import phase_e3_fulltext_relevance
import pipeline.phase_e2 as phase_e2_module
from processors.paper_relevance import PaperRelevanceChecker


@pytest.fixture
def db():
    """Create an isolated database for quota tests."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    client = DatabaseClient(path)
    client.init_db_papers()
    yield client
    client.close()
    os.unlink(path)


def _paper(db, doi, publisher="aps", pdf_url="https://example.test/a.pdf"):
    db.insert_rss_basicinfo(doi, doi, "https://example.test", "J", publisher, "2026-01-01")
    db.conn.execute("UPDATE papers SET pdf_url = ? WHERE doi = ?", (pdf_url, doi))
    db.conn.commit()


def test_candidate_queue_excludes_medium_d_and_orders_categories(db):
    _paper(db, "10/x/c")
    _paper(db, "10/x/d")
    _paper(db, "10/x/a")
    db.update_relevance_screen("10/x/c", "C", "[]", "high", "", "success", "now")
    db.update_relevance_screen("10/x/d", "D", "[]", "medium", "", "success", "now")
    db.update_relevance_screen("10/x/a", "A", "[]", "high", "", "success", "now")
    candidates = db.get_relevance_screen_candidates()
    assert [row["doi"] for row in candidates] == ["10/x/a", "10/x/c"]


def test_download_quota_persists_failed_attempts_and_publisher_limit(db):
    assert db.claim_fulltext_download("10/x/1", "aps", 3, 2)
    db.finish_fulltext_download("10/x/1", "failed", "timeout")
    assert db.claim_fulltext_download("10/x/2", "aps", 3, 2)
    assert not db.claim_fulltext_download("10/x/3", "aps", 3, 2)
    assert db.claim_fulltext_download("10/x/4", "optica", 3, 2)
    assert not db.claim_fulltext_download("10/x/5", "nature", 3, 2)
    assert db.conn.execute(
        "SELECT COUNT(*) FROM fulltext_download_events"
    ).fetchone()[0] == 3


def test_pdf_reservation_logs_distinct_deferral_reasons(db, monkeypatch, caplog):
    """Log the reason and count from the same transaction that refused the claim."""
    monkeypatch.setattr(CFG, "FULLTEXT_DOWNLOAD_DAILY_MAX", 2)
    monkeypatch.setattr(CFG, "FULLTEXT_DOWNLOAD_PUBLISHER_MAX", 1)
    caplog.set_level("INFO", logger=phase_e2_module.__name__)

    def reserve(doi, publisher):
        return phase_e2_module._reserve_pdf_download(
            db, {"doi": doi, "publisher": publisher},
        )

    assert reserve("10/x/one", "aps")
    assert not reserve("10/x/one", "aps")
    assert not reserve("10/x/two", "aps")
    assert reserve("10/x/three", "optica")
    assert not reserve("10/x/four", "science")
    assert "DOI already reserved today" in caplog.text
    assert "publisher aps daily PDF download count limit reached (1/1" in caplog.text
    assert "overall daily PDF download count limit reached (2/2" in caplog.text


def test_accepted_paper_audit_does_not_consume_quota(db):
    """A post-redirect Accepted Paper remains audited but frees capacity."""
    assert db.claim_fulltext_download("10/x/accepted", "aps", 1, 1)
    db.finish_fulltext_download(
        "10/x/accepted", "skipped", "not_yet_published: Accepted Paper",
        {"failure_kind": "not_yet_published"},
    )

    assert db.claim_fulltext_download("10/x/published", "aps", 1, 1)


def test_failed_download_history_keeps_doi_and_local_date(db):
    """MinerU failure history exposes DOI-level dates for alerting."""
    db.conn.execute(
        "INSERT INTO fulltext_download_events "
        "(doi, publisher, local_date, attempted_at, status, error) "
        "VALUES (?, ?, ?, ?, 'failed', ?)",
        ("10/x/mineru", "aps", "2026-08-17", "2026-08-17T02:00:00", "timeout"),
    )
    db.conn.commit()

    failures = db.get_fulltext_download_failures("2026-08-17")

    assert failures == [{
        "doi": "10/x/mineru",
        "local_date": "2026-08-17",
        "error": "timeout",
    }]


def test_candidate_queue_prioritizes_new_over_backfill(db):
    """New work must consume quota before historical backfill."""
    _paper(db, "10/x/old")
    _paper(db, "10/x/new")
    for doi in ("10/x/old", "10/x/new"):
        db.update_relevance_screen(
            doi, "A", "[]", "high", "", "success", "now",
        )
    db.conn.execute(
        "UPDATE papers SET relevance_screen_is_backfill = 1 WHERE doi = ?",
        ("10/x/old",),
    )
    db.conn.commit()
    candidates = db.get_relevance_screen_candidates()
    assert [row["doi"] for row in candidates] == ["10/x/new", "10/x/old"]


def test_migration_repairs_legacy_snapshot_backfill_flag(db):
    """An early migrated snapshot must not compete with genuinely new work."""
    _paper(db, "10/x/legacy")
    _paper(db, "10/x/fresh")
    db.conn.execute(
        """UPDATE papers SET relevance_screen_status = 'success',
            relevance_screen_category = 'A', relevance_screen_date = 'old',
            llm_relevance_status = 'success', llm_relevance_category = 'A',
            llm_relevance_date = 'old', relevance_screen_is_backfill = 0
            WHERE doi = '10/x/legacy'"""
    )
    db.conn.execute(
        """UPDATE papers SET relevance_screen_status = 'success',
            relevance_screen_category = 'A', relevance_screen_date = 'new',
            llm_relevance_status = 'success', llm_relevance_category = 'A',
            llm_relevance_date = 'old', relevance_screen_is_backfill = 0
            WHERE doi = '10/x/fresh'"""
    )
    db.conn.commit()

    db.migrate_relevance_screen_snapshot()

    flags = dict(db.conn.execute(
        "SELECT doi, relevance_screen_is_backfill FROM papers"
    ).fetchall())
    assert flags["10/x/legacy"] == 1
    assert flags["10/x/fresh"] == 0


def test_migration_reopens_legacy_abstract_fallback(db):
    """Legacy abstract-only decisions must wait for full-text adjudication."""
    _paper(db, "10/x/legacy-fallback")
    db.update_relevance_screen(
        "10/x/legacy-fallback", "B", '["plasma_diagnostics"]', "medium",
        "screen result", "success", "now",
    )
    db.update_llm_relevance(
        "10/x/legacy-fallback", "B", '["plasma_diagnostics"]', "medium",
        "legacy fallback", "success", "now", basis="abstract_fallback",
    )
    db.update_llm_summary(
        "10/x/legacy-fallback", '{"one_sentence":"old"}', "success", "now",
    )

    db.init_db_papers()
    row = db.conn.execute(
        "SELECT * FROM papers WHERE doi = ?", ("10/x/legacy-fallback",),
    ).fetchone()
    assert row["relevance_screen_status"] == "success"
    assert row["relevance_screen_category"] == "B"
    assert row["llm_relevance_status"] == "pending"
    assert row["llm_relevance_basis"] is None
    assert row["llm_summary_status"] == "pending"


def test_download_quota_rejects_duplicate_doi_same_day(db):
    """Repeated/manual runs cannot reserve one paper twice in one day."""
    assert db.claim_fulltext_download("10/x/1", "aps", 3, 2)
    assert not db.claim_fulltext_download("10/x/1", "aps", 3, 2)
    assert db.conn.execute(
        "SELECT COUNT(*) FROM fulltext_download_events"
    ).fetchone()[0] == 1


def test_phase_e_terminal_medium_d_sets_final_result(db, monkeypatch):
    """A medium/high D must not leave final relevance pending forever."""
    _paper(db, "10/x/reject")
    db.conn.execute(
        "UPDATE papers SET abstract = 'Clearly unrelated work' WHERE doi = ?",
        ("10/x/reject",),
    )
    db.conn.commit()
    monkeypatch.setattr(
        PaperRelevanceChecker,
        "call_deepseek_api",
        lambda *args, **kwargs: (
            '{"PredictedCategory":"D","MatchedSubfields":[],'
            '"Confidence":"medium","Notes":"主旨明确属于领域外。"}'
        ),
    )
    phase_e_llm_relevance(db)
    row = db.conn.execute(
        "SELECT * FROM papers WHERE doi = ?", ("10/x/reject",),
    ).fetchone()
    assert row["relevance_screen_category"] == "D"
    assert row["llm_relevance_status"] == "success"
    assert row["llm_relevance_category"] == "D"
    assert row["llm_relevance_basis"] == "abstract_clear_reject"


def test_phase_e_records_screen_model_id(db, monkeypatch):
    """The exact configured model ID must accompany a screening decision."""
    _paper(db, "10/x/model-id")
    db.conn.execute(
        "UPDATE papers SET abstract = 'Laser ion acceleration' WHERE doi = ?",
        ("10/x/model-id",),
    )
    db.conn.commit()
    monkeypatch.setattr(
        PaperRelevanceChecker, "call_deepseek_api",
        lambda *args, **kwargs: (
            '{"PredictedCategory":"A","MatchedSubfields":[],'
            '"Confidence":"high","Notes":"core"}'
        ),
    )
    monkeypatch.setitem(CFG.LLM_API_CONFIG_DICT_RELE, "model", "screen/model")
    phase_e_llm_relevance(db)
    row = db.conn.execute(
        "SELECT * FROM papers WHERE doi = ?", ("10/x/model-id",),
    ).fetchone()
    assert row["relevance_screen_model"] == "screen/model"


def test_phase_e3_waits_for_candidate_pending_download(db):
    """Quota-deferred candidates remain pending instead of falling back."""
    _paper(db, "10/x/wait")
    db.update_relevance_screen(
        "10/x/wait", "A", "[]", "high", "初筛相关", "success", "now",
    )
    phase_e3_fulltext_relevance(db)
    row = db.conn.execute(
        "SELECT * FROM papers WHERE doi = ?", ("10/x/wait",),
    ).fetchone()
    assert row["llm_relevance_status"] == "pending"
    assert row["llm_relevance_basis"] is None


def test_phase_e3_keeps_terminal_parse_failure_pending(db):
    """A failed parse waits for a later MinerU retry or a manually added PDF."""
    _paper(db, "10/x/fallback", pdf_url="")
    db.update_relevance_screen(
        "10/x/fallback", "B", '["plasma_diagnostics"]', "medium",
        "具体仪器映射。", "success", "now",
    )
    db.update_mineru_error(
        "10/x/fallback", "No PDF URL", "skipped", "now",
    )
    phase_e3_fulltext_relevance(db)
    row = db.conn.execute(
        "SELECT * FROM papers WHERE doi = ?", ("10/x/fallback",),
    ).fetchone()
    assert row["llm_relevance_status"] == "pending"
    assert row["llm_relevance_category"] is None
    assert row["llm_relevance_basis"] is None


def test_phase_e3_reviews_c_to_ab_and_records_model_provenance(db, monkeypatch):
    """A configured C-to-A/B transition gets an independent second decision."""
    doi = "10/x/cross-boundary"
    _paper(db, doi)
    db.update_relevance_screen(
        doi, "C", "[]", "high", "screen C", "success", "now",
        model_id="screen/model",
    )
    db.update_mineru_result(
        doi, "# Full text\nLaser apparatus is mentioned.",
        "mineru_output/cross-boundary", "success", "now",
    )
    calls = []

    def fake_call(_checker, prompt, config, _breaker=None):
        calls.append((prompt, config))
        if len(calls) == 1:
            return (
                '{"PredictedCategory":"A","MatchedSubfields":[],'
                '"Confidence":"high","Notes":"primary upgrade"}'
            )
        return (
            '{"PredictedCategory":"C","MatchedSubfields":[],'
            '"Confidence":"high","Notes":"apparatus only"}'
        )

    monkeypatch.setattr(PaperRelevanceChecker, "call_deepseek_api", fake_call)
    monkeypatch.setattr(CFG, "RELEVANCE_ESCALATION_ENABLED", True)
    monkeypatch.setattr(
        CFG, "RELEVANCE_ESCALATION_TRANSITIONS", frozenset({"C->A", "C->B"}),
    )
    monkeypatch.setitem(
        CFG.LLM_API_CONFIG_DICT_FULLTEXT, "model", "fulltext/model",
    )
    monkeypatch.setitem(
        CFG.LLM_API_CONFIG_DICT_RELE_ESCALATION, "model", "review/model",
    )

    phase_e3_fulltext_relevance(db)

    row = db.conn.execute(
        "SELECT * FROM papers WHERE doi = ?", (doi,),
    ).fetchone()
    assert len(calls) == 2
    assert row["llm_relevance_category"] == "C"
    assert row["llm_relevance_model"] == "fulltext/model"
    assert row["llm_relevance_review_model"] == "review/model"
    assert row["llm_relevance_pre_review_category"] == "A"


def test_phase_e2_reuses_imported_pdf_without_pdf_url(db, tmp_path, monkeypatch):
    """A manually imported PDF must bypass the network URL requirement."""
    doi = "10/x/local-pdf"
    _paper(db, doi, pdf_url="")
    db.update_relevance_screen(
        doi, "A", "[]", "high", "screen result", "success", "now",
    )

    mineru_dir = tmp_path / "mineru_output"
    sessions_dir = tmp_path / "sessions"
    safe_doi = doi.replace("/", "_")
    local_pdf = mineru_dir / safe_doi / "paper.pdf"
    local_pdf.parent.mkdir(parents=True)
    local_pdf.write_bytes(b"%PDF-1.7\nlocal test pdf\n%%EOF\n")

    class FakeDownloader:
        """Minimal downloader used to prove no network download is needed."""

        def __init__(self, _session_dir):
            self.page = SimpleNamespace(wait_for_timeout=lambda _delay: None)

        def start_browser(self, _proxy):
            raise AssertionError("local PDF must not start a browser")

        def download_pdf(self, *_args, **_kwargs):
            raise AssertionError("imported PDF should not be downloaded")

        def close(self):
            return None

    class FakeParser:
        """Minimal MinerU parser that writes the expected output file."""

        def __init__(self, _token):
            return None

        def parse_pdf(self, _pdf_path, output_dir):
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "full.md").write_text("# Local full text", encoding="utf-8")
            return output_dir

    monkeypatch.setattr(phase_e2_module, "MINERU_OUTPUT_DIR", mineru_dir)
    monkeypatch.setattr("pipeline.publisher_pdf.BROWSER_SESSION_DIR", sessions_dir)
    monkeypatch.setattr(phase_e2_module, "BasePublisherScraper", FakeDownloader)
    monkeypatch.setattr(phase_e2_module, "MinerUParser", FakeParser)
    monkeypatch.setitem(phase_e2_module.SCRAPER_MAP, "aps", (None, None, None))
    waits = []
    monkeypatch.setattr(phase_e2_module.time, "sleep", waits.append)
    monkeypatch.setattr(phase_e2_module.CFG, "SKIP_PHASE_E2", False)
    monkeypatch.setattr(phase_e2_module.CFG, "MINERU_TOKEN", "test-token")
    monkeypatch.setattr(phase_e2_module.CFG, "FULLTEXT_DOWNLOAD_DELAY_MIN", 0)
    monkeypatch.setattr(phase_e2_module.CFG, "FULLTEXT_DOWNLOAD_DELAY_MAX", 0)

    phase_e2_module.phase_e2_mineru(db)

    row = db.conn.execute(
        "SELECT mineru_parse_status, mineru_output_dir FROM papers WHERE doi = ?",
        (doi,),
    ).fetchone()
    assert row["mineru_parse_status"] == "success"
    assert row["mineru_output_dir"] == f"mineru_output/{safe_doi}"

    assert waits == []
    assert db.conn.execute("SELECT COUNT(*) FROM fulltext_download_events").fetchone()[0] == 0


def test_phase_e2_resolves_landing_candidates_before_pdf_download():
    """Page-aware E2 must not pass article and DOI landing URLs as PDFs."""
    candidates = [
        {"url": "https://www.nature.com/articles/s41467-026-77754-z"},
        {"url": "https://doi.org/10.1038/s41467-026-77754-z"},
    ]

    assert phase_e2_module._select_download_candidates(
        candidates, None,
    ) == []
    assert phase_e2_module._select_download_candidates(
        candidates + [{
            "url": "https://www.nature.com/articles/"
            "s41467-026-77754-z_reference.pdf",
        }],
        None,
    )[-1]["url"].endswith("_reference.pdf")
    assert phase_e2_module._select_download_candidates(
        [{"url": "https://publisher.test/download?id=1"}],
        "https://publisher.test/download?id=1",
    )


def test_phase_e2_parses_nature_page_before_downloading_pdf(monkeypatch, tmp_path):
    """E2 uses Nature's page parser to discover the Article in Press PDF."""
    doi = "10.1038/s41467-026-77754-z"
    page_url = f"https://www.nature.com/articles/{doi.split('/', 1)[1]}"
    pdf_url = f"{page_url}_reference.pdf"
    downloaded = []
    updated_urls = []

    paper = {
        "doi": doi,
        "publisher": "nature",
        "pdf_url": None,
        "page_url": page_url,
    }

    class FakeDB:
        """Minimal database double for a lazy Nature PDF resolution."""

        def get_relevance_screen_candidates(self, **_kwargs):
            return [paper]

        def get_fulltext_locations(self, _doi):
            return [
                {"url": page_url, "source": "crossref", "priority": 0},
                {
                    "url": f"https://doi.org/{doi}",
                    "source": "openalex",
                    "priority": 20,
                },
            ]

        def update_publisher_pdf_url(self, _doi, url):
            updated_urls.append(url)

        def reserve_fulltext_download(self, *_args):
            return SimpleNamespace(status="reserved")

        def finish_fulltext_download(self, *_args, **_kwargs):
            return None

        def update_mineru_result(self, *_args):
            return None

        def update_mineru_error(self, *_args):
            raise AssertionError("Nature page resolution should succeed")

    class FakeDownloader:
        """Publisher scraper double exposing page parsing and PDF download."""

        skip_phase_c_if_crossref_abstract = True
        browser_backend = "camoufox"

        def __init__(self, _directory):
            self.page = SimpleNamespace(
                wait_for_timeout=lambda _delay: None,
            )
            self.fetches = []

        def start_browser(self, _proxy, backend=None):
            self.browser_backend = backend or self.browser_backend

        def fetch_page(self, url, timeout):
            self.fetches.append((url, timeout))

        def parse_page(self):
            return SimpleNamespace(pdf_url=pdf_url, doi=doi)

        def download_pdf(self, url, page_url=None):
            downloaded.append((url, page_url))
            return b"%PDF-1.7\nresolved from Nature page\n%%EOF\n"

        def close(self):
            return None

    class FakeParser:
        """MinerU double that writes a successful parse marker."""

        def __init__(self, _token):
            return None

        def parse_pdf(self, _pdf_path, output_dir):
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "full.md").write_text(
                "# Nature full text", encoding="utf-8",
            )
            return output_dir

    monkeypatch.setattr("pipeline.publisher_pdf.BROWSER_SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(phase_e2_module, "MINERU_OUTPUT_DIR", tmp_path / "mineru")
    monkeypatch.setattr(phase_e2_module, "MinerUParser", FakeParser)
    monkeypatch.setitem(
        phase_e2_module.SCRAPER_MAP,
        "nature",
        (FakeDownloader, tmp_path / "sessions" / "nature", None),
    )
    monkeypatch.setattr(phase_e2_module.CFG, "SKIP_PHASE_E2", False)
    monkeypatch.setattr(phase_e2_module.CFG, "MINERU_TOKEN", "token")
    monkeypatch.setattr(phase_e2_module.CFG, "BROWSER_FALLBACK_ON_TASK_FAILURE", False)
    monkeypatch.setattr(phase_e2_module.CFG, "FULLTEXT_DOWNLOAD_DELAY_MIN", 0)
    monkeypatch.setattr(phase_e2_module.CFG, "FULLTEXT_DOWNLOAD_DELAY_MAX", 0)
    monkeypatch.setattr(phase_e2_module.time, "sleep", lambda _delay: None)

    phase_e2_module.phase_e2_mineru(FakeDB())

    assert updated_urls == [pdf_url]
    assert downloaded == [(pdf_url, None)]


@pytest.mark.parametrize("blocked", [False, True])
def test_phase_e2_uses_known_iop_pdf_without_landing_page_resolution(
    db, tmp_path, monkeypatch, blocked,
):
    """CrossRef's IOP /pdf candidate survives an inaccessible article page."""
    doi = "10.1088/1361-6587/aeb0c9"
    article_url = "https://iopscience.iop.org/article/" + doi
    pdf_url = article_url + "/pdf"
    _paper(db, doi, publisher="iop", pdf_url="")
    db.update_relevance_screen(doi, "A", "[]", "high", "candidate", "success", "now")
    db.add_fulltext_locations(doi, [
        {"url": article_url, "source": "crossref"},
        {"url": pdf_url, "source": "crossref"},
    ])
    downloaded = []
    fetched = []
    discovered_pdf = pdf_url + "?fresh=1"

    class FakeDownloader:
        """Simulate an inaccessible landing page and an independent PDF."""

        skip_phase_c_if_crossref_abstract = True

        def __init__(self, _directory):
            self.page = SimpleNamespace(wait_for_timeout=lambda _delay: None)

        def start_browser(self, _proxy, backend=None):
            self.browser_backend = backend

        def fetch_page(self, *args, **kwargs):
            fetched.append(args[0])

        def parse_page(self):
            return SimpleNamespace(pdf_url=discovered_pdf, doi=doi)

        def download_pdf(self, url, page_url=None):
            downloaded.append(url)
            if blocked:
                raise RuntimeError("Bot block: PDF request returned a verification page")
            return b"%PDF-1.7\nIOP paper\n%%EOF\n"

        def close(self):
            return None

    class FakeParser:
        """Write a parse marker after a verified PDF download."""

        def __init__(self, _token):
            return None

        def parse_pdf(self, _pdf_path, output_dir):
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "full.md").write_text("# IOP paper", encoding="utf-8")
            return output_dir

    monkeypatch.setattr(phase_e2_module, "MINERU_OUTPUT_DIR", tmp_path / "mineru")
    monkeypatch.setattr("pipeline.publisher_pdf.BROWSER_SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(phase_e2_module, "MinerUParser", FakeParser)
    monkeypatch.setitem(phase_e2_module.SCRAPER_MAP, "iop", (FakeDownloader, None, None))
    for key, value in {
        "SKIP_PHASE_E2": False, "MINERU_TOKEN": "test-token",
        "PUBLISHER_SKIP_IF_CROSSREF_ABSTRACT": True,
        "BROWSER_FALLBACK_ON_TASK_FAILURE": False,
        "FULLTEXT_DOWNLOAD_DELAY_MIN": 0, "FULLTEXT_DOWNLOAD_DELAY_MAX": 0,
    }.items():
        monkeypatch.setattr(phase_e2_module.CFG, key, value)

    phase_e2_module.phase_e2_mineru(db)

    assert downloaded == [pdf_url]
    assert fetched == []
    row = db.conn.execute("SELECT * FROM papers WHERE doi = ?", (doi,)).fetchone()
    assert row["mineru_parse_status"] == ("failed" if blocked else "success")
    if blocked:
        assert "Bot block" in row["mineru_parse_error"]
        assert "No PDF URL" not in row["mineru_parse_error"]
    assert db.conn.execute("SELECT COUNT(*) FROM fulltext_download_events").fetchone()[0] == 1


def test_phase_e2_saves_html_snapshot_on_download_failure(monkeypatch, tmp_path):
    """E2 download failures retain the page HTML for later diagnosis."""
    row = {
        "doi": "10/x/html-failure",
        "publisher": "aps",
        "pdf_url": "https://publisher.test/paper.pdf",
        "page_url": "https://publisher.test/article",
    }
    saved = []

    class FakeDB:
        """Minimal database double for one failing E2 paper."""

        def get_relevance_screen_candidates(self, **_kwargs):
            return [row]

        def reserve_fulltext_download(self, *_args):
            return SimpleNamespace(status="reserved")

        def finish_fulltext_download(self, *_args, **_kwargs):
            return None

        def update_mineru_error(self, *_args):
            return None

    class FakeDownloader:
        """Downloader double exposing the diagnostic snapshot hook."""

        browser_backend = "camoufox"

        def __init__(self, _directory):
            self.page = SimpleNamespace(
                wait_for_timeout=lambda _delay: None,
            )

        def start_browser(self, _proxy, backend=None):
            self.browser_backend = backend or self.browser_backend

        def download_pdf(self, *_args, **_kwargs):
            raise RuntimeError("HTML challenge response")

        def _save_error_html(self, url, tag):
            saved.append((url, tag))
            return True

        def close(self):
            return None

    class FakeParser:
        """Parser double that must not receive a failed download."""

        def __init__(self, _token):
            return None

        def parse_pdf(self, *_args, **_kwargs):
            raise AssertionError("failed download must not reach MinerU")

    monkeypatch.setattr("pipeline.publisher_pdf.BROWSER_SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(phase_e2_module, "MINERU_OUTPUT_DIR", tmp_path / "mineru")
    monkeypatch.setattr(phase_e2_module, "MinerUParser", FakeParser)
    monkeypatch.setitem(
        phase_e2_module.SCRAPER_MAP,
        "aps",
        (FakeDownloader, tmp_path / "sessions" / "aps", None),
    )
    monkeypatch.setattr(phase_e2_module.CFG, "SKIP_PHASE_E2", False)
    monkeypatch.setattr(phase_e2_module.CFG, "MINERU_TOKEN", "token")
    monkeypatch.setattr(phase_e2_module.CFG, "BROWSER_FALLBACK_ON_TASK_FAILURE", False)
    monkeypatch.setattr(phase_e2_module.CFG, "FULLTEXT_DOWNLOAD_DELAY_MIN", 0)
    monkeypatch.setattr(phase_e2_module.CFG, "FULLTEXT_DOWNLOAD_DELAY_MAX", 0)
    monkeypatch.setattr(phase_e2_module.time, "sleep", lambda _delay: None)

    phase_e2_module.phase_e2_mineru(FakeDB())

    assert len(saved) == 1
    assert saved[0][0] == "https://publisher.test/paper.pdf"
    assert saved[0][1] == "phaseE2_pdf_download_10/x/html-failure"


@pytest.mark.parametrize(
    "outcome", ["success", "accepted", "fallback_accepted", "failure", "launch_failure"],
)
def test_e2_network_spacing_and_terminal_outcomes(
    db, tmp_path, monkeypatch, caplog, outcome,
):
    """Network work remains paced, with no terminal retry or trailing wait."""
    import logging

    calls = []
    waits = []
    clock = [100.0]
    mineru_dir = tmp_path / "mineru"
    for suffix in ("first", "second", "local"):
        doi = f"10/x/{suffix}"
        _paper(db, doi)
        db.update_relevance_screen(doi, "A", "[]", "high", "", "success", "now")
    local_dir = mineru_dir / "10_x_local"
    local_dir.mkdir(parents=True)
    (local_dir / "paper.pdf").write_bytes(b"%PDF-1.7 local\n%%EOF\n")

    class Downloader:
        """Record transport calls without accessing the network."""

        def __init__(self, _directory):
            pass

        def start_browser(self, _proxy, backend=None):
            self.browser_backend = backend
            calls.append(("launch", backend))
            if outcome == "launch_failure":
                raise RuntimeError("browser unavailable")

        def download_pdf(self, _url, page_url=None):
            calls.append(("download", self.browser_backend))
            if outcome == "accepted" or (
                outcome == "fallback_accepted" and self.browser_backend == "cloakbrowser"
            ):
                self.last_download_diagnostics = {
                    "preflight": {"accepted_signals": ["html_marker"], "pdf_request_sent": False},
                }
                raise RuntimeError("not_yet_published: Accepted Paper has no PDF")
            if outcome == "failure":
                raise RuntimeError("HTTP 403")
            if outcome == "fallback_accepted":
                raise ConnectionError("connection reset")
            return b"%PDF-1.7 downloaded\n%%EOF\n"

        def close(self):
            pass

    class Parser:
        """Write a minimal result and record parser use."""

        def __init__(self, _token):
            pass

        def parse_pdf(self, pdf_path, output_dir):
            calls.append(("parse", pdf_path.parent.name))
            (output_dir / "full.md").write_text("Full text")
            return output_dir

    def sleep(delay):
        waits.append(delay)
        clock[0] += delay

    monkeypatch.setattr(phase_e2_module, "MINERU_OUTPUT_DIR", mineru_dir)
    monkeypatch.setattr("pipeline.publisher_pdf.BROWSER_SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(phase_e2_module, "BasePublisherScraper", Downloader)
    monkeypatch.setattr(phase_e2_module, "MinerUParser", Parser)
    monkeypatch.setitem(phase_e2_module.SCRAPER_MAP, "aps", (None, None, None))
    monkeypatch.setattr(phase_e2_module.time, "sleep", sleep)
    monkeypatch.setattr(phase_e2_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(CFG, "SKIP_PHASE_E2", False)
    monkeypatch.setattr(CFG, "MINERU_TOKEN", "test")
    monkeypatch.setattr(CFG, "BROWSER_PRIMARY_BACKEND", "camoufox")
    monkeypatch.setattr(CFG, "BROWSER_FALLBACK_BACKEND", "cloakbrowser")
    monkeypatch.setattr(CFG, "BROWSER_FALLBACK_ON_TASK_FAILURE", True)
    monkeypatch.setattr(CFG, "FULLTEXT_DOWNLOAD_DELAY_MIN", 10)
    monkeypatch.setattr(CFG, "FULLTEXT_DOWNLOAD_DELAY_MAX", 10)
    if outcome == "accepted":
        monkeypatch.setattr(
            phase_e2_module, "resolve_candidates",
            lambda _db, _paper: [
                {"url": "https://example.test/first.pdf"},
                {"url": "https://example.test/second.pdf"},
            ],
        )
    caplog.set_level(logging.INFO)

    phase_e2_module.phase_e2_mineru(db)

    assert waits == ([] if outcome == "failure" else [10])
    statuses = dict(db.conn.execute("SELECT doi, mineru_parse_status FROM papers"))
    assert statuses["10/x/local"] == "success"
    expected = {"success": "success", "accepted": "skipped",
                "fallback_accepted": "skipped", "failure": "failed",
                "launch_failure": "failed"}[outcome]
    assert statuses["10/x/first"] == expected
    assert statuses["10/x/second"] == ("pending" if outcome == "failure" else expected)
    launches = [entry for entry in calls if entry[0] == "launch"]
    downloads = [entry for entry in calls if entry[0] == "download"]
    assert len(launches) == (1 if outcome in ("success", "accepted", "failure") else 4)
    expected_downloads = 0 if outcome == "launch_failure" else (
        {"failure": 1, "success": 2, "accepted": 2}.get(outcome, 4)
    )
    assert len(downloads) == expected_downloads
    if expected == "skipped":
        assert db.conn.execute("SELECT COUNT(*) FROM papers WHERE article_filter='accepted'").fetchone()[0] == 2
        assert "1 success, 0 failed, 2 skipped, 0 deferred" in caplog.text
        assert not [record for record in caplog.records
                    if record.name in {"pipeline.phase_e2", "pipeline.publisher_pdf"}
                    and record.levelno >= logging.WARNING]
        events = db.conn.execute(
            "SELECT status, details_json FROM fulltext_download_events",
        ).fetchall()
        assert [row[0] for row in events] == ["skipped", "skipped"]
        for row in events:
            details = json.loads(row[1])
            assert details["location_source"] == "publisher"
            assert details["preflight"]["accepted_signals"] == ["html_marker"]
            assert details["preflight"]["pdf_request_sent"] is False
        assert "Phase E2 PDF preflight [10/x/first]" in caplog.text
    elif outcome == "failure":
        assert "PDF download failed" in caplog.text
        assert "MinerU parsing failed" not in caplog.text


def test_e2_uses_verified_oa_during_publisher_cooldown(db, monkeypatch, tmp_path):
    """A repository with explicit OA evidence is independent of publisher cooldown."""
    doi = "10/test/oa"
    published = "https://repository.test/open.pdf"
    accepted = "https://repository.test/accepted.pdf"
    preprint = "https://repository.test/preprint.pdf"
    publisher_url = "https://journals.aps.org/pdf/first"
    _paper(db, doi, publisher="aps", pdf_url=publisher_url)
    db.update_relevance_screen(doi, "A", "[]", "high", "", "success", "now")
    db.add_fulltext_locations(doi, [{"url": published, "source": "crossref", "version": "vor"}])
    for url, version in (
        (preprint, "submittedVersion"), (accepted, "acceptedVersion"),
        (published, "publishedVersion"), (publisher_url, "publishedVersion"),
    ):
        db.add_fulltext_locations(doi, [{
            "url": url, "pdf_url": url, "source": "openalex",
            "is_oa": True, "version": version,
        }])
    phase_e2_module.pause_publisher(db, "aps", 120)
    calls = []

    def fetch(url, _deadline, permit_host, _diagnostics):
        calls.append(url)
        assert permit_host("repository.test")
        assert not permit_host("journals.aps.org")
        return b"%PDF-1.7 OA\n%%EOF\n"

    class Parser:
        def __init__(self, _token):
            pass

        def parse_pdf(self, _pdf_path, output_dir):
            (output_dir / "full.md").write_text("Full text")
            return output_dir

    monkeypatch.setattr(phase_e2_module, "MINERU_OUTPUT_DIR", tmp_path / "mineru")
    monkeypatch.setattr(phase_e2_module, "MinerUParser", Parser)
    monkeypatch.setattr(phase_e2_module, "fetch_open_pdf", fetch)
    monkeypatch.setattr(CFG, "SKIP_PHASE_E2", False)
    monkeypatch.setattr(CFG, "MINERU_TOKEN", "test")

    phase_e2_module.phase_e2_mineru(db)
    assert calls == [published]
    rows = db.conn.execute("SELECT status, details_json FROM fulltext_download_events").fetchall()
    assert len(rows) == 1
    assert rows[0]["status"] == "success"
    assert json.loads(rows[0]["details_json"])["location_version"] == "publishedVersion"
