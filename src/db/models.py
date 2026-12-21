"""Shared database exceptions, status values and PDF reservation results."""

from dataclasses import dataclass
from enum import Enum


class DataBaseDOINotExists(Exception):
    """DOI 在数据库中不存在时抛出。用于确保更新操作的目标记录已存在。"""


# ------------------------------------------------------------------
# 状态枚举
# ------------------------------------------------------------------

class FetchStatus(str, Enum):
    """
    处理状态枚举，字符串类型便于直接存储到 TEXT 列。

    使用示例:
        db.update_llm_summary(doi, json_str, FetchStatus.SUCCESS.value, date)
    """
    PENDING = "pending"         # 等待处理 (初始状态)
    PROCESSING = "processing"   # 正在处理中 (并发认领标记，当前未使用)
    SUCCESS = "success"         # 处理成功完成
    FAILED = "failed"           # 处理失败 (可定时重试)
    SKIPPED = "skipped"         # 因条件不满足跳过 (如关键词无命中)


@dataclass(frozen=True)
class PdfDownloadReservation:
    """Outcome and applicable count from an atomic PDF reservation."""

    status: str
    used: int | None = None
    limit: int | None = None
