"""Configuration entry point for the CLI, WebUI and maintenance tools.

Import CFG once and access its attributes at use time. Runtime reloads
preserve this object. Paths and environment defaults are set at startup.
"""

import copy
import os
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv

from configuration import defaults, loaders, prompts, providers
from configuration.settings import _apply_settings as _apply_runtime_settings

# Preserve imports used by the pipeline and standalone tools.
DEFAULT_LLM_BASE_URL = defaults.DEFAULT_LLM_BASE_URL
LLM_ROLE_CONFIG_TARGETS = defaults.LLM_ROLE_CONFIG_TARGETS
_get_llm_api_key = defaults._get_llm_api_key
_apply_llm_role_settings = providers._apply_llm_role_settings
_resolve_llm_provider = providers._resolve_llm_provider
_SUMMARIES_PROMPT_FALLBACK = prompts._SUMMARIES_PROMPT_FALLBACK
build_default_prompt = prompts.build_default_prompt
build_scope_block = prompts.build_scope_block
load_email_config = loaders.load_email_config

# 从 .env 文件加载密钥（如不存在则静默跳过）
load_dotenv()


# ==================================================================
# 路径配置
# 所有路径基于 BASE_DIR（项目根目录）自动计算
# ==================================================================

# BASE_DIR = PapersCrawler/ （项目根目录，config.py 的父目录的父目录）
BASE_DIR = Path(__file__).parent.parent

# 各级目录
DATA_DIR = BASE_DIR / "data"                   # 数据根目录
CONFIG_DIR = BASE_DIR / "configs"              # 配置文件目录

# 数据库文件路径 (SQLite)
DB_PATH = DATA_DIR / "papers.db"

# 运行日志文件路径
LOG_DIR = DATA_DIR / "logs"
# Compatibility path for external callers. Entry points use logging_config and
# write date-separated files under LOG_DIR instead of this aggregate filename.
LOG_FILE_PATH = LOG_DIR / "PaperCrawler.log"

# 浏览器 Session 缓存目录（Camoufox/Cloakbrowser 持久化 Session）
# 按 publisher 分子目录，如 data/session_cached/nature/
BROWSER_SESSION_DIR = DATA_DIR / "session_cached"

# RSS XML 原始文件缓存目录
RAW_RSS_DIR = DATA_DIR / "raw" / "rss"

# 抓取的网页 HTML 保存目录（调试用）
RAW_PAGE_DIR = DATA_DIR / "raw" / "page"

# 生成的报告输出目录
REPORT_DIR = DATA_DIR / "reports"                # 报告根目录
AUTO_REPORT_DIR = DATA_DIR / "reports" / "auto"  # 自动日报目录 (Phase G 自动)
USER_REPORT_DIR = DATA_DIR / "reports" / "user"  # 用户自选报告目录 (Web UI)

# 邮件模板目录
EMAIL_TEMPLATE_DIR = BASE_DIR / "templates" / "email"
# 报告模板目录（Markdown/HTML，paper_report_generator.py 加载）
REPORT_TEMPLATE_DIR = BASE_DIR / "templates" / "report"
PUBLIC_EXPORT_DIR = Path(
    os.getenv("PUBLIC_REPORT_EXPORT_DIR", str(BASE_DIR.parent / "MySite" / ".generated" / "reports"))
)
MINERU_OUTPUT_DIR = DATA_DIR / "mineru_output"   # MinerU PDF 解析输出目录

# Web UI journal enable/disable 覆写文件
JOURNAL_OVERRIDES_PATH = DATA_DIR / "journal_overrides.json"

# 流水线运行时状态目录（跨运行持久化的小型 JSON 状态）
STATE_DIR = DATA_DIR / "state"

# Phase A-CR 上次成功运行时间戳记录文件
# 用于「智能回溯」：故障后自动按缺口补拉（封顶 CROSSREF_LOOKBACK_DAYS_MAX）
LAST_RUN_PATH = STATE_DIR / "last_run.json"

# LLM Prompt 模板目录 (configs/prompts/*.yaml)
PROMPTS_DIR = CONFIG_DIR / "prompts"


def load_settings():
    """读取运行参数。文件缺失或解析失败时返回 None。"""
    return loaders._read_yaml(CONFIG_DIR / "settings.yaml")


def load_prompt(name):
    """从 configs/prompts/{name}.yaml 加载 LLM 系统提示词。

    Parameters
    ----------
    name : str
        提示词名称（如 'summary'、'relevance'、'fix'），对应文件名。

    Returns
    -------
    str
        提示词文本。文件不存在或格式异常时返回 None。
    """
    data = loaders._read_yaml(PROMPTS_DIR / f"{name}.yaml")
    return data.get("system_prompt", "") if isinstance(data, dict) else None


def load_publishers():
    """读取期刊配置，缺失时返回空列表。"""
    data = loaders._read_yaml(CONFIG_DIR / "publishers.yaml")
    return data.get("publishers", []) if isinstance(data, dict) else []


def load_keywords():
    """读取领域定义、上下文门槛、关键词目录和排除范围。"""
    return loaders._read_keywords(CONFIG_DIR / "keywords.yaml")


def load_email_recipients():
    """
    加载邮件收件人列表。

    优先从 data/email.yaml 读取（每条 {email, name, enabled}，仅保留 enabled=true）。
    文件缺失或解析失败时回退到 SMTP_TO_ADDRS，空文件或全部禁用时返回空列表。

    Returns
    -------
    list[str]
        收件人邮箱地址列表。
    """
    recipients = loaders._read_recipients(DATA_DIR / "email.yaml")
    if recipients is None:
        return load_email_config().get("to_addrs", [])
    return recipients


CFG = defaults._build_defaults()
_CFG_DEFAULTS = copy.deepcopy(vars(CFG))


def _apply_settings(settings):
    """Apply a partial override to the live configuration."""
    _apply_runtime_settings(CFG, settings, DATA_DIR)


def _reset_config_defaults():
    """Restore the process baseline without replacing the shared namespace."""
    _publish(copy.deepcopy(_CFG_DEFAULTS))


def _publish(values):
    """Replace runtime values while keeping the imported CFG object usable."""
    current = vars(CFG)
    current.update(values)
    for stale in current.keys() - values.keys():
        del current[stale]


def reload_config():
    """从启动默认值和当前 YAML 构建配置，校验成功后更新原 CFG 对象。

    Raises
    ------
    ValueError
        Provider 或运行参数校验失败时，保留当前配置。
    """
    candidate = SimpleNamespace(**copy.deepcopy(_CFG_DEFAULTS))
    candidate.SUMMARIES_PROMPT = load_prompt("summary") or _SUMMARIES_PROMPT_FALLBACK
    _apply_runtime_settings(candidate, load_settings(), DATA_DIR)
    _publish(vars(candidate))


reload_config()


def _check_mineru_token():
    """检查 MINERU_TOKEN（JWT）是否即将过期。"""
    if not CFG.MINERU_TOKEN:
        return
    import base64
    import json as _json
    import logging
    import time
    try:
        parts = CFG.MINERU_TOKEN.split(".")
        if len(parts) != 3:
            return
        payload = parts[1]
        data = _json.loads(base64.urlsafe_b64decode(payload + "=="))
        exp = data.get("exp", 0)
        if not exp:
            return
        days_left = (exp - time.time()) / 86400
        if days_left < 7:
            logging.error(
                f"MinerU Token 将在 {days_left:.0f} 天后过期，"
                f"请立即更新，否则 MinerU 解析将失败"
            )
        elif days_left < 30:
            logging.warning(
                f"MinerU Token 将在 {days_left:.0f} 天后过期，"
                f"请及时从 https://mineru.net 更新"
            )
    except Exception:
        pass


# 注意：_check_mineru_token() 不再在模块导入时自动调用。
# 原因：logging.warning/error 会触发 logging.basicConfig() 偷装默认 handler，
# 导致入口脚本后续的 logging.basicConfig(...) 失效（root 已有 handler 时为空操作）。
# 入口脚本必须在 logging.basicConfig(...) 之后显式调用 _check_mineru_token()。


# ==================================================================
# 模块自测 (直接运行 python config.py 时触发)
# ==================================================================
if __name__ == "__main__":
    publishers = load_publishers()
    print("加载的期刊配置:")
    for publisher in publishers:
        print(f"  {publisher['name']} — {publisher['rss']}")
