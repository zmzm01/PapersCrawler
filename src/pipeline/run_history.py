"""Capture and query durable pipeline summaries without scanning log files."""

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path


_PHASE_COLUMNS = {
    "B": ("cr_metadata_fetched", "openalex_metadata_fetched"),
    "C": ("publisher_page_fetched",),
    "E": ("relevance_screen",),
    "E2": ("mineru_parse",),
    "E3": ("llm_relevance",),
    "F": ("llm_summary",),
}
_CLASSIFIED = {"relevance_screen", "llm_relevance"}
_MODES = ("daily", "weekly", "all", "custom")
_MAX_SQLITE_OFFSET = (1 << 63) - 1


def _failure_kind(message):
    """Return a stable category without storing user or provider error text."""
    message = (message or "").lower()
    message = re.sub(r"\b(?:status(?: code)?|error code)[:= ]+(\d{3})\b", r"http \1", message)
    if re.match(r"^(401|403|429)\b", message):
        message = "http " + message
    patterns = {
        "doi_mismatch": ("returned a different doi", "missing=doi_mismatch"),
        "proxy_connection": ("proxy connection failed", "proxyerror"),
        "navigation_timeout": ("navigation timed out", "articlenavigationtimeout"),
        "fields_unavailable": ("target article fields unavailable",),
        "invalid_pdf": ("invalid pdf", "未返回有效 pdf"),
        "no_eligible_pdf": ("missingpdfcandidate", "no eligible pdf"),
        "missing_authors": ("no authors", "author data missing"),
        "rate_limited": ("http 429", "rate limit", "ratelimited", "too many requests"),
        "bot_block": ("bot block", "captcha", "verification page", "publisherbotblock", "challenge response"),
        "timeout": ("timed out", "timeout"),
        "auth_required": ("http 401", "http 403", "authentication", "access denied", "accessdenied"),
        "missing_data": ("missing", "not found", "no pdf url"),
        "parse_error": ("parseerror", "jsondecodeerror", "validationerror", "invalid json"),
        "connection_error": ("connectionerror", "connection refused", "connection reset"),
        "storage_error": ("no space left", "disk is full", "database is locked"),
        "permission_error": ("permission denied", "permissionerror"),
        "upstream_error": ("http 500", "http 502", "http 503", "http 504"),
    }
    for kind, fragments in patterns.items():
        if any(fragment in message for fragment in fragments):
            return kind
    return "other"


def record_phase_issue(database, phase, operation, error=None):
    """Record a bounded diagnostic separately from final paper counts.

    Parameters
    ----------
    database : DatabaseClient
        Runner database with optional invocation capture.
    phase : str
        Pipeline phase name.
    operation : str
        Static operation name or configured journal identifier.
    error : Exception, optional
        Exception to classify without retaining its message.
    """
    recorder = getattr(type(database), "record_run_counter", None)
    if recorder is None:
        return
    reason = _failure_kind(str(error)) if error is not None else "skipped"
    if reason == "other":
        reason = type(error).__name__
    recorder(database, "issues:" + phase, f"{operation} · {reason}")


class RunHistoryCapture:
    """Observe committed writes on one runner connection using TEMP triggers."""

    def __init__(self, connection):
        self.connection = connection
        self.phase = ""
        self.counters = {}
        connection.create_function("pipeline_phase", 0, lambda: self.phase)
        connection.executescript("""
            CREATE TEMP TABLE run_history_new_papers (
                doi TEXT PRIMARY KEY, source TEXT NOT NULL
            );
            CREATE TEMP TABLE run_history_paper_results (
                stage TEXT NOT NULL, source TEXT NOT NULL, doi TEXT NOT NULL,
                status TEXT, category TEXT, error TEXT,
                PRIMARY KEY(stage, source, doi)
            );
            CREATE TEMP TABLE run_history_browser (
                phase TEXT, publisher TEXT, backend TEXT, operation TEXT,
                route TEXT, outcome TEXT, failure_kind TEXT, duration_ms INTEGER,
                request_count INTEGER
            );
            CREATE TEMP TRIGGER run_history_inserted_paper
            AFTER INSERT ON main.papers WHEN pipeline_phase() IN ('A-RSS', 'A-CR')
            BEGIN
                INSERT OR IGNORE INTO run_history_new_papers
                VALUES (NEW.doi, pipeline_phase());
            END;
            CREATE TEMP TRIGGER run_history_browser_attempt
            AFTER INSERT ON main.browser_backend_events
            WHEN pipeline_phase() = NEW.phase
            BEGIN
                INSERT INTO run_history_browser VALUES
                (NEW.phase, NEW.publisher, NEW.backend, NEW.operation, NEW.proxy_route,
                 NEW.outcome, NEW.failure_kind, NEW.duration_ms, NEW.request_count);
            END;
        """)
        for phase, sources in _PHASE_COLUMNS.items():
            for source in sources:
                category = f"NEW.{source}_category" if source in _CLASSIFIED else "NULL"
                connection.execute(f"""
                    CREATE TEMP TRIGGER run_history_{source}
                    AFTER UPDATE OF {source}_date ON main.papers
                    WHEN pipeline_phase() = '{phase}'
                    BEGIN
                        INSERT OR REPLACE INTO run_history_paper_results VALUES
                        ('{phase}', '{source}', NEW.doi, NEW.{source}_status,
                         {category}, NEW.{source}_error);
                    END
                """)

    def count(self, group, outcome):
        """Record an outcome without a corresponding paper status update."""
        self.counters.setdefault(group, Counter())[outcome] += 1

    def collect(self):
        """Return aggregate history and exact per-phase notification metrics."""
        inserted = dict.fromkeys(("A-RSS", "A-CR"), 0)
        inserted.update(dict(self.connection.execute(
            "SELECT source, COUNT(*) FROM run_history_new_papers GROUP BY source"
        )))
        statuses = {stage: Counter() for stage in _PHASE_COLUMNS}
        failure_kinds = {}
        failure_counts = dict.fromkeys(_PHASE_COLUMNS, 0)
        categories = {stage: dict.fromkeys("ABCD", 0) for stage in ("E", "E3")}
        samples = []
        sample_counts = Counter()
        source_failures = {}
        for stage, source, doi, status, category, error in self.connection.execute(
            "SELECT * FROM run_history_paper_results ORDER BY stage, source, doi"
        ):
            statuses[stage][status or "pending"] += 1
            if status == "failed":
                failure_counts[stage] += 1
                kind = _failure_kind(error)
                failure_kinds.setdefault(stage, Counter())[kind] += 1
                source_failures.setdefault(stage, {}).setdefault(source, Counter())[kind] += 1
                if sample_counts[source] < 20:
                    samples.append({
                        "stage": stage, "source": source, "doi": doi,
                        "message": error or "Failed without error details",
                    })
                    sample_counts[source] += 1
            if stage in categories and category in categories[stage] and status in (
                "success", "skipped",
            ):
                categories[stage][category] += 1
        for group, counts in self.counters.items():
            if group in inserted:
                failure_kinds[group] = counts
                failure_counts[group] = sum(counts.values())
        browser = [dict(row) for row in self.connection.execute("""
            SELECT phase, publisher, backend, operation, route, COUNT(*) AS attempts,
                   SUM(outcome = 'success') AS successes, SUM(outcome = 'failed') AS failures,
                   SUM(COALESCE(duration_ms, 0)) AS total_duration_ms,
                   SUM(request_count) AS source_requests
            FROM run_history_browser
            GROUP BY phase, publisher, backend, operation, route
            ORDER BY phase, publisher, operation, route, backend
        """)]
        history = {
            "discovery": inserted,
            "categories": categories,
            "paper_statuses": statuses,
            "failure_counts": failure_counts,
            "failure_kinds": failure_kinds,
            "source_failures": source_failures,
            "phase_issues": {
                group.removeprefix("issues:"): counts
                for group, counts in self.counters.items() if group.startswith("issues:")
            },
            "pdf_deferrals": self.counters.get("pdf_deferrals", Counter()),
            "pdf_download": self.counters.get("pdf_download", Counter()),
            "browser": browser,
        }
        metrics = {"failure_counts": failure_counts, "error_samples": samples}
        for key, stage in (
            ("relevance_screen", "E"), ("final_relevance", "E3"), ("summary", "F"),
        ):
            metrics[key] = {
                "status_counts": {**dict.fromkeys(("success", "failed", "skipped", "pending"), 0),
                                  **statuses[stage]},
                "category_counts": categories.get(stage, {}),
            }
        return history, metrics


def save_run(connection, result):
    """Finalize an invocation once without persisting exception payloads."""
    phases = [{
        "name": phase.name, "status": phase.status,
        "duration_seconds": phase.duration_seconds,
        "failure_kind": phase.failure_kind,
        "reason": _failure_kind(phase.error) if phase.error else None,
    } for phase in result.phase_results]
    connection.execute(
        """INSERT INTO pipeline_run_history
           (run_id, mode, started_at, finished_at, status, phases_json, metrics_json)
           VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(run_id) DO NOTHING""",
        (result.run_id, result.mode, result.started_at.isoformat(),
         result.finished_at.isoformat(), result.status,
         json.dumps(phases), json.dumps(result.history_metrics)),
    )
    connection.commit()


def list_runs(db_path, *, mode=None, start=None, end=None, limit=50, offset=0):
    """Query paginated invocation summaries by local completion date."""
    if mode and mode not in _MODES:
        raise ValueError("unknown run mode")
    if not 1 <= limit <= 200 or not 0 <= offset <= _MAX_SQLITE_OFFSET:
        raise ValueError("limit must be 1–200 and offset a nonnegative 64-bit integer")
    mode = mode or None
    start = date.fromisoformat(start) if start else None
    end = date.fromisoformat(end) if end else None
    if start and end and start > end:
        raise ValueError("start must be on or before end")
    conditions = []
    parameters = []
    exclusive_end = (end + timedelta(days=1)).isoformat() if end and end < date.max else None
    for field, value in (
        ("mode = ?", mode),
        ("finished_at >= ?", start.isoformat() if start else None),
        ("finished_at < ?", exclusive_end),
    ):
        if value is not None:
            conditions.append(field)
            parameters.append(value)
    if not Path(db_path).is_file():
        return {"runs": [], "has_more": False}
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pipeline_run_history'"
        ).fetchone():
            return {"runs": [], "has_more": False}
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        rows = connection.execute(
            "SELECT * FROM pipeline_run_history" + where
            + " ORDER BY finished_at DESC, run_id DESC LIMIT ? OFFSET ?",
            (*parameters, limit + 1, offset),
        ).fetchall()
    runs = []
    for row in rows[:limit]:
        item = dict(row)
        item["phases"] = json.loads(item.pop("phases_json"))
        item["metrics"] = json.loads(item.pop("metrics_json"))
        runs.append(item)
    return {"runs": runs, "has_more": len(rows) > limit}
