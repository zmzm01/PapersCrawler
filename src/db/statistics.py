"""Record browser events and query pipeline metrics."""

import json
from datetime import datetime, timedelta
from functools import lru_cache
from importlib import metadata
from zoneinfo import ZoneInfo


@lru_cache(maxsize=8)
def _backend_version(backend):
    if backend not in ("camoufox", "cloakbrowser"):
        return None
    try:
        return metadata.version(backend)
    except metadata.PackageNotFoundError:
        return None


class StatisticsMixin:
    """Record browser events and query pipeline metrics."""

    def record_browser_backend_event(self, phase, publisher, doi, operation,
                                     backend, outcome, failure_kind=None,
                                     error=None, duration_ms=None,
                                     is_fallback=False, fallback_kind=None,
                                     proxy_route=None, retry_index=None,
                                     node_id=None, switch_reason=None, request_count=None,
                                     response=None, delay_range=None):
        """Persist one browser backend attempt for reliability analysis."""
        version = _backend_version(backend)
        self.conn.execute(
            """INSERT INTO browser_backend_events
               (attempted_at, phase, publisher, doi, operation, backend,
                outcome, failure_kind, error, duration_ms, is_fallback,
                fallback_kind, proxy_route, retry_index, node_id, switch_reason, request_count,
                response_json, backend_version, delay_range)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), phase,
             publisher, doi, operation, backend, outcome, failure_kind,
             (error or "")[:500], duration_ms, int(bool(is_fallback)),
             fallback_kind, proxy_route, retry_index, node_id, switch_reason, request_count,
             json.dumps(response, ensure_ascii=False) if response else None, version, delay_range),
        )
        self.conn.commit()

    def get_source_errors(self, *, phase: str = "", doi: str = "", limit: int = 25, offset: int = 0):
        """Return a page of failed C/E2 source attempts, newest first.

        Parameters
        ----------
        phase : str
            Optional phase filter.
        doi : str
            Optional exact DOI, matched case-insensitively.
        limit : int
            Maximum number of rows.
        offset : int
            Number of matching rows to skip.
        """
        filters = ["outcome = 'failed'", "phase IN ('C', 'E2')", "operation <> 'openalex_lookup'"]
        parameters = []
        if phase:
            filters.append("phase = ?")
            parameters.append(phase)
        if doi:
            filters.append("doi = ? COLLATE NOCASE")
            parameters.append(doi)
        return self.conn.execute(
            f"""SELECT id, attempted_at, phase, publisher, doi, operation, backend,
                       proxy_route, failure_kind, duration_ms, request_count, response_json
                FROM browser_backend_events
                WHERE {" AND ".join(filters)}
                ORDER BY attempted_at DESC, id DESC LIMIT ? OFFSET ?""",
            (*parameters, limit, offset),
        ).fetchall()

    def get_browser_backend_summary(self):
        """Return aggregate browser reliability statistics."""
        rows = self.conn.execute(
            """SELECT phase, publisher, backend, operation, fallback_kind,
                      COUNT(*) AS attempts,
                      SUM(CASE WHEN outcome = 'success' THEN 1 ELSE 0 END)
                          AS successes,
                      SUM(is_fallback) AS fallback_attempts,
                      ROUND(AVG(duration_ms), 1) AS average_duration_ms
               FROM browser_backend_events
               GROUP BY phase, publisher, backend, operation, fallback_kind
               ORDER BY phase, publisher, backend, operation, fallback_kind"""
        ).fetchall()
        return [dict(row) for row in rows]

    def record_run_counter(self, group, outcome):
        """Record an invocation-local counter when called by the runner."""
        capture = getattr(self, "_run_history_capture", None)
        if capture is not None:
            capture.count(group, outcome)

    def get_run_metrics(self, run_started_at):
        """Collect status metrics changed during one pipeline run.

        Parameters
        ----------
        run_started_at : datetime or str
            Lower bound for the phase status timestamps. The phase modules
            persist local ``datetime.now()`` strings, so the comparison is
            intentionally made against the same lexically sortable format.

        Returns
        -------
        dict
            Counts for E screening, E3 final relevance, F summaries, a
            bounded list of database error samples from this run, and the
            recent DOI-level failed PDF/MinerU download history.
        """
        started_text = str(run_started_at)

        def collect(status_column, date_column, category_column=None):
            """Collect status and optional category counts for one phase."""
            rows = self.conn.execute(
                f"SELECT COALESCE({status_column}, 'pending') AS status, "
                f"COUNT(*) AS count FROM papers "
                f"WHERE {date_column} >= ? GROUP BY status",
                (started_text,),
            ).fetchall()
            status_counts = {
                "success": 0, "failed": 0, "skipped": 0, "pending": 0,
            }
            for row in rows:
                status_counts[row["status"]] = row["count"]

            category_counts = {category: 0 for category in ("A", "B", "C", "D")}
            if category_column:
                category_rows = self.conn.execute(
                    f"SELECT {category_column} AS category, COUNT(*) AS count "
                    f"FROM papers WHERE {date_column} >= ? "
                    f"AND {status_column} IN ('success', 'skipped') "
                    f"AND {category_column} IN ('A', 'B', 'C', 'D') "
                    f"GROUP BY {category_column}",
                    (started_text,),
                ).fetchall()
                for row in category_rows:
                    category_counts[row["category"]] = row["count"]
            return {
                "status_counts": status_counts,
                "category_counts": category_counts,
            }

        metrics = {
            "relevance_screen": collect(
                "relevance_screen_status", "relevance_screen_date",
                "relevance_screen_category",
            ),
            "final_relevance": collect(
                "llm_relevance_status", "llm_relevance_date",
                "llm_relevance_category",
            ),
            "summary": collect("llm_summary_status", "llm_summary_date"),
        }

        error_columns = [
            ("B", "cr_metadata_fetched_error", "cr_metadata_fetched_date"),
            ("B", "openalex_metadata_fetched_error",
             "openalex_metadata_fetched_date"),
            ("C", "publisher_page_fetched_error", "publisher_page_fetched_date"),
            ("E", "relevance_screen_error", "relevance_screen_date"),
            ("E2", "mineru_parse_error", "mineru_parse_date"),
            ("E3", "llm_relevance_error", "llm_relevance_date"),
            ("F", "llm_summary_error", "llm_summary_date"),
        ]
        error_samples = []
        failure_counts = {}
        for stage, error_column, date_column in error_columns:
            status_column = error_column.removesuffix("_error") + "_status"
            condition = f"{date_column} >= ? AND {status_column} = 'failed'"
            count = self.conn.execute(
                f"SELECT COUNT(*) FROM papers WHERE {condition}",
                (started_text,),
            ).fetchone()[0]
            failure_counts[stage] = failure_counts.get(stage, 0) + count
            rows = self.conn.execute(
                f"SELECT doi, {error_column} AS error FROM papers "
                f"WHERE {condition} ORDER BY {date_column}, doi LIMIT 20",
                (started_text,),
            ).fetchall()
            for row in rows:
                error_samples.append({
                    "stage": stage,
                    "source": status_column.removesuffix("_status"),
                    "doi": row["doi"],
                    "message": row["error"] or "Failed without error details",
                })
        metrics["failure_counts"] = failure_counts
        metrics["error_samples"] = error_samples
        if isinstance(run_started_at, datetime):
            run_date = run_started_at.date()
        else:
            run_date = datetime.fromisoformat(str(run_started_at)[:19]).date()
        metrics["mineru_download_failures"] = self.get_fulltext_download_failures(
            (run_date - timedelta(days=13)).isoformat()
        )
        return metrics

    def get_phase_stats(self):
        """获取每个阶段的论文状态分布和错误文本。

        对每个阶段返回:
            status_counts: dict[str, int] — success/failed/skipped/pending 计数
            error_texts: list[str]       — status 为 failed/skipped 的论文的原始 error 文本

        Returns:
            list[dict]: 每个阶段一个 dict, 包含 label / status_counts / error_texts 字段。
        """
        phase_configs = [
            ("cr_metadata_fetched", "cr_metadata_fetched_status", "cr_metadata_fetched_error"),
            ("publisher_page", "publisher_page_fetched_status", "publisher_page_fetched_error"),
            ("relevance_screen", "relevance_screen_status", "relevance_screen_error"),
            ("mineru_parse", "mineru_parse_status", "mineru_parse_error"),
            ("llm_relevance", "llm_relevance_status", "llm_relevance_error"),
            ("llm_summary", "llm_summary_status", "llm_summary_error"),
            ("report", "report_status", None),
        ]
        results = []
        for label, status_col, error_col in phase_configs:
            # Status counts
            rows = self.conn.execute(
                f"SELECT COALESCE({status_col}, 'pending') AS status, COUNT(*) AS cnt "
                f"FROM papers GROUP BY status"
            ).fetchall()
            counts = {"success": 0, "failed": 0, "skipped": 0, "pending": 0}
            for r in rows:
                status = r["status"]
                if label == "report" and status == "reported":
                    status = "success"
                counts[status] = counts.get(status, 0) + r["cnt"]

            # Error texts for failed/skipped papers. Report status has no
            # dedicated error column, so it contributes an empty list.
            error_texts: list[str] = []
            if error_col:
                err_rows = self.conn.execute(
                    f"SELECT {error_col} FROM papers "
                    f"WHERE {status_col} IN ('failed','skipped') "
                    f"AND {error_col} IS NOT NULL AND {error_col} != ''"
                ).fetchall()
                for r in err_rows:
                    error_texts.append(r[error_col])

            results.append({
                "label": label,
                "status_counts": counts,
                "error_texts": error_texts,
            })
        return results

    def get_publisher_page_stats(self, days: int = 7):
        """获取各出版社页面抓取状态统计，可选时间范围。

        Parameters
        ----------
        days : int or None
            统计最近 N 天内的记录。为 None 时不限时间，统计全部。

        Returns
        -------
        dict[str, dict[str, int]]
            {publisher: {"success": N, "failed": N, "skipped": N, "pending": N}}
        """
        if days is not None:
            cur = self.conn.execute(
                "SELECT publisher, publisher_page_fetched_status, COUNT(*) as cnt "
                "FROM papers "
                "WHERE publisher_page_fetched_date "
                ">= datetime('now', ? || ' days', 'localtime') "
                "GROUP BY publisher, publisher_page_fetched_status",
                (str(-days),),
            )
        else:
            cur = self.conn.execute(
                "SELECT publisher, publisher_page_fetched_status, COUNT(*) as cnt "
                "FROM papers GROUP BY publisher, publisher_page_fetched_status"
            )
        rows = cur.fetchall()
        stats: dict[str, dict[str, int]] = {}
        for row in rows:
            pub = row["publisher"] or "unknown"
            status = row["publisher_page_fetched_status"] or "pending"
            cnt = row["cnt"]
            if pub not in stats:
                stats[pub] = {"success": 0, "failed": 0, "skipped": 0, "pending": 0}
            if status in stats[pub]:
                stats[pub][status] = cnt
        return stats
