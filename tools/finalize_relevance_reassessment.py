#!/usr/bin/env python3
"""Process a reassessment cohort and refresh existing reports by original DOI membership."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import json
import logging
from pathlib import Path
import shutil
import sqlite3
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from config import AUTO_REPORT_DIR, CFG, DB_PATH, load_keywords  # noqa: E402
from db.database import (  # noqa: E402
    DatabaseClient,
    EFFECTIVE_RELEVANCE_CATEGORY_SQL,
    LATEST_RELEVANCE_REVIEW_CTE,
)
from pipeline.phase_e2 import phase_e2_mineru  # noqa: E402
from pipeline.phase_e3 import phase_e3_fulltext_relevance  # noqa: E402
from pipeline.phase_f import phase_f_llm_summary  # noqa: E402
from processors.paper_report_generator import generate_report  # noqa: E402
from processors.public_report import write_public_report  # noqa: E402
from processors.report_explainer import write_explained_html  # noqa: E402
from processors.report_presentation import build_report_presentation  # noqa: E402
from processors.report_snapshot import build_report_papers  # noqa: E402
from tools.preview_report import _atomic_write, _fetch_papers  # noqa: E402


class CohortDatabase:
    """Restrict pipeline reads to a frozen reassessment cohort.

    Parameters
    ----------
    database : DatabaseClient
        Existing pipeline database connection.
    dois : set[str]
        Only these papers may enter the downstream processing queues.
    """

    def __init__(self, database, dois):
        self.database = database
        self.dois = set(dois)

    def __getattr__(self, name):
        return getattr(self.database, name)

    def _filter(self, rows, limit=0):
        selected = [row for row in rows if row["doi"] in self.dois]
        return selected[:limit] if limit else selected

    def get_relevance_screen_candidates(self, limit=0, **kwargs):
        """Return cohort full-text candidates, applying limits after filtering.

        Parameters
        ----------
        limit : int
            Maximum cohort rows, zero for all.
        **kwargs : dict
            Existing pipeline candidate filters.

        Returns
        -------
        list
            Eligible cohort rows.
        """
        return self._filter(
            self.database.get_relevance_screen_candidates(
                limit=0,
                **kwargs,
            ),
            limit,
        )

    def get_pending_summary_papers(self, limit=0, adjacent_since="", *, lightweight=False):
        """Return eligible summaries within the historical cohort.

        Parameters
        ----------
        limit : int
            Maximum cohort rows, zero for all.
        adjacent_since : str, optional
            Live reporting cutoff. Historical reassessment summarizes A/B only.
        lightweight : bool, optional
            Load only scheduling fields.

        Returns
        -------
        list
            Pending cohort summaries, preserving database ordering.
        """
        return self._filter(
            self.database.get_pending_summary_papers(limit=0, lightweight=lightweight), limit
        )

    def get_pendings(self, status_field, *, lightweight=False):
        """Filter a legacy pipeline queue to the cohort.

        Parameters
        ----------
        status_field : str
            Pipeline status column.
        lightweight : bool, optional
            Load only scheduling fields.

        Returns
        -------
        list
            Pending cohort rows.
        """
        return self._filter(self.database.get_pendings(status_field, lightweight=lightweight))


def refresh_reports(database, dois, backup_dir, report_dirs=None):
    """Refresh affected reports without adding papers or changing report dates.

    Parameters
    ----------
    database : DatabaseClient
        Database with the latest effective classifications.
    dois : set[str]
        Reassessed DOI identifiers.
    backup_dir : Path
        Persistent directory for original report artifacts.
    report_dirs : list[Path], optional
        Public source directories; private user reports are excluded.

    Returns
    -------
    dict
        Updated/deferred report names and repaired historical memberships.
    """
    directories = report_dirs or [
        AUTO_REPORT_DIR,
        AUTO_REPORT_DIR.parent / "legacy",
    ]
    eligible = {
        row["doi"]: row
        for row in _fetch_papers(
            database,
            "all",
            datetime.now(),
            include_adjacent_before_cutoff=True,
        )
    }
    scope = load_keywords().get("scope_definition")
    result = {"updated": [], "deferred": [], "ownership_restored": []}
    for directory in directories:
        for path in sorted(directory.glob("*.public.json")):
            old = json.loads(path.read_text())
            members = [paper["doi"] for paper in old["content"]["papers"]]
            if not dois.intersection(members):
                continue
            # Historical reconstructions sometimes left report_date NULL.
            # Restore the original membership before newly promoted B papers
            # can accidentally be selected again by the weekly pipeline.
            with database.conn:
                for doi in dois.intersection(members):
                    changed = database.conn.execute(
                        "UPDATE papers SET report_date=?, report_status='reported' "
                        "WHERE doi=? AND report_date IS NULL",
                        (old["publishedAt"], doi),
                    ).rowcount
                    if changed == 1:
                        result["ownership_restored"].append(doi)
            missing = set(members) - eligible.keys()
            # A new A/B result must not disappear from its original report
            # just because its new summary is still in progress.
            deferred = False
            for doi in missing:
                paper = database.conn.execute(
                    f"""{LATEST_RELEVANCE_REVIEW_CTE}
                    SELECT p.llm_relevance_status,
                           {EFFECTIVE_RELEVANCE_CATEGORY_SQL}
                    FROM papers p LEFT JOIN latest_relevance_review
                      ON latest_relevance_review.doi = p.doi WHERE p.doi=?""",
                    (doi,),
                ).fetchone()
                if (
                    paper is None
                    or paper[0] != "success"
                    or paper[1] in {"A", "B"}
                ):
                    deferred = True
            if deferred:
                result["deferred"].append(str(path))
                continue
            papers = build_report_papers(
                [eligible[doi] for doi in members if doi in eligible]
            )
            if not papers:
                result["deferred"].append(str(path))
                continue
            markdown_path = path.with_name(
                path.name.replace(".public.json", ".md")
            )
            explained = markdown_path.with_name(
                markdown_path.stem + "_explained.html"
            )
            backup = backup_dir / directory.name
            backup.mkdir(parents=True, exist_ok=True)
            for artifact in (path, markdown_path, explained):
                if artifact.exists() and not (backup / artifact.name).exists():
                    shutil.copy2(artifact, backup / artifact.name)
            presentation = build_report_presentation(scope, papers)
            date_key = old["publishedAt"][:10].replace("-", "")
            write_public_report(
                path,
                papers,
                date_key,
                scope_definition=scope,
                presentation=presentation,
                report_identifier=old["id"],
                scope=old.get("scope"),
            )
            _atomic_write(
                markdown_path,
                generate_report(
                    papers,
                    format="markdown",
                    toc=True,
                    scope_definition=scope,
                    presentation=presentation,
                ),
            )
            if explained.exists():
                write_explained_html(database, explained)
            result["updated"].append(str(path))
    return result


def main():
    """Run explicit follow-up actions; default to a read-only cohort summary.

    Returns
    -------
    None
        Prints classification and downstream queue counts as JSON.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--process-ready", action="store_true")
    parser.add_argument(
        "--download",
        action="store_true",
        help="Run E2 within existing download quotas",
    )
    parser.add_argument("--refresh-reports", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    with sqlite3.connect(
        f"file:{args.journal.resolve()}?mode=ro", uri=True
    ) as journal:
        metadata = dict(journal.execute("SELECT key,value FROM metadata"))
        db_path = Path(metadata.get("db", str(DB_PATH)))
        cohort = list(
            journal.execute(
                "SELECT doi,old_json,selection FROM items WHERE state='applied'"
            )
        )
    dois = {row[0] for row in cohort}
    with DatabaseClient(db_path) as database:
        scoped = CohortDatabase(database, dois)
        if args.download:
            phase_e2_mineru(scoped)
        if args.process_ready or args.download:
            phase_e3_fulltext_relevance(scoped)
            with database.conn:
                database.conn.executemany(
                    "UPDATE papers SET llm_summary_status='pending', llm_summary_error=NULL "
                    "WHERE doi=? AND llm_summary_status='failed'",
                    [(doi,) for doi in dois],
                )
            phase_f_llm_summary(scoped)
        counts = Counter()
        transitions = Counter()
        ready_dois = {
            paper["doi"]
            for paper in database.get_papers_for_report(
                adjacent_since=CFG.REPORT_ADJACENT_OBSERVATION_SINCE,
            )
        }
        for doi, old_json, _selection in cohort:
            paper = database.conn.execute(
                "SELECT * FROM papers WHERE doi=?", (doi,)
            ).fetchone()
            if not paper:
                continue
            category = paper["llm_relevance_category"]
            stage = (
                "final"
                if paper["llm_relevance_status"] == "success"
                else "screen"
            )
            category = (
                category or paper["relevance_screen_category"] or "unknown"
            )
            counts[f"{stage}_{category}"] += 1
            old = json.loads(old_json)
            transitions[
                f"{old['llm_relevance_category']}->{stage}:{category}"
            ] += 1
            if stage == "screen":
                counts["awaiting_fulltext"] += 1
            elif (
                category in {"A", "B"}
                and paper["llm_summary_status"] != "success"
            ):
                counts["awaiting_summary"] += 1
            elif category in {"A", "B", "C"}:
                if paper["report_date"]:
                    counts["already_reported"] += 1
                elif doi in ready_dois:
                    counts["ready_for_next_report"] += 1
                else:
                    counts["outside_report_cutoff"] += 1
        print(
            json.dumps(
                {"counts": counts, "transitions": transitions},
                ensure_ascii=False,
            ),
            flush=True,
        )
        if args.refresh_reports:
            print(
                json.dumps(
                    refresh_reports(
                        database, dois, args.journal.parent / "report_backups"
                    ),
                    ensure_ascii=False,
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
