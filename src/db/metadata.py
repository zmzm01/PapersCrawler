"""Merge Crossref, OpenAlex and publisher metadata."""

import json
import time
from datetime import datetime

from common import clean_extracted_text

from .models import DataBaseDOINotExists, FetchStatus
from .sql import ACCEPTED_RECHECK_SQL

_APS_RECHECK_DUE = f"""
    publisher='aps' AND cr_metadata_fetched_status='success'
    AND mineru_pdf_manual=0 AND aps_vor_url IS NULL
    AND (aps_vor_checked_at IS NULL OR aps_vor_checked_at<=?)
    AND ((article_filter='accepted' AND accepted_until<=?)
         OR ({ACCEPTED_RECHECK_SQL}))
"""


class MetadataMixin:
    """Merge Crossref, OpenAlex and publisher metadata."""

    def due_aps_rechecks(self, limit):
        """Select due APS manuscripts, including those already released by Phase C.

        Parameters
        ----------
        limit : int
            Remaining Crossref request budget.

        Returns
        -------
        list[str]
            DOIs ordered by oldest successful check first.
        """
        now = time.time()
        rows = self.conn.execute(
            f"""SELECT doi FROM papers WHERE {_APS_RECHECK_DUE}
                ORDER BY aps_vor_checked_at, accepted_until, id LIMIT ?""",
            (now - 7 * 86400, now, limit),
        )
        return [row["doi"] for row in rows]

    def record_aps_recheck(self, doi, url):
        """Save a hint without changing publication or download eligibility.

        Parameters
        ----------
        doi : str
            Manuscript identifier.
        url : str or None
            Matching APS version-of-record URL, if present.
        """
        now = time.time()
        with self.conn:
            self.conn.execute(
                f"""UPDATE papers SET aps_vor_checked_at=?, aps_vor_url=?
                    WHERE doi=? AND {_APS_RECHECK_DUE}""",
                (now, url, doi, now - 7 * 86400, now),
            )

    def update_crossref_metadata(self, doi, title, authors_json, published,
                                 abstract="", fulltext_links=None):
        """
        Phase B 专用: 用 CrossRef 返回的元数据更新数据库记录。

        更新字段:
          - title:               可能比 RSS 标题更完整/准确
          - authors_json:        作者列表 (JSON 格式)
          - paperdate_crossref:  CrossRef 返回的出版日期
          - abstract:            CrossRef 返回的摘要（空字符串不覆盖已有值）

        Raises:
            DataBaseDOINotExists: DOI 在数据库中不存在

        Args:
            doi:          论文 DOI
            title:        来自 CrossRef 的标题
            authors_json: 作者列表的 JSON 字符串 (json.dumps(meta.authors))
            published:    CrossRef 返回的出版日期
            abstract:     CrossRef 返回的摘要（可能为空）
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update CrossRef metadata."
            )
        title = clean_extracted_text(title) or ""
        abstract = clean_extracted_text(abstract) or ""
        existing_row = self.conn.execute(
            "SELECT metadata_provenance_json FROM papers "
            "WHERE LOWER(doi) = LOWER(?)", (doi,),
        ).fetchone()
        try:
            provenance = json.loads(
                existing_row["metadata_provenance_json"] or "{}"
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            provenance = {}
        if title:
            provenance["title"] = "crossref"
        if authors_json and authors_json not in ("[]", "null"):
            provenance["authors"] = "crossref"
        if published:
            provenance["published"] = "crossref"
        if abstract:
            provenance["abstract"] = "crossref"
        with self.conn:
            self.conn.execute(
                """
                UPDATE papers
                SET title = CASE WHEN ? != '' THEN ? ELSE title END,
                    authors_json = CASE
                        WHEN ? NOT IN ('', '[]', 'null') THEN ? ELSE authors_json END,
                    paperdate_crossref = CASE
                        WHEN ? != '' THEN ? ELSE paperdate_crossref END,
                    abstract = CASE WHEN ? != '' THEN ? ELSE abstract END,
                    abstract_source = CASE WHEN ? != '' THEN 'crossref'
                        ELSE abstract_source END,
                    metadata_provenance_json = ?
                WHERE doi = ?
                """,
                (title, title, authors_json, authors_json, published, published,
                 abstract, abstract, abstract,
                 json.dumps(provenance, ensure_ascii=False), doi),
            )
            if fulltext_links:
                self._store_fulltext_locations(doi, fulltext_links, "crossref")

    def update_openalex_metadata(self, doi, metadata, status_date,
                                 fulltext_locations=None):
        """Merge OpenAlex metadata into fields missing from Crossref/RSS.

        Parameters
        ----------
        doi : str
            Existing paper DOI.
        metadata : object or dict
            Normalized OpenAlex metadata.
        status_date : str
            Fetch timestamp.
        fulltext_locations : list of dict, optional
            Candidate locations to persist.
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB")
        if isinstance(metadata, dict):
            get_value = metadata.get
        else:
            get_value = lambda key, default=None: getattr(metadata, key, default)
        authors = get_value("authors")
        authors_json = json.dumps(authors, ensure_ascii=False) if authors else None
        abstract = clean_extracted_text(get_value("abstract")) or ""
        existing_row = self.conn.execute(
            "SELECT title, authors_json, journal, paperdate_crossref, abstract, "
            "metadata_provenance_json FROM papers WHERE LOWER(doi) = LOWER(?)",
            (doi,),
        ).fetchone()
        try:
            provenance = json.loads(existing_row["metadata_provenance_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            provenance = {}
        if not existing_row["abstract"] and abstract:
            provenance["abstract"] = "openalex"
        if not existing_row["title"] and get_value("title"):
            provenance["title"] = "openalex"
        if not existing_row["authors_json"] and authors_json:
            provenance["authors"] = "openalex"
        if not existing_row["journal"] and get_value("journal"):
            provenance["journal"] = "openalex"
        if not existing_row["paperdate_crossref"] and get_value("published"):
            provenance["published"] = "openalex"
        if fulltext_locations is None:
            fulltext_locations = get_value("locations")
        with self.conn:
            self.conn.execute(
                """UPDATE papers SET
                    title = CASE WHEN COALESCE(title, '') = '' THEN ? ELSE title END,
                    authors_json = CASE WHEN COALESCE(authors_json, '') IN ('', '[]', 'null')
                        THEN ? ELSE authors_json END,
                    journal = CASE WHEN COALESCE(journal, '') = '' THEN ? ELSE journal END,
                    paperdate_crossref = CASE
                        WHEN COALESCE(paperdate_crossref, '') = '' THEN ?
                        ELSE paperdate_crossref END,
                    abstract = CASE WHEN COALESCE(abstract, '') = '' AND ? != ''
                        THEN ? ELSE abstract END,
                    abstract_source = CASE WHEN COALESCE(abstract, '') = '' AND ? != ''
                        THEN 'openalex' ELSE abstract_source END,
                    openalex_id = ?, metadata_provenance_json = ?
                    WHERE LOWER(doi) = LOWER(?)""",
                (get_value("title"), authors_json, get_value("journal"),
                 get_value("published"), abstract, abstract, abstract,
                 get_value("openalex_id"), json.dumps(provenance), doi),
            )
            if fulltext_locations:
                self._store_fulltext_locations(doi, fulltext_locations, "openalex")

    def get_metadata_gaps(self, doi):
        """Return missing fields after merging available metadata sources.

        Parameters
        ----------
        doi : str
            DOI of an existing paper.

        Returns
        -------
        list of str
            Missing title, authors, published date, or abstract fields.
        """
        row = self.conn.execute(
            "SELECT title, authors_json, paperdate_crossref, abstract "
            "FROM papers WHERE LOWER(doi) = LOWER(?)", (doi,),
        ).fetchone()
        if row is None:
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB")
        try:
            authors = json.loads(row["authors_json"] or "[]")
        except (TypeError, ValueError):
            authors = None
        values = {
            "title": row["title"],
            "authors": authors if isinstance(authors, list) else None,
            "published": row["paperdate_crossref"],
            "abstract": row["abstract"],
        }
        return [key for key, value in values.items()
                if not value or (isinstance(value, str) and not value.strip())]

    def update_openalex_status(self, doi, status, error, status_date):
        """Persist the independent OpenAlex fetch status for a paper."""
        cursor = self.conn.execute(
            """UPDATE papers SET openalex_metadata_fetched_status = ?,
               openalex_metadata_fetched_error = ?, openalex_metadata_fetched_date = ?
               WHERE LOWER(doi) = LOWER(?)""",
            (status, str(error)[:500] if error else None, status_date, doi),
        )
        if not cursor.rowcount:
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB.")
        self.conn.commit()

    def update_publisher_page(self, doi, abstract, authors_json, pdf_url,
                              paperdate_page, status, status_date):
        """
        Phase C 专用: 将从出版商页面抓取的信息写入数据库。

        更新字段:
          - abstract:        论文摘要 (来自页面解析)
          - authors_json:    作者列表 (来自页面元数据, 可能比 CrossRef 更准确)
          - pdf_url:         PDF 下载链接
          - paperdate_page:  页面显示的出版日期
          - publisher_page_fetched_status: 状态标记
          - publisher_page_fetched_date:   处理时间

        Raises:
            DataBaseDOINotExists: DOI 在数据库中不存在

        Args:
            doi, abstract, authors_json, pdf_url: 见上
            paperdate_page: 页面日期
            status:         FetchStatus 状态值
            status_date:    处理日期时间字符串
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update publisher page."
            )
        abstract = clean_extracted_text(abstract) or ""
        self.conn.execute(
            """
            UPDATE papers
            SET abstract = CASE WHEN ? != '' THEN ? ELSE abstract END,
                abstract_source = CASE
                    WHEN ? != '' AND COALESCE(abstract, '') = ''
                    THEN 'publisher' ELSE abstract_source END,
                authors_json = CASE
                    WHEN TRIM(COALESCE(?, '')) NOT IN ('', '[]')
                    THEN ? ELSE authors_json END,
                pdf_url = CASE
                    WHEN TRIM(COALESCE(?, '')) != '' THEN ? ELSE pdf_url END,
                paperdate_page = CASE
                    WHEN TRIM(COALESCE(?, '')) != ''
                    THEN ? ELSE paperdate_page END,
                publisher_page_fetched_status = ?,
                publisher_page_fetched_date = ?,
                publisher_page_fetched_error = NULL,
                publisher_page_retry_count = 0,
                publisher_page_retry_after = NULL,
                publisher_page_failure_kind = NULL
            WHERE doi = ?
            """,
            (
                abstract, abstract, abstract,
                authors_json, authors_json,
                pdf_url, pdf_url,
                paperdate_page, paperdate_page,
                status, status_date, doi,
            ),
        )
        self.conn.commit()

    def record_publisher_page_failure(
            self, doi, error, status_date, failure_kind=None,
            retry_after=None):
        """Record a Publisher failure and its retry/quarantine metadata.

        Parameters
        ----------
        doi : str
            DOI of the paper being updated.
        error : str
            Human-readable failure message.
        status_date : str
            Failure timestamp.
        failure_kind : str, optional
            Stable failure class. ``"bot_block"`` enables cooldown and
            quarantine handling; other values are treated as ordinary
            retryable failures.
        retry_after : str, optional
            Earliest timestamp for the next automatic retry.

        Returns
        -------
        int
            The consecutive Bot-block failure count after this update, or
            ``0`` for a non-Bot failure.
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB.")

        row = self.conn.execute(
            """
            SELECT publisher_page_retry_count, publisher_page_failure_kind
            FROM papers WHERE LOWER(doi) = LOWER(?)
            """,
            (doi,),
        ).fetchone()
        previous_count = int(row["publisher_page_retry_count"] or 0)
        previous_kind = row["publisher_page_failure_kind"]
        if failure_kind == "bot_block":
            retry_count = (
                previous_count + 1
                if previous_kind == "bot_block" else 1
            )
        else:
            retry_count = 0
            retry_after = None

        self.conn.execute(
            """
            UPDATE papers
            SET publisher_page_fetched_status = ?,
                publisher_page_fetched_error = ?,
                publisher_page_fetched_date = ?,
                publisher_page_retry_count = ?,
                publisher_page_retry_after = ?,
                publisher_page_failure_kind = ?
            WHERE LOWER(doi) = LOWER(?)
            """,
            (
                FetchStatus.FAILED.value,
                str(error)[:500],
                status_date,
                retry_count,
                retry_after,
                failure_kind,
                doi,
            ),
        )
        self.conn.commit()
        return retry_count

    def reset_retryable_publisher_pages(
            self, bot_max_retries, force_bot_blocks=False):
        """Reset failed Publisher pages that are eligible for retry.

        Ordinary failures remain retryable on the next run. Bot-blocked
        papers are reset only after their persisted cooldown and before the
        configured retry limit; once the limit is reached they stay failed
        until ``force_bot_blocks`` is requested. Legacy rows whose error text
        already says ``bot block`` are treated as quarantined as well.

        Parameters
        ----------
        bot_max_retries : int
            Maximum automatic Bot-block retries before quarantine.
        force_bot_blocks : bool, optional
            Reset Bot-block rows regardless of cooldown or quarantine.

        Returns
        -------
        int
            Number of rows reset to ``pending``.
        """
        max_retries = max(1, int(bot_max_retries))
        conditions = ["publisher_page_fetched_status = 'failed'",
                      "coalesce(article_filter, 'keep') = 'keep'"]
        parameters = []
        if not force_bot_blocks:
            conditions.append(
                """
                (
                    (
                        COALESCE(publisher_page_failure_kind, '')
                            != 'bot_block'
                        AND LOWER(COALESCE(publisher_page_fetched_error, ''))
                            NOT LIKE '%bot block%'
                    )
                    OR (
                        publisher_page_failure_kind = 'bot_block'
                        AND COALESCE(publisher_page_retry_count, 0) < ?
                        AND (
                            publisher_page_retry_after IS NULL
                            OR publisher_page_retry_after <= ?
                        )
                    )
                )
                """,
            )
            parameters.extend([
                max_retries,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ])

        query = "UPDATE papers SET publisher_page_fetched_status = 'pending'"
        query += " WHERE " + " AND ".join(conditions)
        cur = self.conn.execute(query, tuple(parameters))
        self.conn.commit()
        return cur.rowcount

    def update_publisher_pdf_url(self, doi, pdf_url):
        """
        仅更新 pdf_url 字段，不改变 Phase C 状态。

        用于 Phase E2 对新论文的延迟页面访问（Optica OA 论文跳过了
        Phase C 浏览器访问，但在 Phase E2 下载 PDF 前仍需获取 pdf_url）。

        Args:
            doi:     论文 DOI
            pdf_url: 从出版商页面提取的 PDF 下载链接

        Raises:
            DataBaseDOINotExists: DOI 在数据库中不存在
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update pdf_url."
            )
        self.conn.execute(
            "UPDATE papers SET pdf_url = ? WHERE doi = ?",
            (pdf_url, doi),
        )
        self.conn.commit()

    def get_openalex_mismatches(self, limit):
        """List unresolved DOI mismatches from earlier days, oldest first.

        Parameters
        ----------
        limit : int
            Maximum number of records to retry.

        Returns
        -------
        list of str
            DOIs eligible for an independent OpenAlex retry.
        """
        return [row[0] for row in self.conn.execute(
            """SELECT doi FROM papers
               WHERE openalex_metadata_fetched_status = 'failed'
                 AND coalesce(article_filter, 'keep') = 'keep'
                 AND openalex_metadata_fetched_error LIKE '%OpenAlex returned a different DOI%'
                 AND openalex_metadata_fetched_date < ?
                 AND cr_metadata_fetched_status <> 'pending'
               ORDER BY openalex_metadata_fetched_date, doi LIMIT ?""",
            (datetime.now().date().isoformat(), limit),
        )]

    def publisher_cooldowns(self):
        """Return active publisher release times for scheduling.

        Returns
        -------
        dict[str, float]
            Publisher identifiers mapped to Unix timestamps.
        """
        return dict(self.conn.execute(
            "SELECT publisher, retry_at FROM publisher_rate_limits WHERE retry_at > ?",
            (time.time(),),
        ))

    def publisher_rate_limited(self, publisher):
        """Return whether a previously observed HTTP 429 is still active."""
        return self.conn.execute(
            "SELECT 1 FROM publisher_rate_limits WHERE publisher = ? AND retry_at > ?",
            (publisher, time.time()),
        ).fetchone() is not None

    def defer_publisher_until(self, publisher, retry_at):
        """Persist an explicit publisher Retry-After across pipeline invocations."""
        self.conn.execute(
            """INSERT INTO publisher_rate_limits(publisher, retry_at) VALUES (?, ?)
               ON CONFLICT(publisher) DO UPDATE
               SET retry_at = MAX(retry_at, excluded.retry_at)""",
            (publisher, retry_at),
        )
        self.conn.commit()
