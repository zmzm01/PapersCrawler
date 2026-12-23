"""Initialize tables, indexes and data migrations."""

import sqlite3

from common import clean_extracted_text


class SchemaMixin:
    """Initialize tables, indexes and data migrations."""

    def init_db_papers(self):
        """
        初始化 papers 表结构。

        使用 CREATE TABLE IF NOT EXISTS，多次调用安全。
        表结构汇总:

        ---- 核心标识 ----
        id:            自增主键
        doi:           论文 DOI，UNIQUE 约束保证不重复

        ---- 基础元数据 (各阶段逐步填充) ----
        title:         论文标题
        abstract:      论文摘要
        journal:       期刊名称
        publisher:     出版社标识 (如 nature, aps, science)
        paperdate_rss:        RSS 中获取的出版日期
        paperdate_crossref:   CrossRef 返回的出版日期
        paperdate_page:       出版商页面中的出版日期
        authors_json:         作者列表 (JSON 格式字符串)
        page_url:             论文页面 URL
        pdf_url:              PDF 下载链接

        ---- 流水线处理状态 ----
        每个阶段 xxx 有三个字段:
          xxx_status: 状态 (pending/processing/success/failed/skipped)
          xxx_error:  错误信息
          xxx_date:   处理时间

    Phase A — RSS 抓取: 无单独状态列（DOI 入库即完成）
    Phase B — CrossRef 元数据: cr_metadata_fetched_*
    Phase C — 出版商页面:      publisher_page_fetched_*
    Phase E — LLM 相关性:      llm_relevance_*
    Phase F — LLM 总结:        llm_summary_*
    Phase G — 报告生成:        report_*

        ---- 时间戳 ----
        created_date:  记录创建时间
        updated_date:  记录最后更新时间
        """
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS papers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,

            -- 核心标识
            doi TEXT UNIQUE,

            -- 基础 metadata
            title TEXT,
            abstract TEXT,
            journal TEXT,
            publisher TEXT,
            paperdate_rss TEXT,
            paperdate_crossref TEXT,
            paperdate_page TEXT,
            authors_json TEXT,
            page_url TEXT,
            pdf_url TEXT,

            -- CrossRef 元数据状态
            cr_metadata_fetched_status TEXT DEFAULT 'pending',
            cr_metadata_fetched_error TEXT,
            cr_metadata_fetched_date TEXT,

            -- OpenAlex fallback metadata status
            openalex_metadata_fetched_status TEXT DEFAULT 'pending',
            openalex_metadata_fetched_error TEXT,
            openalex_metadata_fetched_date TEXT,
            openalex_id TEXT,
            abstract_source TEXT,
            metadata_provenance_json TEXT,

            -- Publisher 页面抓取状态
            publisher_page_fetched_status TEXT DEFAULT 'pending',
            publisher_page_fetched_error TEXT,
            publisher_page_fetched_date TEXT,
            publisher_page_retry_count INTEGER DEFAULT 0,
            publisher_page_retry_after TEXT,
            publisher_page_failure_kind TEXT,

            -- LLM 相关性判断
            llm_relevance_status TEXT DEFAULT 'pending',
            llm_relevance_result INTEGER DEFAULT 0,  -- deprecated, use category
            llm_relevance_category TEXT,              -- A/B/C/D
            llm_relevance_subfields TEXT,             -- JSON array of matched sub-domains
            llm_relevance_confidence TEXT,
            llm_relevance_reason TEXT,
            llm_relevance_basis TEXT,             -- fulltext/abstract_clear_reject
            llm_relevance_model TEXT,             -- primary final-adjudication model
            llm_relevance_review_model TEXT,      -- optional transition reviewer
            llm_relevance_pre_review_category TEXT,
            llm_relevance_error TEXT,
            llm_relevance_date TEXT,

            -- 标题+摘要初筛（Phase E）；最终判定仍使用 llm_relevance_*。
            relevance_screen_status TEXT DEFAULT 'pending',
            relevance_screen_category TEXT,
            relevance_screen_subfields TEXT,
            relevance_screen_confidence TEXT,
            relevance_screen_reason TEXT,
            relevance_screen_model TEXT,
            relevance_screen_error TEXT,
            relevance_screen_date TEXT,
            relevance_screen_is_backfill INTEGER DEFAULT 0,

            -- LLM 论文总结
            llm_summary_status TEXT DEFAULT 'pending',
            llm_summary_error TEXT,
            llm_summary_date TEXT,
            llm_summary_result TEXT,

            -- MinerU PDF 全文解析
            mineru_parse_status TEXT DEFAULT 'pending',
            mineru_parse_error TEXT,
            mineru_parse_date TEXT,
            mineru_pdf_manual INTEGER NOT NULL DEFAULT 0,
            mineru_fulltext TEXT,
            mineru_output_dir TEXT,

            -- 报告生成状态
            report_status TEXT DEFAULT 'pending',
            report_date TEXT,

            -- 论文发现来源 (逗号分隔，如 "rss" / "crossref" / "rss,crossref")
            discovery_source TEXT,

            -- 时间戳
            created_date TEXT,
            updated_date TEXT
        )
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS skipped_dois (
            doi         TEXT PRIMARY KEY,
            reason      TEXT,
            created_date TEXT
        )
        """)
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_skipped_dois_lower "
            "ON skipped_dois(LOWER(doi))"
        )
        self.conn.commit()

        # 下载审计表：配额占位和下载结果在同一 SQLite 数据库中持久化。
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS fulltext_download_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doi TEXT NOT NULL,
            publisher TEXT,
            local_date TEXT NOT NULL,
            attempted_at TEXT NOT NULL,
            status TEXT NOT NULL,
            error TEXT,
            location_source TEXT,
            route TEXT,
            requested_url TEXT,
            final_url TEXT,
            http_status INTEGER,
            content_type TEXT,
            failure_kind TEXT,
            details_json TEXT
        )
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS publisher_rate_limits (
            publisher TEXT PRIMARY KEY,
            retry_at REAL NOT NULL
        )
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS fulltext_oa_negative_cache (
            doi TEXT PRIMARY KEY,
            retry_at REAL NOT NULL
        )
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS pipeline_run_history (
            run_id TEXT PRIMARY KEY,
            mode TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL,
            status TEXT NOT NULL,
            phases_json TEXT NOT NULL,
            metrics_json TEXT NOT NULL
        )
        """)
        self.conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_pipeline_run_history_finished
        ON pipeline_run_history(finished_at DESC, run_id DESC)
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS e2_events (
            id INTEGER PRIMARY KEY, occurred_at TEXT NOT NULL, doi TEXT NOT NULL,
            publisher TEXT, action TEXT NOT NULL, detail TEXT
        )
        """)
        self.conn.execute("CREATE INDEX IF NOT EXISTS e2_time ON e2_events(occurred_at)")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS e2_doi_nocase "
            "ON e2_events(doi COLLATE NOCASE, occurred_at)"
        )
        self.conn.execute("DROP INDEX IF EXISTS e2_doi")
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS browser_backend_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempted_at TEXT NOT NULL,
            phase TEXT NOT NULL,
            publisher TEXT,
            doi TEXT,
            operation TEXT NOT NULL,
            backend TEXT NOT NULL,
            outcome TEXT NOT NULL,
            failure_kind TEXT,
            error TEXT,
            duration_ms INTEGER,
            is_fallback INTEGER NOT NULL DEFAULT 0,
            fallback_kind TEXT,
            proxy_route TEXT,
            retry_index INTEGER,
            request_count INTEGER,
            response_json TEXT
        )
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_fulltext_locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doi TEXT NOT NULL,
            url TEXT NOT NULL,
            source TEXT NOT NULL,
            version TEXT,
            is_oa INTEGER DEFAULT 0,
            openalex_oa_pdf INTEGER NOT NULL DEFAULT 0,
            license TEXT,
            priority INTEGER DEFAULT 100,
            discovered_at TEXT NOT NULL,
            UNIQUE(doi, url)
        )
        """)
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_fulltext_locations_doi "
            "ON paper_fulltext_locations(doi, priority, id)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_fulltext_locations_doi_lookup "
            "ON paper_fulltext_locations(LOWER(doi), priority, id)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_papers_doi_lookup ON papers(LOWER(doi))"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_download_events_date "
            "ON fulltext_download_events(local_date)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_download_events_date_publisher "
            "ON fulltext_download_events(local_date, publisher)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_browser_events_time "
            "ON browser_backend_events(attempted_at)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_browser_events_doi_nocase "
            "ON browser_backend_events(doi COLLATE NOCASE, attempted_at)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_browser_events_backend_outcome "
            "ON browser_backend_events(backend, outcome)"
        )
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS relevance_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doi TEXT NOT NULL,
            decision TEXT NOT NULL CHECK (
                decision IN ('A', 'B', 'C', 'D', 'uncertain')
            ),
            notes TEXT NOT NULL DEFAULT '',
            reviewer TEXT NOT NULL DEFAULT '',
            source_final_category TEXT,
            source_final_confidence TEXT,
            source_screen_model TEXT,
            source_final_model TEXT,
            source_review_model TEXT,
            created_date TEXT NOT NULL
        )
        """)
        for col_def in [
            "source_screen_model TEXT",
            "source_final_model TEXT",
            "source_review_model TEXT",
        ]:
            self._add_column_if_missing(
                col_def, table_name="relevance_reviews",
            )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_relevance_reviews_doi_id "
            "ON relevance_reviews(doi, id DESC)"
        )
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS relevance_audit_cohorts (
            cohort TEXT PRIMARY KEY,
            sample_hash TEXT NOT NULL,
            sample_size INTEGER NOT NULL,
            population_size INTEGER,
            category TEXT,
            model_filter TEXT,
            stratify_mode TEXT,
            seed INTEGER,
            created_date TEXT NOT NULL
        )
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS relevance_audit_items (
            cohort TEXT NOT NULL,
            doi TEXT NOT NULL,
            sample_rank INTEGER NOT NULL,
            source_title TEXT,
            source_abstract TEXT,
            source_journal TEXT,
            source_publisher TEXT,
            source_paper_year TEXT,
            source_screen_category TEXT,
            source_screen_confidence TEXT,
            source_screen_reason TEXT,
            source_screen_model TEXT,
            created_date TEXT NOT NULL,
            PRIMARY KEY (cohort, doi)
        )
        """)
        self.conn.execute("""
        CREATE TABLE IF NOT EXISTS relevance_audit_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cohort TEXT NOT NULL,
            doi TEXT NOT NULL,
            decision TEXT NOT NULL CHECK (
                decision IN ('A', 'B', 'C', 'D', 'uncertain')
            ),
            notes TEXT NOT NULL DEFAULT '',
            reviewer TEXT NOT NULL DEFAULT '',
            source_screen_category TEXT,
            source_screen_confidence TEXT,
            source_screen_model TEXT,
            created_date TEXT NOT NULL
        )
        """)
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_relevance_audit_items_cohort_rank "
            "ON relevance_audit_items(cohort, sample_rank)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_relevance_audit_reviews_item_id "
            "ON relevance_audit_reviews(cohort, doi, id DESC)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_papers_relevance_review_queue "
            "ON papers(llm_relevance_status, llm_relevance_basis, "
            "llm_relevance_category, llm_relevance_confidence)"
        )
        self.conn.commit()

        self._add_column_if_missing(
            "openalex_oa_pdf INTEGER NOT NULL DEFAULT 0",
            table_name="paper_fulltext_locations",
        )
        self._add_column_if_missing(
            "request_count INTEGER", table_name="browser_backend_events",
        )
        self._add_column_if_missing(
            "delay_range TEXT", table_name="browser_backend_events",
        )
        self._add_column_if_missing(
            "backend_version TEXT", table_name="browser_backend_events",
        )
        self._add_column_if_missing(
            "response_json TEXT", table_name="browser_backend_events",
        )

        for column_definition in [
            "source_title TEXT",
            "source_abstract TEXT",
            "source_journal TEXT",
            "source_publisher TEXT",
            "source_paper_year TEXT",
        ]:
            self._add_column_if_missing(
                column_definition, table_name="relevance_audit_items",
            )

        for col_def in [
            "location_source TEXT", "route TEXT", "requested_url TEXT",
            "final_url TEXT", "http_status INTEGER", "content_type TEXT",
            "failure_kind TEXT", "details_json TEXT",
        ]:
            self._add_column_if_missing(
                col_def, table_name="fulltext_download_events",
            )

        for col_def in [
            "fallback_kind TEXT", "proxy_route TEXT", "retry_index INTEGER",
            "node_id TEXT", "switch_reason TEXT",
        ]:
            self._add_column_if_missing(
                col_def, table_name="browser_backend_events",
            )

        # ---- 迁移: 为旧数据库添加 MinerU 列 (如果不存在) ----
        # SQLite 3.35.0+ 支持 ALTER TABLE ADD COLUMN IF NOT EXISTS
        mineru_columns = [
            "mineru_parse_status TEXT DEFAULT 'pending'",
            "mineru_parse_error TEXT",
            "mineru_parse_date TEXT",
            "mineru_pdf_manual INTEGER NOT NULL DEFAULT 0",
            "mineru_defer_reason TEXT",
            "mineru_fulltext TEXT",
            "mineru_output_dir TEXT",
        ]
        for col_def in mineru_columns:
            self._add_column_if_missing(col_def)

        # ---- 迁移: OpenAlex fallback metadata columns ----
        for col_def in [
            "openalex_metadata_fetched_status TEXT DEFAULT 'pending'",
            "openalex_metadata_fetched_error TEXT",
            "openalex_metadata_fetched_date TEXT",
            "openalex_id TEXT",
            "abstract_source TEXT",
            "metadata_provenance_json TEXT",
        ]:
            self._add_column_if_missing(col_def)

        # ---- 迁移: 为旧数据库添加报告状态列 ----
        report_columns = [
            "report_status TEXT DEFAULT 'pending'",
            "report_date TEXT",
        ]
        for col_def in report_columns:
            self._add_column_if_missing(col_def)

        # ---- 迁移: Publisher Bot 阻断重试状态列 ----
        # 这些列只记录 Phase C 的反爬失败，不改变已有论文状态语义。
        for col_def in [
            "publisher_page_retry_count INTEGER DEFAULT 0",
            "publisher_page_retry_after TEXT",
            "publisher_page_failure_kind TEXT",
        ]:
            self._add_column_if_missing(col_def)

        # ---- 迁移: 为旧数据库添加发现来源列 ----
        self._add_column_if_missing("discovery_source TEXT")

        # ---- 迁移: 为旧数据库添加 LLM 相关性分类列 ----
        for col_def in [
            "llm_relevance_category TEXT",
            "llm_relevance_subfields TEXT",
        ]:
            self._add_column_if_missing(col_def)

        # ---- 迁移：摘要初筛与最终判定依据列 ----
        for col_def in [
            "llm_relevance_basis TEXT",
            "llm_relevance_model TEXT",
            "llm_relevance_review_model TEXT",
            "llm_relevance_pre_review_category TEXT",
            "relevance_screen_status TEXT DEFAULT 'pending'",
            "relevance_screen_category TEXT",
            "relevance_screen_subfields TEXT",
            "relevance_screen_confidence TEXT",
            "relevance_screen_reason TEXT",
            "relevance_screen_model TEXT",
            "relevance_screen_error TEXT",
            "relevance_screen_date TEXT",
            "relevance_screen_is_backfill INTEGER DEFAULT 0",
        ]:
            self._add_column_if_missing(col_def)
        self.conn.commit()

        self.ensure_article_filter_columns()
        # Existing databases keep their final judgement as a screening
        # snapshot; this does not trigger an LLM call or a PDF download.
        self.migrate_relevance_screen_snapshot()
        self.normalize_metadata_text()

    def ensure_article_filter_columns(self):
        """Add reversible publication decisions without rewriting existing rows."""
        for column in ("article_filter TEXT", "article_type TEXT", "article_checked REAL",
                       "accepted_until REAL", "aps_vor_checked_at REAL", "aps_vor_url TEXT"):
            self._add_column_if_missing(column)
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS article_review_html (
                sha256 TEXT PRIMARY KEY, html_gzip BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS article_reviews (
                id INTEGER PRIMARY KEY, doi TEXT NOT NULL, publisher TEXT,
                journal TEXT, title TEXT, action TEXT NOT NULL, reason TEXT NOT NULL,
                note TEXT, source TEXT NOT NULL, previous_filter TEXT,
                html_sha256 TEXT REFERENCES article_review_html(sha256),
                verification TEXT NOT NULL, sections TEXT, created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS article_reviews_doi ON article_reviews(doi, id);
        """)
        self.conn.commit()

    def _add_column_if_missing(self, column_definition, table_name="papers"):
        """Add a schema column, ignoring only duplicate-column errors.

        Parameters
        ----------
        column_definition : str
            Column name followed by its SQLite type/default declaration.
        table_name : str
            Existing table to migrate.

        Raises
        ------
        sqlite3.OperationalError
            If the migration fails for a reason other than the column already
            existing.
        """
        try:
            if table_name not in {
                    "papers", "fulltext_download_events", "relevance_reviews",
                    "relevance_audit_items", "browser_backend_events", "paper_fulltext_locations",
            }:
                raise ValueError(f"Unsupported migration table: {table_name}")
            self.conn.execute(
                f"ALTER TABLE {table_name} ADD COLUMN {column_definition}"
            )
        except sqlite3.OperationalError as error:
            if "duplicate column name" not in str(error).lower():
                raise

    def normalize_metadata_text(self) -> int:
        """Repair legacy encoded title/abstract values in the local database.

        Returns
        -------
        int
            Number of paper rows changed.  This lightweight migration is
            idempotent and makes existing rows follow the same contract as
            newly fetched metadata.
        """
        rows = self.conn.execute(
            "SELECT id, title, abstract FROM papers"
        ).fetchall()
        updates = []
        for row in rows:
            title = clean_extracted_text(row["title"]) or ""
            abstract = clean_extracted_text(row["abstract"]) or ""
            if title != (row["title"] or "") or abstract != (row["abstract"] or ""):
                updates.append((title, abstract, row["id"]))
        if updates:
            self.conn.executemany(
                "UPDATE papers SET title = ?, abstract = ? WHERE id = ?",
                updates,
            )
            self.conn.commit()
        return len(updates)

    def migrate_relevance_screen_snapshot(self):
        """Backfill screen columns from existing final relevance results."""
        # Repair snapshots created by the first migration revision, which
        # copied the final result but left the default is_backfill=0.  Exact
        # status/date equality plus a missing final basis distinguishes those
        # legacy copies from a genuinely new Phase E screen.
        self.conn.execute("""UPDATE papers
            SET relevance_screen_is_backfill = 1
            WHERE COALESCE(relevance_screen_is_backfill, 0) = 0
              AND llm_relevance_basis IS NULL
              AND relevance_screen_status IN ('success', 'skipped')
              AND relevance_screen_status = llm_relevance_status
              AND relevance_screen_date IS llm_relevance_date""")
        self.conn.execute("""UPDATE papers SET relevance_screen_status =
            CASE WHEN llm_relevance_status IN ('success', 'skipped')
                 THEN llm_relevance_status ELSE COALESCE(relevance_screen_status, 'pending') END,
            relevance_screen_category = COALESCE(relevance_screen_category, llm_relevance_category),
            relevance_screen_subfields = COALESCE(relevance_screen_subfields, llm_relevance_subfields),
            relevance_screen_confidence = COALESCE(relevance_screen_confidence, llm_relevance_confidence),
            relevance_screen_reason = COALESCE(relevance_screen_reason, llm_relevance_reason),
            relevance_screen_date = COALESCE(relevance_screen_date, llm_relevance_date),
            relevance_screen_is_backfill = 1
            WHERE (relevance_screen_status IS NULL
                   OR relevance_screen_status = 'pending')
              AND llm_relevance_status IN ('success', 'skipped')""")

        # ``abstract_fallback`` was a temporary design that allowed A/B
        # screening results into reports before full-text adjudication.  Keep
        # the screen snapshot but reopen those legacy records so E2/E3 can
        # retry them; never let a legacy abstract-only summary stand in for a
        # full-text review.
        self.conn.execute("""UPDATE papers
            SET llm_relevance_status = 'pending',
                llm_relevance_category = NULL,
                llm_relevance_subfields = NULL,
                llm_relevance_confidence = NULL,
                llm_relevance_reason = NULL,
                llm_relevance_basis = NULL,
                llm_relevance_model = NULL,
                llm_relevance_review_model = NULL,
                llm_relevance_pre_review_category = NULL,
                llm_relevance_error = NULL,
                llm_relevance_date = NULL,
                llm_summary_status = 'pending',
                llm_summary_error = NULL,
                llm_summary_date = NULL,
                llm_summary_result = NULL
            WHERE llm_relevance_basis = 'abstract_fallback'""")
        self.conn.commit()
