"""Manage paper discovery, filtering, queues and pipeline status."""

import time

from article_evidence import _record

from .models import DataBaseDOINotExists
from .sql import EFFECTIVE_RELEVANCE_CATEGORY_SQL, LATEST_RELEVANCE_REVIEW_CTE, PUBLICATION_CHECK_SQL


def _paper_filters(
    category_filter: str | None, has_summary: bool, search: str,
) -> tuple[str, list[str]]:
    """Keep the paginated list and total count on identical review filters."""
    category_where = {
        "ab": ("p.llm_relevance_status = 'success' AND "
               f"{EFFECTIVE_RELEVANCE_CATEGORY_SQL} IN ('A', 'B')"),
        "a":  ("p.llm_relevance_status = 'success' AND "
               f"{EFFECTIVE_RELEVANCE_CATEGORY_SQL} = 'A'"),
        "b":  ("p.llm_relevance_status = 'success' AND "
               f"{EFFECTIVE_RELEVANCE_CATEGORY_SQL} = 'B'"),
    }
    conditions = []
    cond = category_where.get(category_filter)
    if cond:
        conditions.append(cond)
    if has_summary:
        conditions.append("p.llm_summary_status = 'success'")
    parameters = []
    for term in search.split():
        conditions.append(
            "(" + " OR ".join(
                f"instr(lower(p.{column}), lower(?)) > 0"
                for column in ("title", "doi", "journal", "publisher")
            ) + ")"
        )
        parameters.extend([term] * 4)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    return where, parameters


class PaperMixin:
    """Manage paper discovery, filtering, queues and pipeline status."""

    def defer_accepted(self, doi, html=""):
        """Defer an accepted manuscript while retaining the DOI and its evidence.

        Parameters
        ----------
        doi : str
            Manuscript DOI.
        html : str, optional
            Offline publisher snapshot, retained only with a verified DOI.
        """
        with self.conn:
            paper = self.conn.execute(
                "SELECT * FROM papers WHERE doi=? AND coalesce(article_filter,'keep')='keep'",
                (doi,),
            ).fetchone()
            if not paper:
                return
            try:
                _record(self.conn, paper, "accepted", "Accepted Paper",
                        source="publisher", html=html)
            except ValueError:
                _record(self.conn, paper, "accepted", "Accepted Paper",
                        source="publisher", note="页面未通过样本校验，未保存 HTML")
            self.conn.execute(
                """UPDATE papers SET article_filter='accepted', accepted_until=?,
                   aps_vor_checked_at=NULL, aps_vor_url=NULL
                   WHERE doi=?""", (time.time() + 7 * 86400, doi),
            )

    def release_accepted(self):
        """Return due manuscripts to the normal publisher queue without bypassing cooldown."""
        with self.conn:
            self.conn.execute(
                """UPDATE papers SET article_filter=NULL, accepted_until=NULL,
                   publisher_page_fetched_status='pending', publisher_page_fetched_error=NULL,
                   publisher_page_failure_kind=NULL, publisher_page_retry_after=NULL,
                   mineru_defer_reason='',
                   mineru_parse_status=CASE WHEN mineru_parse_status='skipped'
                       AND (lower(mineru_parse_error) LIKE '%accepted paper%'
                            OR lower(mineru_parse_error) LIKE '%not_yet_published%')
                       THEN 'pending' ELSE mineru_parse_status END,
                   publisher_page_retry_count=0
                   WHERE article_filter='accepted' AND accepted_until<=?""", (time.time(),),
            )

    def paper_doi_exists(self, doi):
        """
        检查某 DOI 是否已存在于数据库中。

        用于 RSS 阶段去重: 同一篇论文不会被重复插入。

        Args:
            doi: 论文 DOI 字符串
        Returns:
            bool: True 表示已存在, False 表示不存在

        Note:
            使用 LOWER(doi) 做大小写不敏感比较：RSS 与 CrossRef 返回的 DOI
            大小写可能不同，避免同一论文因大小写差异被重复插入。
        """
        cur = self.conn.execute(
            "SELECT 1 FROM papers WHERE LOWER(doi) = LOWER(?)", (doi,),
        )
        return cur.fetchone() is not None

    def is_doi_skipped(self, doi):
        """检查某 DOI 是否已被标记为跳过（如 Non-Research Paper）。

        被跳过的论文不参与流水线处理。
        Phase A 在插入新论文前应同时检查 paper_doi_exists() 和此方法。

        Parameters
        ----------
        doi : str
            论文 DOI。

        Returns
        -------
        bool
            True 表示该 DOI 已被跳过。

        Note:
            使用 LOWER(doi) 做大小写不敏感比较（DOI 大小写不敏感）。
        """
        cur = self.conn.execute(
            "SELECT 1 FROM skipped_dois WHERE LOWER(doi) = LOWER(?)", (doi,),
        )
        return cur.fetchone() is not None

    def insert_skipped_doi(self, doi, reason, created_date=None):
        """记录一个被跳过/删除的 DOI，防止未来被重新发现。

        用于 NonResearchPageError：非研究文章永远不会变成研究论文，
        删除后下次 Phase A 仍会重新发现。此表阻止这种循环。

        Parameters
        ----------
        doi : str
            论文 DOI。
        reason : str
            跳过原因，如 'NonResearchPageError'
        created_date : str, optional
            记录时间，默认当前时间。
        """
        from datetime import datetime
        if created_date is None:
            created_date = str(datetime.now())
        # DOI 规范为小写（与 papers 表一致，保证大小写不敏感的跳过判定）
        self.conn.execute(
            "INSERT OR IGNORE INTO skipped_dois (doi, reason, created_date) "
            "VALUES (?, ?, ?)",
            (doi.lower(), reason, created_date),
        )
        self.conn.commit()

    def exclude_article(self, doi, reason):
        """Retain a non-research article outside automated queues.

        Parameters
        ----------
        doi : str
            Identifier of the existing paper.
        reason : str
            Source and classification evidence.
        """
        self.conn.execute(
            "UPDATE papers SET article_filter=? WHERE doi=? AND article_filter IS NULL",
            (reason, doi),
        )
        self.conn.commit()

    def get_pendings(self, status_field, *, lightweight=False):
        """
        获取某状态列的值为 'pending' 的所有论文。

        这是流水线中最常用的查询方法。
        每个 Phase 通过此方法获取自己的待处理队列。

        Args:
            lightweight: 仅返回总结队列所需的 DOI、标题和输出目录。
            status_field: 要查询的状态列名
                          例如 "cr_metadata_fetched_status" 获取待补充 CrossRef 元数据的论文
        Returns:
            list[sqlite3.Row]: 可以使用 row["doi"], row["title"] 等方式访问字段
        """
        self._validate_column(status_field)
        columns = "doi, title, mineru_output_dir" if lightweight else "*"
        cur = self.conn.execute(f"""
        SELECT {columns} FROM papers
        WHERE {status_field} = 'pending' AND coalesce(article_filter, 'keep') = 'keep'
        ORDER BY created_date
        """)
        return cur.fetchall()

    def get_papers_by_status(self, status_field, status_value):
        """
        按指定状态值筛选论文，比 get_pendings 更通用。

        Args:
            status_field:   状态列名
            status_value:   状态值 (如 "success", "failed")
        Returns:
            list[sqlite3.Row]
        """
        self._validate_column(status_field)
        cur = self.conn.execute(f"""
        SELECT * FROM papers
        WHERE {status_field} = ?
        ORDER BY created_date
        """, (status_value,))
        return cur.fetchall()

    def get_pending_publisher_papers(self, publisher, skip_crossref_abstract=False):
        """获取指定 publisher 待抓取的论文列表。

        Parameters
        ----------
        publisher : str
            Publisher 标识（如 "nature", "aps"）。
        skip_crossref_abstract : bool
            为 True 时跳过已有摘要且无需核实出版状态的论文。

        Returns
        -------
        list[sqlite3.Row]
        """
        self._validate_column("publisher_page_fetched_status")
        query = """
            SELECT * FROM papers
            WHERE publisher_page_fetched_status = 'pending'
              AND coalesce(article_filter, 'keep') = 'keep' AND publisher = ?
        """
        if skip_crossref_abstract:
            query += f"""AND (({PUBLICATION_CHECK_SQL}) OR NOT (
                (cr_metadata_fetched_status = 'success'
                 OR openalex_metadata_fetched_status = 'success')
                AND abstract IS NOT NULL AND abstract != ''
            ))"""
        if publisher == "aps":
            query += " ORDER BY (aps_vor_url IS NOT NULL) DESC, id"
        cur = self.conn.execute(query, (publisher,))
        return cur.fetchall()

    def get_papers_by_status_and_publisher(self, status_field, status_value, publisher):
        """按状态值和 publisher 筛选论文。

        Parameters
        ----------
        status_field : str
            状态列名（如 "publisher_page_fetched_status"）。
        status_value : str
            状态值（如 "pending", "success"）。
        publisher : str
            Publisher 标识。

        Returns
        -------
        list[sqlite3.Row]
        """
        self._validate_column(status_field)
        cur = self.conn.execute(f"""
            SELECT * FROM papers
            WHERE {status_field} = ? AND publisher = ? AND coalesce(article_filter, 'keep') = 'keep'
            ORDER BY created_date
        """, (status_value, publisher))
        return cur.fetchall()

    def insert_rss_basicinfo(
        self, doi, title, link, journal, publisher, updated, *, created_date=None,
    ):
        """
        Phase A 专用: 将 RSS 抓取的论文基本信息写入数据库。

        相同 DOI 已存在时保留原记录。
        自动设置 discovery_source = 'rss'。

        Parameters
        ----------
        doi, title, link, journal, publisher : str
            论文 DOI、标题、文章 URL、期刊名称和出版社标识。
        updated : str
            RSS 显示的发布或更新日期。
        created_date : str, optional
            与论文记录一起写入的入库日期。

        Returns
        -------
        bool
            DOI 实际插入时为 True。
        """
        return self.insert_paper_basicinfo(
            doi, title, link, journal, publisher, updated, "rss",
            created_date=created_date,
        )

    def insert_paper_created_date(self, doi, created_date):
        """
        为已存在的论文记录设置创建日期。

        使用 UPDATE 而非 INSERT（记录已由 insert_rss_basicinfo 创建）。

        Args:
            doi:          论文 DOI
            created_date: 创建日期字符串 (如 "2026-05-18")
        """
        # 与 insert_*_basicinfo 一致，DOI 先转小写再匹配
        self.conn.execute(
            "UPDATE papers SET created_date = ? WHERE LOWER(doi) = LOWER(?)",
            (created_date, doi),
        )
        self.conn.commit()

    def insert_paper_basicinfo(
        self, doi, title, link, journal, publisher, date, source, *, created_date=None,
    ):
        """
        通用: 将论文基本信息和发现来源写入数据库。

        适用于 RSS 和 CrossRef 发现两条路径，通过 source 参数区分。
        相同 DOI 已存在时保留原记录。

        Parameters
        ----------
        doi, title, link, journal, publisher : str
            论文 DOI、标题、文章 URL、期刊名称和出版社标识。
        date : str
            存入 ``paperdate_rss`` 的发布日期。
        source : str
            发现来源，例如 ``rss`` 或 ``crossref``。
        created_date : str, optional
            与论文记录一起写入的入库日期。

        Returns
        -------
        bool
            DOI 实际插入时为 True。
        """
        # DOI 规范为小写（DOI 本身大小写不敏感，避免 RSS/CrossRef 双插不同大小写副本）
        cursor = self.conn.execute(
            """
            INSERT INTO papers (doi, title, page_url, journal, publisher,
                                paperdate_rss, discovery_source, created_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(doi) DO NOTHING
            """,
            (doi.lower(), title, link, journal, publisher, date, source, created_date),
        )
        self.conn.commit()
        return cursor.rowcount == 1

    def append_discovery_source(self, doi, source):
        """
        在已有论文的 discovery_source 后追加新的发现来源。

        不会重复添加（如果已有此来源则跳过）。
        例如: discovery_source='rss', source='crossref' → 'rss,crossref'
              discovery_source='rss,crossref', source='crossref' → 不变

        Args:
            doi:    论文 DOI
            source: 要追加的来源名称（如 "crossref"）
        """
        cur = self.conn.execute(
            "SELECT discovery_source FROM papers WHERE LOWER(doi) = LOWER(?)",
            (doi,),
        )
        row = cur.fetchone()
        if row is None:
            return

        existing = row["discovery_source"] or ""
        sources = [s.strip() for s in existing.split(",") if s.strip()]
        if source not in sources:
            sources.append(source)
            new_value = ",".join(sources)
            self.conn.execute(
                "UPDATE papers SET discovery_source = ? WHERE LOWER(doi) = LOWER(?)",
                (new_value, doi),
            )
            self.conn.commit()

    def get_papers(
        self, limit=100, offset=0, sort_by="created", category_filter=None,
        has_summary=False, search="",
    ):
        """
        返回论文列表，支持按入库日期或发表日期排序。

        Parameters
        ----------
        limit : int
            返回最大行数（每页条数）
        offset : int
            跳过的行数（分页偏移）
        sort_by : str
            "created" = 按入库日期降序（默认）
            "published" = 按发表日期降序（COALESCE page > crossref > rss）
            "summary" = 按 LLM 总结生成时间（llm_summary_date）降序
        category_filter : str | None
            None / "all" = 不过滤（所有论文）
            "a" = 仅 LLM 判定为 A（直接相关）的论文
            "b" = 仅 LLM 判定为 B（方法相关）的论文
            "ab" = A 和 B 全部
        has_summary : bool
            If True, return only papers with a successful LLM summary.

        search : str
            空格分隔的关键词，逐词匹配标题、DOI、期刊或出版社。

        Returns
        -------
        list[sqlite3.Row]
        """
        order_clause = {
            "created": "p.created_date DESC",
            "published": ("COALESCE(p.paperdate_page, p.paperdate_crossref, "
                          "p.paperdate_rss) DESC, p.created_date DESC"),
            "summary": "p.llm_summary_date DESC, p.created_date DESC",
        }
        order = order_clause.get(sort_by, order_clause["created"])
        where_clause, parameters = _paper_filters(category_filter, has_summary, search)
        cur = self.conn.execute(f"""
        {LATEST_RELEVANCE_REVIEW_CTE}
        SELECT p.doi, p.title, p.abstract, p.journal, p.publisher,
               p.paperdate_rss, p.paperdate_crossref, p.paperdate_page,
               p.created_date,
               p.llm_relevance_result, p.llm_relevance_category,
               {EFFECTIVE_RELEVANCE_CATEGORY_SQL}
                   AS effective_relevance_category,
               latest_relevance_review.decision
                   AS manual_relevance_decision,
               p.llm_relevance_subfields, p.llm_relevance_status,
               p.llm_relevance_date,
               p.llm_summary_status, p.llm_summary_date, p.llm_summary_result
        FROM papers AS p
        LEFT JOIN latest_relevance_review
          ON latest_relevance_review.doi = p.doi
        {where_clause}
        ORDER BY
          CASE WHEN p.llm_relevance_status IN ('skipped', 'pending') THEN 1 ELSE 0 END,
          {order}, p.id DESC
        LIMIT ? OFFSET ?
        """, (*parameters, limit, offset))
        return cur.fetchall()

    def get_papers_count(self, category_filter=None, has_summary=False, search=""):
        """
        统计满足分类筛选的论文总数（不受 limit/offset 影响），用于分页。

        Parameters
        ----------
        category_filter : str | None
            同 get_papers()。注意 sort_by 不影响计数。
        has_summary : bool
            If True, count only papers with a successful LLM summary.

        search : str
            空格分隔的关键词，逐词匹配标题、DOI、期刊或出版社。

        Returns
        -------
        int
        """
        where_clause, parameters = _paper_filters(category_filter, has_summary, search)
        cur = self.conn.execute(f"""
            {LATEST_RELEVANCE_REVIEW_CTE}
            SELECT COUNT(*)
            FROM papers AS p
            LEFT JOIN latest_relevance_review
              ON latest_relevance_review.doi = p.doi
            {where_clause}
        """, parameters)
        return cur.fetchone()[0]

    def count_reset_impact(self, columns_where):
        """
        统计重置操作将影响哪些列及各自的行数。

        columns_where 格式: [(col1, cond1), (col2, cond2), ...]
        其中 cond 是 SQL WHERE 子句片段（不含 WHERE 关键字），
        或 None 表示该列全部重置。

        Returns:
            dict[str, int]: {列名: 影响行数}
        """
        result = {}
        for col, cond in columns_where:
            self._validate_column(col)
            sql = f"SELECT COUNT(*) FROM papers WHERE {cond}" if cond else "SELECT COUNT(*) FROM papers"
            cur = self.conn.execute(sql)
            result[col] = cur.fetchone()[0]
        return result

    def batch_reset_status(self, updates, conditions):
        """
        批量重置指定列的状态。

        Args:
            updates: [(列名, 新值), ...] 如 [("llm_relevance_status", "pending")]
            conditions: SQL WHERE 子句片段（不含 WHERE），如 "doi IN (?,?,?)"
                         或 None 表示全部

        Returns:
            int: 受影响行数
        """
        for col, _ in updates:
            self._validate_column(col)
        set_clause = ", ".join(f"{col} = ?" for col, _ in updates)
        values = [val for _, val in updates]
        sql = f"UPDATE papers SET {set_clause}"
        if conditions:
            sql += f" WHERE {conditions}"
        cur = self.conn.execute(sql, values)
        self.conn.commit()
        return cur.rowcount

    def get_all_papers(self):
        """
        获取数据库中所有论文记录。

        排序: 按创建日期倒序

        Returns:
            list[sqlite3.Row]
        """
        cur = self.conn.execute("SELECT * FROM papers ORDER BY created_date DESC")
        return cur.fetchall()

    def update_process_status(self, doi, status_field, status_code,
                               status_field_date, timestamp):
        """
        通用方法: 更新任意处理阶段的状态和日期。

        这是最灵活的状态更新方法，适用于不需要存储额外数据（如作者、摘要等）
        的场景。例如: 将 Phase B 标记为 success 同时记录处理时间。

        Args:
            doi:              论文 DOI
            status_field:     状态列名 (如 "cr_metadata_fetched_status")
            status_code:      状态值 (如 FetchStatus.SUCCESS.value)
            status_field_date: 日期列名 (如 "cr_metadata_fetched_date")
            timestamp:        时间戳字符串
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB.")
        self._validate_column(status_field)
        self._validate_column(status_field_date)
        self.conn.execute(f"""
            UPDATE papers
            SET {status_field} = ?, {status_field_date} = ?
            WHERE doi = ?
            """,
            (status_code, timestamp, doi),
        )
        self.conn.commit()

    def update_error_message(self, doi, status_field, status_code,
                              error_field, message, error_field_date, timestamp):
        """
        通用方法: 更新任意处理阶段的错误状态、错误信息和日期。

        用于记录处理失败时的详细错误信息。

        Args:
            doi:              论文 DOI
            status_field:     状态列名 (如 "cr_metadata_fetched_status")
            status_code:      状态值 (如 FetchStatus.FAILED.value)
            error_field:      错误信息列名 (如 "cr_metadata_fetched_error")
            message:          错误描述 (会被截断到 500 字符以内)
            error_field_date: 日期列名
            timestamp:        时间戳字符串
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB.")
        self._validate_column(status_field)
        self._validate_column(error_field)
        self._validate_column(error_field_date)
        self.conn.execute(f"""
            UPDATE papers
            SET {status_field} = ?, {error_field} = ?, {error_field_date} = ?
            WHERE doi = ?
            """,
            (status_code, message, timestamp, doi),
        )
        self.conn.commit()

    def delete_paper(self, doi):
        """从数据库中删除指定 DOI 的论文记录。

        Parameters
        ----------
        doi : str
            要删除的论文 DOI。
        """
        self.conn.execute("DELETE FROM papers WHERE doi = ?", (doi,))
        self.conn.commit()
