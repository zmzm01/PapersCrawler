"""Cohort isolation and report-membership refresh regression tests."""

import json
import sqlite3
from unittest.mock import MagicMock, patch

from tools.finalize_relevance_reassessment import (
    CohortDatabase,
    refresh_reports,
)


def test_cohort_limits_apply_after_filtering():
    database = MagicMock()
    database.get_pending_summary_papers.return_value = [
        {"doi": "outside"},
        {"doi": "inside"},
        {"doi": "inside-2"},
    ]
    scoped = CohortDatabase(database, {"inside", "inside-2"})
    assert scoped.get_pending_summary_papers(limit=1) == [{"doi": "inside"}]
    database.get_pending_summary_papers.assert_called_once_with(limit=0, lightweight=False)


def test_refresh_preserves_report_id_membership_and_backup(tmp_path):
    reports = tmp_path / "auto"
    reports.mkdir()
    sidecar = reports / "report_20260920.public.json"
    original = {
        "id": "papers-20260920",
        "publishedAt": "2026-09-20T00:00:00Z",
        "scope": {"kind": "automatic"},
        "content": {"papers": [{"doi": "existing"}]},
    }
    sidecar.write_text(json.dumps(original))
    markdown = reports / "report_20260920.md"
    markdown.write_text("original report")
    database = MagicMock()
    with (
        patch(
            "tools.finalize_relevance_reassessment._fetch_papers",
            return_value=[
                {"doi": "existing"},
                {"doi": "new-candidate"},
            ],
        ),
        patch(
            "tools.finalize_relevance_reassessment.build_report_papers",
            side_effect=lambda rows: rows,
        ),
        patch(
            "tools.finalize_relevance_reassessment.build_report_presentation",
            return_value={},
        ),
        patch(
            "tools.finalize_relevance_reassessment.write_public_report"
        ) as write,
        patch(
            "tools.finalize_relevance_reassessment.generate_report",
            return_value="updated",
        ),
    ):
        result = refresh_reports(
            database,
            {"existing", "new-candidate"},
            tmp_path / "backups",
            [reports],
        )
    assert result["updated"] == [str(sidecar)]
    assert write.call_args.args[1] == [{"doi": "existing"}]
    assert write.call_args.kwargs["report_identifier"] == original["id"]
    assert (
        tmp_path / "backups" / "auto" / markdown.name
    ).read_text() == "original report"
    database.mark_papers_reported.assert_not_called()


def test_refresh_defers_promoted_paper_until_summary_ready(tmp_path):
    sidecar = tmp_path / "report_20260920.public.json"
    sidecar.write_text(
        json.dumps(
            {
                "publishedAt": "2026-09-20T00:00:00Z",
                "content": {"papers": [{"doi": "promoted"}]},
            }
        )
    )
    database = MagicMock()
    database.conn.execute.return_value.fetchone.return_value = ("success", "B")
    with patch(
        "tools.finalize_relevance_reassessment._fetch_papers", return_value=[]
    ):
        result = refresh_reports(
            database, {"promoted"}, tmp_path / "backups", [tmp_path]
        )
    assert result == {
        "updated": [],
        "deferred": [str(sidecar)],
        "ownership_restored": [],
    }
    assert not (tmp_path / "backups").exists()


def test_historical_null_membership_is_repaired_only_once(tmp_path):
    sidecar = tmp_path / "report_20260920.public.json"
    sidecar.write_text(
        json.dumps(
            {
                "id": "papers-20260920",
                "publishedAt": "2026-09-20T00:00:00Z",
                "content": {"papers": [{"doi": "existing"}]},
            }
        )
    )
    database = MagicMock()
    database.conn = sqlite3.connect(":memory:")
    database.conn.execute(
        "CREATE TABLE papers (doi TEXT, report_date TEXT, report_status TEXT)"
    )
    database.conn.execute(
        "INSERT INTO papers VALUES ('existing',NULL,'pending')"
    )
    database.conn.commit()
    with (
        patch(
            "tools.finalize_relevance_reassessment._fetch_papers",
            return_value=[{"doi": "existing"}],
        ),
        patch(
            "tools.finalize_relevance_reassessment.build_report_papers",
            side_effect=lambda rows: rows,
        ),
        patch(
            "tools.finalize_relevance_reassessment.build_report_presentation",
            return_value={},
        ),
        patch("tools.finalize_relevance_reassessment.write_public_report"),
        patch(
            "tools.finalize_relevance_reassessment.generate_report",
            return_value="updated",
        ),
    ):
        first = refresh_reports(
            database, {"existing"}, tmp_path / "backups", [tmp_path]
        )
        second = refresh_reports(
            database, {"existing"}, tmp_path / "backups", [tmp_path]
        )
    assert first["ownership_restored"] == ["existing"]
    assert second["ownership_restored"] == []
    assert (
        database.conn.execute("SELECT report_date FROM papers").fetchone()[0]
        == "2026-09-20T00:00:00Z"
    )
    database.conn.close()
