"""Construct independent runtime defaults from the startup environment."""

import os
from types import SimpleNamespace

from common import LLM_PROTOCOL_OPENAI_CHAT, build_llm_endpoint_url

from .prompts import _SUMMARIES_PROMPT_FALLBACK


def _get_llm_api_key() -> str:
    """Read the provider-agnostic LLM key with legacy fallback support."""
    return os.getenv("LLM_API_KEY") or os.getenv("DEEPSEEK_API_KEY", "")


LLM_ROLE_CONFIG_TARGETS = {
    "relevance": "LLM_API_CONFIG_DICT_RELE",
    "relevance_escalation": "LLM_API_CONFIG_DICT_RELE_ESCALATION",
    "fulltext_relevance": "LLM_API_CONFIG_DICT_FULLTEXT",
    "summary": "LLM_API_CONFIG_DICT_SUMM",
    "formula": "LLM_API_CONFIG_DICT_FORMULA",
}


DEFAULT_LLM_BASE_URL = "https://api.deepseek.com"


def _role_defaults(runtime, model, thinking, timeout=300, **options):
    """Create a separate mutable dictionary for each LLM role."""
    return {
        "api_url": build_llm_endpoint_url(runtime.LLM_BASE_URL),
        "api_key": runtime.LLM_API_KEY,
        "model": model,
        "protocol": LLM_PROTOCOL_OPENAI_CHAT,
        "thinking": thinking,
        **options,
        "timeout": timeout,
        "retry_max_attempts": 3,
        "retry_backoff_max_seconds": 30,
    }


def _build_defaults():
    """Capture environment-backed defaults after the entry point loads dotenv."""
    runtime = SimpleNamespace()
    # ---------- HTTP 请求 ----------
    runtime.REQUEST_TIMEOUT = 30

    # ---------- CrossRef API ----------
    runtime.CROSSREF_MAILTO = os.getenv("CROSSREF_MAILTO", "your_email@example.com")

    # ---------- OpenAlex API fallback ----------
    runtime.OPENALEX_ENABLED = True
    runtime.OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
    runtime.OPENALEX_MAX_CONCURRENCY = 4
    runtime.OPENALEX_REQUESTS_PER_SECOND = 8
    runtime.OPENALEX_TIMEOUT = 30
    runtime.OPENALEX_MAX_ATTEMPTS = 3
    runtime.OPENALEX_BACKOFF_MAX_SECONDS = 30

    # ---------- MinerU ----------
    runtime.MINERU_TOKEN = os.getenv("MINERU_TOKEN", "")

    # ---------- ntfy final run summary ----------
    # The endpoint, topic, and token remain environment-only. The topic acts like
    # a password on public ntfy servers and must not be placed in YAML.
    runtime.NTFY_BASE_URL = os.getenv("NTFY_BASE_URL", "https://ntfy.sh")
    runtime.NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")
    runtime.NTFY_TOKEN = os.getenv("NTFY_TOKEN", "")
    runtime.NTFY_ENABLED = False
    runtime.NTFY_TIMEOUT = 10
    runtime.NTFY_TITLE = "PapersCrawler 运行汇总"
    runtime.NTFY_PRIORITY = "default"

    # ---------- Multi-protocol LLM API ----------
    runtime.LLM_BASE_URL = os.getenv("LLM_BASE_URL") or DEFAULT_LLM_BASE_URL
    runtime.LLM_MODEL_LIST_URL = os.getenv("LLM_MODEL_LIST", "").strip()
    runtime.LLM_API_KEY = _get_llm_api_key()
    runtime.LLM_ACTIVE_PROVIDER = "legacy"
    runtime.LLM_API_CONFIG_DICT_RELE = _role_defaults(runtime, "deepseek-v4-flash", "disabled")
    runtime.LLM_API_CONFIG_DICT_RELE_ESCALATION = _role_defaults(
        runtime, "deepseek-v4-pro", "enabled"
    )
    runtime.LLM_API_CONFIG_DICT_FULLTEXT = _role_defaults(
        runtime, "deepseek-v4-flash", "enabled"
    )
    runtime.LLM_API_CONFIG_DICT_SUMM = _role_defaults(runtime, "deepseek-v4-pro", "enabled")
    runtime.LLM_API_CONFIG_DICT_FORMULA = _role_defaults(
        runtime,
        "deepseek-v4-flash",
        "disabled",
        timeout=120,
        max_tokens=4096,
    )
    runtime.SUMMARIES_PROMPT = _SUMMARIES_PROMPT_FALLBACK

    # ---------- 阶段开关 ----------
    runtime.SKIP_PHASE_A_RSS = False
    runtime.SKIP_PHASE_A_CR = False
    runtime.SKIP_PHASE_B = False
    runtime.SKIP_PHASE_C = False
    runtime.SKIP_PHASE_E = False
    runtime.SKIP_PHASE_E2 = False
    runtime.SKIP_PHASE_E3 = False
    runtime.SKIP_PHASE_F = False
    runtime.SKIP_PHASE_G = False
    runtime.SKIP_PHASE_H = True
    runtime.LLM_CONCURRENT_MAX = 20
    runtime.FORMULA_FIX_CONCURRENT_MAX = 10
    runtime.FORMULA_FIX_MAX_REPAIR_ROUNDS = 1
    runtime.LLM_CIRCUIT_BREAKER_THRESHOLD = 5
    runtime.RELEVANCE_ESCALATION_ENABLED = False
    runtime.RELEVANCE_ESCALATION_TRANSITIONS = frozenset(
        {
            "A->C",
            "A->D",
            "B->C",
            "B->D",
            "C->A",
            "C->B",
            "D->A",
            "D->B",
        }
    )

    # ---------- 流水线参数 ----------
    # 日常回溯天数（默认 1 天，与「每日增量」语义一致）
    runtime.CROSSREF_LOOKBACK_DAYS = 1
    # 智能回溯硬上限：故障补漏时实际回溯不超过此值
    # 实际回溯 = min(CROSSREF_LOOKBACK_DAYS, today - last_successful_run)
    runtime.CROSSREF_LOOKBACK_DAYS_MAX = 7
    runtime.MAX_PAPERS_PER_PHASE = 0
    runtime.SKIP_NATURE_NEWS = True

    # ---------- 非研究论文检测 ----------
    runtime.SCIENCE_TYPE_LOOKUP = True
    runtime.PREFETCH_NON_RESEARCH = True
    runtime.POSTFETCH_NON_RESEARCH = True
    runtime.GENERATE_EXPLAINED_HTML = True
    # C 类进入总结队列和自动报告的入库启用日期。
    runtime.REPORT_ADJACENT_OBSERVATION_SINCE = "2026-09-07"
    runtime.NON_RESEARCH_KEYWORDS = [
        "erratum",
        "author correction:",
        "publisher correction:",
        "comment on",
        "response to",
        "publisher's note",
        "announcement:",
    ]

    # ---------- 爬虫参数 ----------
    runtime.PUBLISHER_PAGE_DELAY_MIN = 3
    runtime.PUBLISHER_PAGE_DELAY_MAX = 5
    # Standalone diagnostics retain their own page timeout.
    runtime.PUBLISHER_PAPER_BUDGET_SECONDS = 180
    runtime.PHASE_C_ATTEMPT_BUDGET_SECONDS = 60
    runtime.PDF_BROWSER_ONLY_PUBLISHERS = ()
    runtime.DAILY_COOLDOWN_WAIT_SECONDS = 0
    runtime.PHASE_E2_PAGE_ATTEMPT_BUDGET_SECONDS = 90
    runtime.PHASE_E2_DOWNLOAD_ATTEMPT_BUDGET_SECONDS = 120
    runtime.PUBLISHER_PREWARM_BUDGET_SECONDS = 30
    runtime.PUBLISHER_NAVIGATION_TIMEOUT_SECONDS = 30
    runtime.PUBLISHER_MAX_CONSECUTIVE_FAILURES = 3
    # Cloudflare challenge 页处理：检测到「请稍候…」等挑战页后，reload 的次数上限
    # （reload 时持久化 context 中已写入 cf_clearance cookie，可直接放行）。
    runtime.PUBLISHER_CHALLENGE_MAX_RELOADS = 2
    # reload 后等待时长（毫秒），用于等 Cloudflare 完成验证并返回真实页面。
    runtime.PUBLISHER_CHALLENGE_RELOAD_WAIT_MS = 45000
    runtime.PUBLISHER_PROXY = {
        "optica": {"server": "http://127.0.0.1:10808"},
    }
    runtime.PUBLISHER_FALLBACK_PROXY_URL = ""
    runtime.PHASE_C_POOL = {"enabled": False}
    runtime.BROWSER_PRIMARY_BACKEND = "camoufox"
    runtime.BROWSER_FALLBACK_BACKEND = "cloakbrowser"
    runtime.BROWSER_FALLBACK_ON_TASK_FAILURE = True
    # Publisher 页面已有 CrossRef 摘要时直接跳过 Phase C。出版商仍可通过
    # Scraper 类属性显式关闭该优化（例如页面摘要是唯一可靠来源的站点）。
    runtime.PUBLISHER_SKIP_IF_CROSSREF_ABSTRACT = True
    # Bot Manager/验证码失败不应在每次 daily 运行中重复消耗浏览器时间。
    runtime.PUBLISHER_BOT_RETRY_COOLDOWN_HOURS = 72
    runtime.PUBLISHER_BOT_MAX_RETRIES = 3
    # CLI 运行时临时覆盖：只让明确标记为 Bot 阻断的待办论文绕过摘要短路。
    runtime.PUBLISHER_FORCE_BOT_RETRY = False

    # ---------- LLM 公式修复 ----------
    runtime.SKIP_FORMULA_FIX = False
    runtime.FORCE_FORMULA_FIX = False

    # ---------- 邮件模板 ----------
    runtime.EMAIL_TEMPLATE_DEFAULT = "default"
    runtime.EMAIL_TEMPLATE_NAME = "default"
    runtime.FULLTEXT_DOWNLOAD_DAILY_MAX = 3
    runtime.FULLTEXT_DOWNLOAD_PUBLISHER_MAX = 2
    runtime.FULLTEXT_DOWNLOAD_DELAY_MIN = 30
    runtime.FULLTEXT_DOWNLOAD_DELAY_MAX = 90
    runtime.FULLTEXT_RELEVANCE_MAX_CHARS = 60000
    return runtime
