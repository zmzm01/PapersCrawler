"""Public SQLite client shared by the pipeline, WebUI and maintenance tools."""

import sqlite3

from .audit import AuditMixin
from .fulltext import FulltextMixin
from .metadata import MetadataMixin
from .models import DataBaseDOINotExists, FetchStatus, PdfDownloadReservation
from .papers import PaperMixin
from .relevance import RelevanceMixin
from .reports import ReportMixin
from .schema import SchemaMixin
from .sql import (
    E2_DEFER_SQL,
    E2_FAILURE_SQL,
    E2_RECOVERY_SQL,
    E2_SCREEN_ELIGIBLE_SQL,
    EFFECTIVE_RELEVANCE_CATEGORY_SQL,
    LATEST_RELEVANCE_REVIEW_CTE,
)
from .statistics import StatisticsMixin

__all__ = [
    "E2_DEFER_SQL",
    "E2_FAILURE_SQL",
    "E2_RECOVERY_SQL",
    "E2_SCREEN_ELIGIBLE_SQL",
    "EFFECTIVE_RELEVANCE_CATEGORY_SQL",
    "LATEST_RELEVANCE_REVIEW_CTE",
    "DataBaseDOINotExists",
    "DatabaseClient",
    "FetchStatus",
    "PdfDownloadReservation",
]


class DatabaseClient(
    SchemaMixin,
    PaperMixin,
    MetadataMixin,
    RelevanceMixin,
    AuditMixin,
    FulltextMixin,
    ReportMixin,
    StatisticsMixin,
):
    """
    SQLite 数据库客户端，封装对 papers 表的所有读写操作。

    设计原则:
      - 每个流水线阶段有专用的写入方法 (insert/update_xxx)
      - 查询方法支持按状态字段筛选
      - 调用方负责检查前置条件 (如: 先检查 DOI 是否存在再插入)
      - 所有更新方法在 DOI 不存在时抛出 DataBaseDOINotExists

    使用示例:
        db = DatabaseClient("data/papers.db")
        db.init_db_papers()                              # 初始化表结构
        db.insert_rss_basicinfo(doi, title, ...)         # Phase A 写入
        papers = db.get_pendings("cr_metadata_fetched_status")  # 查待办
        db.update_crossref_metadata(doi, title, ...)     # Phase B 更新
    """

    # ---- 可安全用于动态 SQL 拼接的列名白名单 (防止 SQL 注入) ----
    _VALID_STATUS_COLUMNS = frozenset({
        "cr_metadata_fetched_status", "cr_metadata_fetched_error",
        "cr_metadata_fetched_date",
        "openalex_metadata_fetched_status", "openalex_metadata_fetched_error",
        "openalex_metadata_fetched_date",
        "publisher_page_fetched_status", "publisher_page_fetched_error",
        "publisher_page_fetched_date",
        "publisher_page_retry_count", "publisher_page_retry_after",
        "publisher_page_failure_kind",
        "llm_relevance_status", "llm_relevance_error",
        "llm_relevance_date",
        "llm_summary_status", "llm_summary_error", "llm_summary_date",
        "mineru_parse_status", "mineru_parse_error", "mineru_parse_date",
        "report_status", "report_date",
        "llm_relevance_result",  # deprecated — use llm_relevance_category
        "llm_relevance_category", "llm_relevance_subfields",
        "llm_relevance_confidence",
        "llm_relevance_reason", "llm_summary_result",
        "llm_relevance_basis", "llm_relevance_model",
        "llm_relevance_review_model", "llm_relevance_pre_review_category",
        "relevance_screen_status", "relevance_screen_error",
        "relevance_screen_date", "relevance_screen_category",
        "relevance_screen_subfields", "relevance_screen_confidence",
        "relevance_screen_reason", "relevance_screen_model",
        "relevance_screen_is_backfill",
        "mineru_fulltext", "mineru_output_dir",
    })

    @classmethod
    def _validate_column(cls, col_name):
        """检查列名是否在白名单中。

        Parameters
        ----------
        col_name : str

        Raises
        ------
        ValueError
            列名不在白名单中。
        """
        if col_name not in cls._VALID_STATUS_COLUMNS:
            raise ValueError(
                f"Invalid column name '{col_name}' — not in allowed whitelist"
            )

    def __init__(self, dbPath):
        """
        打开数据库连接。

        启用 WAL (Write-Ahead Logging) 模式:
          - 允许 WebUI 读取与 Pipeline 写入并发执行不互相阻塞
          - 同步策略降为 NORMAL（牺牲极端崩溃下的少量已提交事务换取 ~10x 写入吞吐）
          - 对所有现有读写语义透明，向后兼容

        Args:
            dbPath: SQLite 数据库文件路径 (字符串或 Path 对象)
                   文件不存在时会自动创建。
        """
        # sqlite3.Row 工厂使查询结果支持通过列名访问: row["doi"]
        self.conn = sqlite3.connect(str(dbPath))
        self.conn.row_factory = sqlite3.Row
        # 启用 WAL 模式（Write-Ahead Logging）— 写不阻塞读，
        # 适合 WebUI 频繁查询 + Pipeline 后台写入的并发场景
        self.conn.execute("PRAGMA journal_mode=WAL")
        # WAL 模式下推荐搭配 NORMAL 同步（默认 FULL 在 WAL 下过度保守）
        self.conn.execute("PRAGMA synchronous=NORMAL")

    def close(self) -> None:
        """Close the underlying SQLite connection.

        Idempotent — safe to call multiple times.
        """
        conn = getattr(self, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self.conn = None

    def __enter__(self) -> "DatabaseClient":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
