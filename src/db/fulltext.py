"""Manage full-text candidates, PDF reservations and MinerU recovery."""

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from .models import DataBaseDOINotExists, PdfDownloadReservation
from .sql import E2_DEFER_SQL, E2_RECOVERY_SQL, E2_SCREEN_ELIGIBLE_SQL


class FulltextMixin:
    """Manage full-text candidates, PDF reservations and MinerU recovery."""

    def add_fulltext_locations(self, doi, locations, source=None):
        """Store deduplicated full-text URL candidates for a paper."""
        with self.conn:
            self._store_fulltext_locations(doi, locations, source)

    def _store_fulltext_locations(self, doi, locations, source):
        """Write candidates within the caller's transaction."""
        now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        for offset, location in enumerate(locations or []):
            if isinstance(location, str):
                location = {"url": location}
            url = location.get("url") or location.get("pdf_url")
            if not url or "content.openalex.org" in url:
                continue
            location_source = location.get("source") or source or "unknown"
            oa_pdf = (
                location_source == "openalex" and location.get("is_oa")
                and location.get("pdf_url") == url
            )
            self.conn.execute(
                """INSERT INTO paper_fulltext_locations
                   (doi, url, source, version, is_oa, openalex_oa_pdf, license,
                    priority, discovered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(doi, url) DO UPDATE SET
                     source = excluded.source,
                     openalex_oa_pdf = 1, is_oa = 1,
                     version = COALESCE(excluded.version, paper_fulltext_locations.version),
                     license = COALESCE(excluded.license, paper_fulltext_locations.license)
                   WHERE excluded.openalex_oa_pdf = 1
                     AND (paper_fulltext_locations.openalex_oa_pdf = 0
                       OR (excluded.version = 'publishedVersion'
                           AND paper_fulltext_locations.version IS NOT 'publishedVersion')
                       OR (paper_fulltext_locations.version IS NULL
                           AND excluded.version IS NOT NULL)
                       OR (excluded.version = 'acceptedVersion'
                           AND paper_fulltext_locations.version = 'submittedVersion'))""",
                (doi.lower(), url, location_source, location.get("version"),
                 int(bool(location.get("is_oa"))), int(bool(oa_pdf)), location.get("license"),
                 int(location.get("priority", offset + {
                     "crossref": 0,
                     "openalex": 20,
                     "publisher": 40,
                 }.get(location_source, 60))), now),
            )

    def get_fulltext_locations(self, doi):
        """Return full-text candidates ordered by resolver priority."""
        rows = self.conn.execute(
            """SELECT url, source, version, is_oa, openalex_oa_pdf, license, priority
               FROM paper_fulltext_locations
               WHERE LOWER(doi) = LOWER(?) ORDER BY priority, id""", (doi,)
        ).fetchall()
        return [dict(row) for row in rows]

    def get_openalex_locations_for_page(self, dois):
        """Return open OpenAlex links for one page in resolver order.

        Parameters
        ----------
        dois : iterable of str
            Paper identifiers from the current page.

        Returns
        -------
        dict
            Candidate lists keyed by each original DOI spelling.
        """
        locations = {doi: [] for doi in dois}
        if not locations:
            return locations
        values = ", ".join("(?)" for doi in locations)
        rows = self.conn.execute(
            f"""WITH requested(doi) AS (VALUES {values})
                SELECT requested.doi, candidate.url, candidate.version
                FROM requested JOIN paper_fulltext_locations AS candidate
                  ON LOWER(candidate.doi) = LOWER(requested.doi)
                WHERE candidate.source = 'openalex' AND candidate.is_oa
                ORDER BY candidate.priority, candidate.id""",
            tuple(locations),
        )
        for row in rows:
            locations[row["doi"]].append(row)
        return locations

    def fulltext_oa_lookup_deferred(self, doi: str) -> bool:
        """Check whether a previous OpenAlex miss is still cached."""
        return self.conn.execute(
            "SELECT 1 FROM fulltext_oa_negative_cache WHERE doi = ? AND retry_at > ?",
            (doi.lower(), time.time()),
        ).fetchone() is not None

    def cache_fulltext_oa_miss(self, doi: str, retry_at: float) -> None:
        """Cache an OpenAlex lookup without an eligible PDF until retry_at."""
        self.conn.execute(
            """INSERT INTO fulltext_oa_negative_cache (doi, retry_at) VALUES (?, ?)
               ON CONFLICT(doi) DO UPDATE SET retry_at = MAX(retry_at, excluded.retry_at)""",
            (doi.lower(), retry_at),
        )
        self.conn.commit()

    @staticmethod
    def _local_date():
        """Return the project-local calendar date (Asia/Shanghai)."""
        return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()

    def claim_fulltext_download(self, doi, publisher, daily_max=3,
                                publisher_daily_max=2):
        """Return whether one daily PDF attempt was atomically reserved."""
        return self.reserve_fulltext_download(
            doi, publisher, daily_max, publisher_daily_max,
        ).status == "reserved"

    def _fulltext_download_availability(
        self, doi, publisher, daily_max, publisher_daily_max, local_date,
    ):
        if self.conn.execute(
            """SELECT 1 FROM fulltext_download_events
               WHERE local_date = ? AND doi = ? LIMIT 1""",
            (local_date, doi),
        ).fetchone():
            return PdfDownloadReservation("already_reserved")
        total, source = self.conn.execute(
            """SELECT COUNT(*), COUNT(CASE WHEN publisher = ? THEN 1 END)
               FROM fulltext_download_events
               WHERE local_date = ? AND status != 'skipped'""",
            (publisher or "__unknown__", local_date),
        ).fetchone()
        if total >= int(daily_max):
            return PdfDownloadReservation("daily_limit", total, int(daily_max))
        if source >= int(publisher_daily_max):
            return PdfDownloadReservation("publisher_limit", source, int(publisher_daily_max))
        return PdfDownloadReservation("available")

    def check_fulltext_download(
        self, doi, publisher, daily_max=3, publisher_daily_max=2,
    ) -> PdfDownloadReservation:
        """Check current download limits without recording a reservation.

        Parameters
        ----------
        doi : str
            DOI to check for an existing daily reservation.
        publisher : str
            Source whose per-publisher limit applies.
        daily_max : int, optional
            Project-wide daily download limit.
        publisher_daily_max : int, optional
            Daily download limit for this source.

        Returns
        -------
        PdfDownloadReservation
            Availability or the reason the attempt must wait.
        """
        return self._fulltext_download_availability(
            doi, publisher, daily_max, publisher_daily_max, self._local_date(),
        )

    def reserve_fulltext_download(
        self, doi, publisher, daily_max=3, publisher_daily_max=2,
    ):
        """Atomically reserve one daily PDF attempt and report the outcome.

        Failed attempts consume the reservation too.  ``BEGIN IMMEDIATE``
        serializes concurrent callers, so repeated/manual runs cannot bypass
        the hard limits.

        Returns
        -------
        PdfDownloadReservation
            Reservation status and the count for any reached limit.
        """
        local_date = self._local_date()
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            availability = self._fulltext_download_availability(
                doi, publisher, daily_max, publisher_daily_max, local_date,
            )
            if availability.status != "available":
                self.conn.rollback()
                return availability
            self.conn.execute(
                """INSERT INTO fulltext_download_events
                   (doi, publisher, local_date, attempted_at, status)
                   VALUES (?, ?, ?, ?, 'reserved')""",
                (doi, publisher or "__unknown__", local_date,
                 datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()),
            )
            self.conn.commit()
            return PdfDownloadReservation("reserved")
        except Exception:
            self.conn.rollback()
            raise

    def finish_fulltext_download(self, doi, status, error=None, details=None):
        """Update the most recent reservation for ``doi``.

        Parameters
        ----------
        details : dict, optional
            Structured transport diagnostics persisted as JSON columns.
        """
        details = details or {}
        import json
        self.conn.execute(
            """UPDATE fulltext_download_events SET status = ?, error = ?,
               location_source = ?, route = ?, requested_url = ?,
               final_url = ?, http_status = ?, content_type = ?,
               failure_kind = ?, details_json = ?
               WHERE id = (SELECT id FROM fulltext_download_events
                           WHERE doi = ? ORDER BY id DESC LIMIT 1)""",
            (status, error, details.get("location_source"), details.get("route"),
             details.get("requested_url"), details.get("final_url"),
             details.get("http_status"), details.get("content_type"),
             details.get("failure_kind"), json.dumps(details, ensure_ascii=False),
             doi),
        )
        if status == "success":
            self.conn.execute(
                "UPDATE papers SET mineru_pdf_manual = 0 WHERE doi = ?", (doi,),
            )
        self.conn.commit()

    def get_fulltext_download_failures(self, since_date=None):
        """Return failed PDF/MinerU attempts grouped by their audit dates.

        Parameters
        ----------
        since_date : str, optional
            Inclusive local date in ``YYYY-MM-DD`` format. If omitted, all
            recorded failed attempts are returned.

        Returns
        -------
        list of dict
            Each item contains ``doi``, ``local_date`` and ``error``.
        """
        where = "WHERE status = 'failed'"
        params = []
        if since_date:
            where += " AND local_date >= ?"
            params.append(str(since_date))
        rows = self.conn.execute(
            "SELECT doi, local_date, error FROM fulltext_download_events "
            f"{where} ORDER BY local_date, doi, id",
            params,
        ).fetchall()
        return [
            {
                "doi": row["doi"],
                "local_date": row["local_date"],
                "error": row["error"] or "",
            }
            for row in rows
        ]

    def _e2_event(self, doi, action, detail=None):
        self.conn.execute(
            """INSERT INTO e2_events(occurred_at, doi, publisher, action, detail)
               SELECT ?, doi, publisher, ?, ? FROM papers WHERE doi=?""",
            (datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), action, detail, doi),
        )

    def record_e2_deferral(self, doi, reason):
        """Save a deferral without changing retry eligibility.

        Parameters
        ----------
        doi : str
            Paper identifier.
        reason : str
            Download reservation or cooldown code.
        """
        cursor = self.conn.execute(
            """UPDATE papers SET mineru_defer_reason = ?
               WHERE doi = ? AND mineru_parse_status = 'pending'
               AND mineru_pdf_manual = 0""",
            (reason, doi),
        )
        if cursor.rowcount:
            self._e2_event(doi, "deferred", reason)
        self.conn.commit()

    def get_e2_failures(self, search: str, page: int, page_size: int):
        """Find deferred downloads and current or retained E2 failures, newest first.

        Parameters
        ----------
        search : str
            Literal substring to match against the title or DOI.
        page : int
            Requested one-based page.
        page_size : int
            Maximum number of rows per page.

        Returns
        -------
        tuple
            Matching rows, total count and the clamped page number.
        """
        condition = E2_RECOVERY_SQL
        parameters = ()
        if search:
            condition += (
                " AND (instr(lower(title), lower(?)) > 0"
                " OR instr(lower(doi), lower(?)) > 0)"
            )
            parameters = (search, search)
        total = self.conn.execute(
            f"SELECT COUNT(*) FROM papers WHERE {condition}", parameters,
        ).fetchone()[0]
        last_page = max(1, (total + page_size - 1) // page_size)
        page = min(max(1, page), last_page)
        papers = self.conn.execute(
            f"""
            SELECT id, doi, title, journal, publisher, page_url, pdf_url,
                   mineru_parse_status, mineru_parse_error, mineru_parse_date,
                   ({E2_DEFER_SQL}) AS defer_reason,
                   ({E2_SCREEN_ELIGIBLE_SQL}) AS eligible
            FROM papers WHERE {condition}
            ORDER BY mineru_parse_date DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (*parameters, page_size, (page - 1) * page_size),
        ).fetchall()
        return papers, total, page

    def reset_mineru_parse(
        self, doi: str, *, recovery_only: bool = False, imported_pdf: bool = False,
    ) -> int:
        """Reset the E2 status and error fields within the caller's transaction.

        Parameters
        ----------
        doi : str
            Stored paper DOI.
        recovery_only : bool, optional
            Require a current or retained E2 failure that passes E2 screening.
        imported_pdf : bool, optional
            Record that the queued PDF was supplied manually.

        Returns
        -------
        int
            Number of updated rows.
        """
        condition = "doi = ?"
        if recovery_only:
            condition += f" AND {E2_RECOVERY_SQL} AND ({E2_SCREEN_ELIGIBLE_SQL})"
        changed = self.conn.execute(
            f"""
            UPDATE papers
            SET mineru_parse_status = 'pending',
                mineru_parse_error = NULL,
                mineru_parse_date = NULL,
                mineru_defer_reason = '',
                mineru_pdf_manual = CASE WHEN ? THEN 1 ELSE mineru_pdf_manual END
            WHERE {condition}
            """,
            (imported_pdf, doi),
        ).rowcount
        if changed and (imported_pdf or recovery_only):
            self._e2_event(doi, "manual" if imported_pdf else "reuse")
        return changed

    def update_mineru_result(self, doi, fulltext, output_dir, status, status_date):
        """
        Phase E2 专用: 存储 MinerU PDF 解析得到的全文 Markdown 文本和输出路径。

        fulltext 来自 MinerU 输出目录下的 full.md 文件内容。
        output_dir 为 MinerU 输出目录的相对路径（如 mineru_output/10_1103_xxx）。
        该文本将在 Phase F (LLM 总结) 中替代标题+摘要作为输入。

        Raises:
            DataBaseDOINotExists: DOI 在数据库中不存在

        Args:
            doi:         论文 DOI
            fulltext:    MinerU 解析出的 Markdown 全文
            output_dir:  MinerU 输出目录相对路径（含 paper.pdf）
            status:      FetchStatus 状态值
            status_date: 处理日期时间字符串
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update MinerU result."
            )
        self.conn.execute(
            """
            UPDATE papers
            SET mineru_fulltext = ?,
                mineru_output_dir = ?,
                mineru_defer_reason = '',
                mineru_parse_status = ?,
                mineru_parse_error = NULL,
                mineru_parse_date = ?
            WHERE doi = ?
            """,
            (fulltext, output_dir, status, status_date, doi),
        )
        self._e2_event(doi, "parsed", status)
        self.conn.commit()

    def update_mineru_error(self, doi, error, status, status_date, detail="processing"):
        """
        Record a failed or skipped E2 operation and its diagnostic category.

        Parameters
        ----------
        doi, error, status, status_date : str
            Target DOI, error message, terminal state and processing timestamp.
        detail : str, optional
            Operation and reason code for recovery history.
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update MinerU error."
            )
        self.conn.execute(
            """
            UPDATE papers
            SET mineru_parse_error = ?,
                mineru_defer_reason = '',
                mineru_parse_status = ?,
                mineru_parse_date = ?
            WHERE doi = ?
            """,
            (error, status, status_date, doi),
        )
        self._e2_event(doi, status, detail)
        self.conn.commit()
