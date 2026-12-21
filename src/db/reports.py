"""Manage summary generation and report selection."""

from .models import DataBaseDOINotExists
from .sql import EFFECTIVE_RELEVANCE_CATEGORY_SQL, LATEST_RELEVANCE_REVIEW_CTE


class ReportMixin:
    """Manage summary generation and report selection."""

    def update_llm_summary(self, doi, summary_json, status, status_date):
        """
        Phase F 专用: 存储 LLM 生成的论文结构化总结。

        Phase F 校验总结 JSON。当前使用 one_sentence、highlights 和
        detail_sections；历史版本按各自 schema 读取。

        Raises:
            DataBaseDOINotExists: DOI 在数据库中不存在

        Args:
            doi:          论文 DOI
            summary_json: LLM 返回的 JSON 字符串 (已验证合法)
            status:       FetchStatus 状态值
            status_date:  处理日期时间字符串
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update LLM summary."
            )
        self.conn.execute(
            """
            UPDATE papers
            SET llm_summary_result = ?,
                llm_summary_status = ?,
                llm_summary_date = ?
            WHERE doi = ?
            """,
            (summary_json, status, status_date, doi),
        )
        self.conn.commit()

    def update_llm_summary_error(self, doi, error, status, status_date):
        """
        Phase F 错误处理: 记录 LLM 总结失败信息。

        Args:
            doi:         论文 DOI
            error:       错误描述字符串
            status:      FetchStatus.FAILED.value
            status_date: 处理日期时间字符串
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update LLM summary error."
            )
        self.conn.execute(
            """
            UPDATE papers
            SET llm_summary_error = ?,
                llm_summary_status = ?,
                llm_summary_date = ?
            WHERE doi = ?
            """,
            (error, status, status_date, doi),
        )
        self.conn.commit()

    def get_summary_fulltext(self, doi):
        """Load stored MinerU text when the output file is unavailable.

        Parameters
        ----------
        doi : str
            Exact identifier from the summary queue.

        Returns
        -------
        str
            Stored text or an empty string if unavailable.
        """
        row = self.conn.execute(
            "SELECT mineru_fulltext FROM papers WHERE doi = ?", (doi,),
        ).fetchone()
        return (row["mineru_fulltext"] or "") if row else ""

    def get_pending_summary_papers(self, limit=0, adjacent_since="", *, lightweight=False):
        """Return eligible A/B and unreported C papers for Phase F.

        Parameters
        ----------
        limit : int, optional
            Maximum number of papers. ``0`` means no limit.
        adjacent_since : str, optional
            Inclusive discovery date for C papers. An empty value disables C.
        lightweight : bool, optional
            Exclude large paper fields when scheduling summaries.

        Returns
        -------
        list[sqlite3.Row]
            Pending A/B first, then C, oldest first in each group.
        """
        columns = "p.doi, p.title, p.mineru_output_dir" if lightweight else "p.*"
        query = f"""
        {LATEST_RELEVANCE_REVIEW_CTE}
        SELECT {columns},
               {EFFECTIVE_RELEVANCE_CATEGORY_SQL}
                   AS effective_relevance_category,
               latest_relevance_review.decision
                   AS manual_relevance_decision,
               latest_relevance_review.notes AS manual_relevance_notes
        FROM papers AS p
        LEFT JOIN latest_relevance_review
          ON latest_relevance_review.doi = p.doi
        WHERE p.llm_summary_status = 'pending' AND coalesce(p.article_filter, 'keep') = 'keep'
          AND p.llm_relevance_status = 'success'
          AND ({EFFECTIVE_RELEVANCE_CATEGORY_SQL} IN ('A', 'B')
               OR (? <> '' AND {EFFECTIVE_RELEVANCE_CATEGORY_SQL} = 'C'
                   AND p.report_date IS NULL
                   AND replace(substr(p.created_date, 1, 10), '-', '') >= ?))
          AND p.llm_relevance_basis = 'fulltext'
        ORDER BY CASE WHEN {EFFECTIVE_RELEVANCE_CATEGORY_SQL} = 'C'
                      THEN 1 ELSE 0 END,
                 replace(substr(p.created_date, 1, 10), '-', ''), p.doi
        """
        adjacent_date_key = adjacent_since.replace("-", "")[:8]
        parameters = (adjacent_date_key, adjacent_date_key)
        if limit:
            query += " LIMIT ?"
            parameters += (limit,)
        return self.conn.execute(query, parameters).fetchall()

    def get_relevant_papers(self):
        """
        获取当前有效判定为相关的论文（A/B 类）。

        查询条件: 无人工审核时使用 LLM 分类，有审核时使用最新人工分类；有效分类为 A/B。
        排序: 按 RSS 日期倒序

        Returns:
            list[sqlite3.Row]
        """
        cur = self.conn.execute(f"""
        {LATEST_RELEVANCE_REVIEW_CTE}
        SELECT p.*,
               {EFFECTIVE_RELEVANCE_CATEGORY_SQL}
                   AS effective_relevance_category,
               latest_relevance_review.decision
                   AS manual_relevance_decision,
               latest_relevance_review.notes AS manual_relevance_notes
        FROM papers AS p
        LEFT JOIN latest_relevance_review
          ON latest_relevance_review.doi = p.doi
        WHERE {EFFECTIVE_RELEVANCE_CATEGORY_SQL} IN ('A', 'B')
          AND p.llm_relevance_status = 'success'
        ORDER BY p.paperdate_rss DESC
        """)
        return cur.fetchall()

    def get_papers_for_report(self, adjacent_since=""):
        """
        获取待汇入报告的新论文：A/B 要求总结成功，C 可先展示原文摘要。

        Parameters
        ----------
        adjacent_since : str, optional
            C 类邻近观察的最早 ``created_date``（含），格式为 YYYY-MM-DD。
            空字符串关闭 C 类报告。

        查询条件: report_date IS NULL
                  AND (A/B 的 llm_summary_status = 'success'
                       OR 启用日期后的 C)
                  AND 最新人工审核结果覆盖 LLM 分类
                  AND llm_relevance_status = 'success'
                  AND llm_relevance_basis = 'fulltext'
        用 report_date 替代 report_status 作为过滤条件，支持按日期重置重报。
        显式加 relevance 过滤是必要的：相关性重判不会重置 llm_summary_* 字段，若论文
        被从 A/B 重判为 C/D，summary_status 仍为 'success'，没有此过滤会被误入报。
        排序: 按 RSS 日期倒序。

        Returns:
            list[sqlite3.Row]
        """
        adjacent_date_key = adjacent_since.replace("-", "")[:8]
        cur = self.conn.execute(f"""
        {LATEST_RELEVANCE_REVIEW_CTE}
        SELECT p.*,
               {EFFECTIVE_RELEVANCE_CATEGORY_SQL}
                   AS effective_relevance_category,
               latest_relevance_review.decision
                   AS manual_relevance_decision,
               latest_relevance_review.notes AS manual_relevance_notes
        FROM papers AS p
        LEFT JOIN latest_relevance_review
          ON latest_relevance_review.doi = p.doi
        WHERE p.report_date IS NULL AND coalesce(p.article_filter, 'keep') = 'keep'
          AND (
            (
              p.llm_summary_status = 'success'
              AND {EFFECTIVE_RELEVANCE_CATEGORY_SQL} IN ('A', 'B')
            )
            OR (
              ? <> ''
              AND {EFFECTIVE_RELEVANCE_CATEGORY_SQL} = 'C'
              AND replace(substr(p.created_date, 1, 10), '-', '') >= ?
            )
          )
          AND p.llm_relevance_status = 'success'
          AND p.llm_relevance_basis = 'fulltext'
        ORDER BY p.paperdate_rss DESC
        """, (adjacent_date_key, adjacent_date_key))
        return cur.fetchall()

    def mark_papers_reported(self, dois, timestamp):
        """
        批量标记论文为已报告。

        将指定 DOI 列表的论文 report_status 设为 'reported'，
        并记录报告时间。get_papers_for_report 使用 report_date IS NULL 过滤，
        因此设置了 report_date 的论文将不再出现在后续报告中，除非通过
        reset-report --days 重置。

        Args:
            dois:      论文 DOI 列表
            timestamp: 报告生成时间戳字符串
        """
        for doi in dois:
            self.conn.execute(
                """
                UPDATE papers
                SET report_status = 'reported', report_date = ?
                WHERE doi = ?
                """,
                (timestamp, doi),
            )
        self.conn.commit()

    def get_papers_with_summaries(self):
        """
        获取所有有 LLM 总结的论文（含总结日期）。

        用于 Web UI 报告页面展示可选论文列表。

        Returns:
            list[sqlite3.Row]
        """
        cur = self.conn.execute("""
        SELECT doi, title, abstract, journal, publisher,
               paperdate_rss, llm_summary_date,
               llm_summary_result, authors_json,
               page_url, pdf_url
        FROM papers
        WHERE llm_summary_status = 'success'
        ORDER BY paperdate_rss DESC
        """)
        return cur.fetchall()
