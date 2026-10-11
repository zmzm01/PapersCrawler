#!/usr/bin/env python3
"""Preview, checkpoint and apply recent relevance reassessment without resets."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import hashlib
import json
import logging
from pathlib import Path
import random
import re
import sqlite3
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from common import LLMCircuitBreaker  # noqa: E402
from config import CFG, DATA_DIR, DB_PATH, load_keywords  # noqa: E402
from keyword_catalog import flatten_catalog_terms  # noqa: E402
from pipeline.phase_e3 import (  # noqa: E402
    _call_with_transition_review,
    build_relevance_evidence,
)
from processors.paper_relevance import PaperRelevanceChecker  # noqa: E402

POLICY_VERSION = "2026-09-27-task-bounded-v2"
CANDIDATE = re.compile(
    r"\b(?:laser\w*|plasma\w*|fusion|tokamak\w*|stellarator\w*|"
    r"beam\w*|accelerat\w*|wakefield\w*|pulsed[ -]power|pinch\w*|"
    r"scintillat\w*|dosimetr\w*|spectromet\w*|tomograph\w*|"
    r"interferomet\w*|wavefront\w*|ultrafast|femtosecond|picosecond|"
    r"radiation detector\w*|particle detector\w*|electro[ -]optic\w*)\b"
    r"|激光|等离子体|聚变|束流|脉冲功率|探测器|波前",
    re.IGNORECASE,
)
OLD_EXCLUSION = re.compile(
    r"纯激光物理|非激光脉冲功率|General laser physics|Non-laser pulsed-power",
    re.IGNORECASE,
)
RELEVANCE_PREFIXES = ("llm_relevance_", "relevance_screen_")


def select_candidates(rows, sample_size=100, seed=20260921):
    """Select all C, topical D and a reproducible sample of remaining D.

    Parameters
    ----------
    rows : iterable of dict
        Unreviewed C/D paper records within the requested date window.
    sample_size : int
        Maximum number of otherwise unselected D records to audit.
    seed : int
        Stable sampling seed.

    Returns
    -------
    list of tuple
        Paper and selection reason, ordered by DOI for reproducibility.
    """
    selected, remaining = [], []
    for paper in sorted(rows, key=lambda row: row["doi"]):
        text = f"{paper.get('title') or ''}\n{paper.get('abstract') or ''}"
        if paper["llm_relevance_category"] == "C":
            selected.append((paper, "all-C"))
        elif CANDIDATE.search(text) or OLD_EXCLUSION.search(
            paper.get("llm_relevance_reason") or ""
        ):
            selected.append((paper, "candidate-D"))
        else:
            remaining.append(paper)
    selected.extend(
        (paper, "audit-D")
        for paper in random.Random(seed).sample(
            remaining,
            min(sample_size, len(remaining)),
        )
    )
    return sorted(selected, key=lambda item: item[0]["doi"])


def _read_fulltext(paper):
    text = paper.get("mineru_fulltext") or ""
    if not text.strip() and paper.get("mineru_output_dir"):
        path = DATA_DIR / paper["mineru_output_dir"] / "full.md"
        if path.is_file():
            text = path.read_text(encoding="utf-8")
    return text


def _fingerprint(paper):
    relevant = {
        key: value
        for key, value in paper.items()
        if key.startswith(RELEVANCE_PREFIXES)
        or key in {"title", "abstract", "mineru_fulltext", "mineru_output_dir"}
    }
    return hashlib.sha256(
        json.dumps(
            relevant,
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


def _validated_result(response, known_keys):
    result = json.loads(response)
    if result.get("PredictedCategory") not in {"A", "B", "C", "D"}:
        raise ValueError("Invalid relevance category")
    if result.get("Confidence") not in {"high", "medium", "low"}:
        raise ValueError("Invalid relevance confidence")
    if not isinstance(result.get("Notes"), str) or not result["Notes"].strip():
        raise ValueError("Missing relevance evidence")
    fields = result.get("MatchedSubfields")
    if not isinstance(fields, list) or any(
        field not in known_keys for field in fields
    ):
        raise ValueError("Invalid relevance subfields")
    result["MatchedSubfields"] = (
        fields[:2] if result["PredictedCategory"] in {"A", "B"} else []
    )
    return result


def _judge(paper, checker, keywords, breaker):
    known = set(keywords["scope_definition"])
    prompt = checker.build_default_prompt(
        paper["title"] or "",
        paper["abstract"] or "",
        doi=paper["doi"],
    )
    screen = _validated_result(
        checker.call_deepseek_api(
            prompt,
            CFG.LLM_API_CONFIG_DICT_RELE,
            breaker,
        ),
        known,
    )
    result = {
        "screen": screen,
        "final": None,
        "basis": None,
        "review_model": None,
        "pre_review_category": None,
    }
    fulltext = _read_fulltext(paper)
    if fulltext.strip():
        prompt = checker.build_fulltext_prompt(
            paper["title"] or "",
            paper["abstract"] or "",
            build_relevance_evidence(
                fulltext,
                CFG.FULLTEXT_RELEVANCE_MAX_CHARS,
                flatten_catalog_terms(keywords),
            ),
            doi=paper["doi"],
        )
        response, reviewer, initial = _call_with_transition_review(
            checker,
            prompt,
            {"relevance_screen_category": screen["PredictedCategory"]},
            breaker,
        )
        result.update(
            final=_validated_result(response, known),
            basis="fulltext",
            review_model=reviewer,
            pre_review_category=initial,
        )
    elif screen["PredictedCategory"] == "D" and screen["Confidence"] != "low":
        result.update(final=screen, basis="abstract_clear_reject")
    return result


def _apply_result(connection, paper, result):
    """Apply one validated result atomically, unless evidence/review changed."""
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT * FROM papers WHERE doi = ?",
            (paper["doi"],),
        ).fetchone()
        reviewed = connection.execute(
            "SELECT 1 FROM relevance_reviews WHERE doi = ? LIMIT 1",
            (paper["doi"],),
        ).fetchone()
        if (
            reviewed
            or current is None
            or _fingerprint(dict(current)) != _fingerprint(paper)
        ):
            return "conflict"
        timestamp = result.get("applied_at") or str(datetime.now())
        values = {}
        for prefix, decision in (
            ("relevance_screen", result["screen"]),
            ("llm_relevance", result["final"]),
        ):
            values.update(
                {
                    f"{prefix}_category": decision["PredictedCategory"]
                    if decision
                    else None,
                    f"{prefix}_subfields": json.dumps(
                        decision["MatchedSubfields"]
                    )
                    if decision
                    else None,
                    f"{prefix}_confidence": decision["Confidence"]
                    if decision
                    else None,
                    f"{prefix}_reason": decision["Notes"]
                    if decision
                    else None,
                    f"{prefix}_status": "success" if decision else "pending",
                    f"{prefix}_error": None,
                    f"{prefix}_date": timestamp if decision else None,
                }
            )
        values.update(
            {
                "relevance_screen_model": CFG.LLM_API_CONFIG_DICT_RELE.get(
                    "model"
                ),
                "relevance_screen_is_backfill": 0,
                "llm_relevance_basis": result["basis"],
                "llm_relevance_model": (
                    CFG.LLM_API_CONFIG_DICT_FULLTEXT
                    if result["basis"] == "fulltext"
                    else CFG.LLM_API_CONFIG_DICT_RELE
                ).get("model")
                if result["final"]
                else None,
                "llm_relevance_review_model": result["review_model"],
                "llm_relevance_pre_review_category": result[
                    "pre_review_category"
                ],
            }
        )
        connection.execute(
            "UPDATE papers SET "
            + ", ".join(f"{key} = ?" for key in values)
            + " WHERE doi = ?",
            (*values.values(), paper["doi"]),
        )
    return "applied"


def _open_journal(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    journal = sqlite3.connect(path)
    journal.execute(
        "CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)"
    )
    journal.execute("""CREATE TABLE IF NOT EXISTS items (
        doi TEXT PRIMARY KEY, selection TEXT, old_json TEXT, fingerprint TEXT,
        result_json TEXT, state TEXT DEFAULT 'pending', error TEXT)""")
    journal.commit()
    return journal


def _review_positive_audits(connection, journal, checker, keywords):
    """Independently check apparent sampling misses before expanding the cohort."""
    for doi, payload in journal.execute(
        "SELECT doi,result_json FROM items WHERE selection='audit-D' AND state='applied'"
    ).fetchall():
        original = json.loads(payload)
        if (
            original.get("audit_original_result")
            or (original["final"] or original["screen"])["PredictedCategory"]
            == "D"
        ):
            continue
        row = connection.execute(
            "SELECT * FROM papers WHERE doi=?", (doi,)
        ).fetchone()
        if row is None or original["final"]:
            continue
        paper = dict(row)
        prompt = checker.build_default_prompt(
            paper["title"], paper["abstract"], doi=doi
        )
        prompt = checker.build_transition_review_prompt(
            prompt, "D", original["screen"]
        )
        prompt += (
            "\nAudit sampling review: first enforce the primary-topic denylist. "
            "A paper whose actual contribution is dark-matter phenomenology "
            "or unrelated materials does not become C solely because it "
            "proposes a detector. Distinguish an actual new neighbouring "
            "topic from keyword overlap. Apply the configured scope."
        )
        screen = _validated_result(
            checker.call_deepseek_api(
                prompt,
                CFG.LLM_API_CONFIG_DICT_RELE_ESCALATION,
            ),
            set(keywords["scope_definition"]),
        )
        rejected = (
            screen["PredictedCategory"] == "D"
            and screen["Confidence"] != "low"
        )
        result = {
            "screen": screen,
            "final": screen if rejected else None,
            "basis": "abstract_clear_reject" if rejected else None,
            "review_model": CFG.LLM_API_CONFIG_DICT_RELE_ESCALATION.get(
                "model"
            ),
            "pre_review_category": original["screen"]["PredictedCategory"],
            "audit_original_result": original,
            "applied_at": str(datetime.now()),
        }
        with journal:
            journal.execute(
                "UPDATE items SET result_json=?,fingerprint=?,state='ready' WHERE doi=?",
                (
                    json.dumps(result, ensure_ascii=False),
                    _fingerprint(paper),
                    doi,
                ),
            )
        state = _apply_result(connection, paper, result)
        with journal:
            journal.execute(
                "UPDATE items SET state=? WHERE doi=?", (state, doi)
            )
        print(
            json.dumps(
                {
                    "audit_review": doi,
                    "category": screen["PredictedCategory"],
                    "state": state,
                }
            ),
            flush=True,
        )


def main():
    """Run the CLI with read-only preview as the default.

    Returns
    -------
    int
        Zero on success; one when failures or concurrent changes need attention.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--through", type=date.fromisoformat)
    parser.add_argument("--since", type=date.fromisoformat)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument(
        "--judged-window", action="store_true",
        help="Rejudge all categories screened or finalized in the date window",
    )
    parser.add_argument(
        "--review-audit",
        action="store_true",
        help="Independently review positive audit samples only (requires --execute)",
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--extra-dois",
        type=Path,
        help="One DOI per line to expand candidates after auditing",
    )
    args = parser.parse_args()
    if args.review_audit and (not args.execute or not args.journal.exists()):
        parser.error(
            "--review-audit requires --execute and an existing journal"
        )
    saved_metadata = {}
    if args.journal.exists():
        with sqlite3.connect(
            f"file:{args.journal.resolve()}?mode=ro", uri=True
        ) as saved_journal:
            saved_metadata = dict(
                saved_journal.execute("SELECT key,value FROM metadata")
            )
    args.through = args.through or date.fromisoformat(
        saved_metadata.get("through", date.today().isoformat()),
    )
    since = args.since or (
        date.fromisoformat(saved_metadata["since"])
        if saved_metadata
        else args.through - timedelta(days=29)
    )
    if since > args.through or args.workers < 1 or args.limit < 0:
        parser.error("Invalid date range, workers or limit")
    mode = "rw" if args.execute else "ro"
    connection = sqlite3.connect(
        f"file:{args.db.resolve()}?mode={mode}", uri=True
    )
    connection.row_factory = sqlite3.Row
    window_query = """SELECT p.* FROM papers p WHERE
        (substr(replace(llm_relevance_date, '-', ''), 1, 8) BETWEEN ? AND ?
         OR substr(replace(relevance_screen_date, '-', ''), 1, 8) BETWEEN ? AND ?)
        AND (llm_relevance_category IN ('A', 'B', 'C', 'D')
             OR relevance_screen_category IN ('A', 'B', 'C', 'D'))
        AND NOT EXISTS (SELECT 1 FROM relevance_reviews r WHERE r.doi = p.doi)
        ORDER BY doi"""
    date_parameters = (since.strftime("%Y%m%d"), args.through.strftime("%Y%m%d"))
    rows = [
        dict(row)
        for row in connection.execute(
            window_query if args.judged_window else
            """SELECT p.* FROM papers p WHERE substr(replace(created_date, '-', ''), 1, 8) BETWEEN ? AND ?
        AND llm_relevance_category IN ('C', 'D')
        AND NOT EXISTS (SELECT 1 FROM relevance_reviews r WHERE r.doi = p.doi)
        ORDER BY doi""",
            date_parameters * 2 if args.judged_window else date_parameters,
        )
    ]
    selected = (
        [(paper, "judged-window") for paper in rows]
        if args.judged_window else select_candidates(rows)
    )
    if args.extra_dois:
        extras = set(args.extra_dois.read_text().splitlines())
        selected_ids = {paper["doi"] for paper, _ in selected}
        selected = [
            (paper, "expanded-D" if paper["doi"] in extras else reason)
            for paper, reason in selected
        ]
        selected.extend(
            (paper, "expanded-D")
            for paper in rows
            if paper["doi"] in extras - selected_ids
        )
    counts = {
        reason: sum(label == reason for _, label in selected)
        for reason in sorted({label for _, label in selected})
    }
    if saved_metadata:
        with sqlite3.connect(
            f"file:{args.journal.resolve()}?mode=ro", uri=True
        ) as saved_journal:
            counts = dict(
                saved_journal.execute(
                    "SELECT selection,count(*) FROM items GROUP BY selection"
                )
            )
    print(
        json.dumps(
            {
                "since": str(since),
                "through": str(args.through),
                "selection": counts,
                "total": sum(counts.values()),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if not args.execute:
        connection.close()
        return 0
    logging.basicConfig(level=logging.WARNING)
    keywords = load_keywords()
    checker = PaperRelevanceChecker(keywords)
    policy_hash = hashlib.sha256(
        checker.build_default_prompt("", "").encode()
    ).hexdigest()
    journal = _open_journal(args.journal)
    metadata = {
        "policy": POLICY_VERSION,
        "hash": policy_hash,
        "since": str(since),
        "through": str(args.through),
        "db": str(args.db.resolve()),
    }
    if args.judged_window:
        metadata["selection_mode"] = "judged-window"
    existing = dict(journal.execute("SELECT key, value FROM metadata"))
    if existing and existing != metadata:
        raise ValueError(
            "Journal dates/database/policy differ; use a new journal"
        )
    if args.review_audit:
        _review_positive_audits(connection, journal, checker, keywords)
        journal.close()
        connection.close()
        return 0
    with journal:
        journal.executemany(
            "INSERT OR IGNORE INTO metadata VALUES (?, ?)", metadata.items()
        )
        for paper, reason in selected:
            # Freeze the original cohort across resumes; only explicit audit
            # expansions may add papers once reassessment has begun.
            if existing and reason != "expanded-D":
                continue
            old = {
                key: value
                for key, value in paper.items()
                if key.startswith(RELEVANCE_PREFIXES)
                or key in {"doi", "title", "report_date", "report_status"}
            }
            journal.execute(
                "INSERT OR IGNORE INTO items (doi,selection,old_json,fingerprint) VALUES (?,?,?,?)",
                (
                    paper["doi"],
                    reason,
                    json.dumps(old, ensure_ascii=False),
                    _fingerprint(paper),
                ),
            )
    pending = list(
        journal.execute(
            "SELECT doi, fingerprint, result_json FROM items WHERE state IN ('pending','failed','ready') ORDER BY selection,doi",
        )
    )
    if args.limit:
        pending = pending[: args.limit]
    breaker = LLMCircuitBreaker(CFG.LLM_CIRCUIT_BREAKER_THRESHOLD)
    with ThreadPoolExecutor(
        max_workers=min(args.workers, CFG.LLM_CONCURRENT_MAX)
    ) as executor:
        futures = {}
        for doi, fingerprint, saved in pending:
            row = connection.execute(
                "SELECT * FROM papers WHERE doi=?", (doi,)
            ).fetchone()
            if saved and row is not None:
                previous = json.loads(saved)
                if (
                    previous.get("applied_at")
                    and row["relevance_screen_date"] == previous["applied_at"]
                ):
                    with journal:
                        journal.execute(
                            "UPDATE items SET state='applied' WHERE doi=?",
                            (doi,),
                        )
                    continue
            if row is None or _fingerprint(dict(row)) != fingerprint:
                with journal:
                    journal.execute(
                        "UPDATE items SET state='conflict' WHERE doi=?", (doi,)
                    )
                continue
            paper = dict(row)
            if saved:
                state = _apply_result(connection, paper, json.loads(saved))
                with journal:
                    journal.execute(
                        "UPDATE items SET state=? WHERE doi=?", (state, doi)
                    )
            else:
                futures[
                    executor.submit(_judge, paper, checker, keywords, breaker)
                ] = paper
        for future in as_completed(futures):
            paper = futures[future]
            doi = paper["doi"]
            try:
                result = future.result()
                result["applied_at"] = str(datetime.now())
                with journal:
                    journal.execute(
                        "UPDATE items SET result_json=?,state='ready',error=NULL WHERE doi=?",
                        (json.dumps(result, ensure_ascii=False), doi),
                    )
                state = _apply_result(connection, paper, result)
                with journal:
                    journal.execute(
                        "UPDATE items SET state=? WHERE doi=?", (state, doi)
                    )
            except Exception as error:
                with journal:
                    journal.execute(
                        "UPDATE items SET state='failed',error=? WHERE doi=?",
                        (str(error)[:500], doi),
                    )
            print(
                json.dumps(
                    dict(
                        journal.execute(
                            "SELECT state,count(*) FROM items GROUP BY state"
                        )
                    )
                ),
                flush=True,
            )
    states = dict(
        journal.execute("SELECT state,count(*) FROM items GROUP BY state")
    )
    print(
        json.dumps({"states": states, "journal": str(args.journal)}),
        flush=True,
    )
    journal.close()
    connection.close()
    return int(bool(states.get("failed") or states.get("conflict")))


if __name__ == "__main__":
    raise SystemExit(main())
