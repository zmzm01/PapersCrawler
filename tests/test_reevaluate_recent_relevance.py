"""Reassessment safety, selection and actual phase composition regressions."""

import json
import sqlite3
from unittest.mock import patch

import pytest

from db.database import DatabaseClient
from tools import reevaluate_recent_relevance as reassess


def _paper(doi, title="Unrelated biology", category="D"):
    return {
        "doi": doi,
        "title": title,
        "abstract": "Evidence",
        "llm_relevance_category": category,
        "llm_relevance_reason": "",
    }


def _decision(category):
    return {
        "PredictedCategory": category,
        "Confidence": "high",
        "MatchedSubfields": [],
        "Notes": "具体贡献和适配条件。",
    }


def test_candidates_include_fusion_lasers_and_do_not_match_generic_old_reasons():
    rows = [
        _paper("c", category="C"),
        _paper("fusion", "Tokamak plasma control"),
        _paper("laser", "High-power ultrafast laser"),
        _paper("bio"),
    ]
    rows[-1]["llm_relevance_reason"] = "与激光等离子体、束流物理无关"
    selected = reassess.select_candidates(rows, sample_size=0)
    assert {paper["doi"] for paper, _ in selected} == {"c", "fusion", "laser"}


def test_audit_sample_is_unique_and_independent_of_input_order():
    rows = [_paper(str(index)) for index in range(150)]
    first = reassess.select_candidates(rows)
    assert first == reassess.select_candidates(reversed(rows))
    assert len(first) == len({paper["doi"] for paper, _ in first}) == 100


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "papers.db"
    with DatabaseClient(path) as client:
        client.init_db_papers()
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("""INSERT INTO papers
        (doi,title,abstract,created_date,llm_relevance_category,
         llm_relevance_status,llm_relevance_basis,mineru_fulltext,
         llm_summary_status,llm_summary_result,report_date)
        VALUES ('test','Test','Abstract','20260921','C','success','fulltext',
                'Preserved full text','success','preserved summary','20260921')""")
    connection.commit()
    yield connection
    connection.close()


def test_apply_preserves_fulltext_summary_and_report_membership(database):
    paper = dict(database.execute("SELECT * FROM papers").fetchone())
    result = {
        "screen": _decision("B"),
        "final": _decision("B"),
        "basis": "fulltext",
        "review_model": None,
        "pre_review_category": None,
    }
    assert reassess._apply_result(database, paper, result) == "applied"
    updated = dict(database.execute("SELECT * FROM papers").fetchone())
    assert updated["llm_relevance_category"] == "B"
    for field in (
        "mineru_fulltext",
        "llm_summary_result",
        "llm_summary_status",
        "report_date",
    ):
        assert updated[field] == paper[field]
    assert reassess._apply_result(database, paper, result) == "conflict"


def test_apply_protects_review_added_during_model_call(database):
    paper = dict(database.execute("SELECT * FROM papers").fetchone())
    database.execute(
        "INSERT INTO relevance_reviews (doi,decision,created_date) VALUES ('test','C','now')"
    )
    database.commit()
    assert reassess._apply_result(database, paper, {}) == "conflict"
    assert (
        database.execute(
            "SELECT llm_relevance_category FROM papers"
        ).fetchone()[0]
        == "C"
    )


def test_new_candidate_without_fulltext_remains_pending(database):
    paper = dict(database.execute("SELECT * FROM papers").fetchone())
    result = {
        "screen": _decision("C"),
        "final": None,
        "basis": None,
        "review_model": None,
        "pre_review_category": None,
    }
    reassess._apply_result(database, paper, result)
    row = database.execute("SELECT * FROM papers").fetchone()
    assert row["llm_relevance_status"] == "pending"
    assert row["llm_relevance_basis"] is None


def test_existing_fulltext_is_used_even_when_screen_rejects():
    checker = reassess.PaperRelevanceChecker(
        {"scope_definition": {"core": {}}}
    )
    paper = _paper("test") | {"mineru_fulltext": "Actual method contribution"}
    with (
        patch.object(
            checker,
            "call_deepseek_api",
            return_value=json.dumps(_decision("D")),
        ),
        patch.object(
            reassess,
            "_call_with_transition_review",
            return_value=(json.dumps(_decision("B")), "review", "C"),
        ),
    ):
        result = reassess._judge(
            paper, checker, {"scope_definition": {"core": {}}}, None
        )
    assert result["basis"] == "fulltext"
    assert result["final"]["PredictedCategory"] == "B"


@pytest.mark.parametrize("category", [None, "", "AB", "E"])
def test_invalid_model_category_never_becomes_silent_rejection(category):
    with pytest.raises(ValueError):
        reassess._validated_result(json.dumps(_decision(category)), set())


def test_cli_preview_is_read_only_and_dates_accept_both_formats(
    database, tmp_path, monkeypatch, capsys
):
    path = database.execute("PRAGMA database_list").fetchone()[2]
    database.execute("""INSERT INTO papers (doi,title,created_date,llm_relevance_category)
                        VALUES ('iso','Fusion','2026-09-20T12:00:00','C'),
                               ('old','Fusion','20260822','C'),
                               ('future','Fusion','20260922','C')""")
    database.commit()
    journal = tmp_path / "preview.sqlite"
    monkeypatch.setattr(
        "sys.argv",
        [
            "reassess",
            "--db",
            path,
            "--journal",
            str(journal),
            "--through",
            "2026-09-21",
        ],
    )
    assert reassess.main() == 0
    assert not journal.exists()
    assert json.loads(capsys.readouterr().out)["total"] == 2
    assert (
        database.execute(
            "SELECT llm_relevance_category FROM papers WHERE doi='test'"
        ).fetchone()[0]
        == "C"
    )


def test_cli_resume_freezes_window_and_does_not_repeat_calls(
    database, tmp_path, monkeypatch
):
    path = database.execute("PRAGMA database_list").fetchone()[2]
    journal = tmp_path / "resume.sqlite"
    args = ["reassess", "--db", path, "--journal", str(journal), "--execute"]
    result = {
        "screen": _decision("B"),
        "final": _decision("B"),
        "basis": "fulltext",
        "review_model": None,
        "pre_review_category": None,
    }
    with patch.object(reassess, "_judge", return_value=result) as judge:
        monkeypatch.setattr("sys.argv", args + ["--through", "2026-09-21"])
        assert reassess.main() == 0
        monkeypatch.setattr("sys.argv", args)
        assert reassess.main() == 0
        assert judge.call_count == 1
    with sqlite3.connect(journal) as log:
        assert (
            log.execute(
                "SELECT value FROM metadata WHERE key='through'"
            ).fetchone()[0]
            == "2026-09-21"
        )
        assert (
            log.execute("SELECT state FROM items").fetchone()[0] == "applied"
        )


def test_judged_window_includes_old_entries_and_all_categories(
    database, tmp_path, monkeypatch, capsys
):
    """Use either judgment date, skip human reviews and outside dates."""
    database.execute("DELETE FROM papers")
    for doi, category, final_date, screen_date in [
        ("a", "A", "20260921", None),
        ("b", "B", "2026-09-27 12:00:00", None),
        ("pending", None, None, "20260923"),
        ("old", "C", "20260920", None),
        ("human", "D", "20260922", None),
    ]:
        database.execute(
            "INSERT INTO papers (doi,created_date,llm_relevance_category,"
            "llm_relevance_date,relevance_screen_category,relevance_screen_date) "
            "VALUES (?, '20260101', ?, ?, 'C', ?)",
            (doi, category, final_date, screen_date),
        )
    database.execute(
        "INSERT INTO relevance_reviews (doi,decision,created_date) "
        "VALUES ('human','D','now')"
    )
    database.commit()
    path = database.execute("PRAGMA database_list").fetchone()[2]
    monkeypatch.setattr("sys.argv", [
        "reassess", "--db", path, "--journal", str(tmp_path / "week.sqlite"),
        "--judged-window", "--since", "2026-09-21", "--through", "2026-09-27",
    ])
    assert reassess.main() == 0
    assert json.loads(capsys.readouterr().out)["selection"] == {"judged-window": 3}
