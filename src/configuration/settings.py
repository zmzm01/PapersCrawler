"""Apply pipeline, source and delivery options to a runtime namespace."""

import logging
import os

from .providers import _apply_provider


def _apply_settings(runtime, settings, data_dir):
    """Apply settings in startup order to the supplied namespace."""
    if not settings:
        return
    _apply_provider(runtime, settings)
    _apply_pipeline(runtime, settings)
    _apply_download(runtime, settings)
    _apply_openalex(runtime, settings)
    _apply_source_access(runtime, settings)
    _apply_formula(runtime, settings.get("formula_fix", {}))
    _apply_email(runtime, settings, data_dir)


def _apply_pipeline(runtime, settings):
    skip = settings.get("skip_phases", {})
    for phase in ("A_RSS", "A_CR", "B", "C", "E", "E2", "E3", "F", "G", "H"):
        if phase in skip:
            setattr(runtime, f"SKIP_PHASE_{phase}", skip[phase])

    # ntfy only publishes the one final summary assembled by the CLI.
    ntfy_cfg = settings.get("ntfy", {})
    runtime.NTFY_ENABLED = bool(ntfy_cfg.get("enabled", runtime.NTFY_ENABLED))
    runtime.NTFY_TIMEOUT = ntfy_cfg.get("timeout_seconds", runtime.NTFY_TIMEOUT)
    runtime.NTFY_TITLE = str(ntfy_cfg.get("title", runtime.NTFY_TITLE))
    runtime.NTFY_PRIORITY = str(ntfy_cfg.get("priority", runtime.NTFY_PRIORITY))

    # 流水线参数
    pipeline = settings.get("pipeline", {})
    runtime.CROSSREF_LOOKBACK_DAYS = pipeline.get(
        "crossref_lookback_days", runtime.CROSSREF_LOOKBACK_DAYS
    )
    runtime.CROSSREF_LOOKBACK_DAYS_MAX = pipeline.get(
        "crossref_lookback_days_max", runtime.CROSSREF_LOOKBACK_DAYS_MAX
    )
    runtime.MAX_PAPERS_PER_PHASE = pipeline.get(
        "max_papers_per_phase", runtime.MAX_PAPERS_PER_PHASE
    )
    runtime.SKIP_NATURE_NEWS = pipeline.get("skip_nature_news", runtime.SKIP_NATURE_NEWS)
    runtime.SCIENCE_TYPE_LOOKUP = bool(pipeline.get("science_type_lookup", True))
    runtime.PREFETCH_NON_RESEARCH = pipeline.get(
        "prefetch_non_research", runtime.PREFETCH_NON_RESEARCH
    )
    runtime.POSTFETCH_NON_RESEARCH = pipeline.get(
        "postfetch_non_research", runtime.POSTFETCH_NON_RESEARCH
    )
    runtime.GENERATE_EXPLAINED_HTML = pipeline.get(
        "generate_explained_html", runtime.GENERATE_EXPLAINED_HTML
    )
    runtime.REPORT_ADJACENT_OBSERVATION_SINCE = str(
        pipeline.get(
            "report_adjacent_observation_since",
            runtime.REPORT_ADJACENT_OBSERVATION_SINCE,
        )
    ).strip()
    runtime.NON_RESEARCH_KEYWORDS = pipeline.get(
        "non_research_keywords", runtime.NON_RESEARCH_KEYWORDS
    )


def _apply_download(runtime, settings):
    download = settings.get("fulltext_download", {})
    browser_only = download.get("browser_only_publishers", [])
    runtime.PDF_BROWSER_ONLY_PUBLISHERS = (
        tuple(browser_only) if isinstance(browser_only, list) else ()
    )
    runtime.DAILY_COOLDOWN_WAIT_SECONDS = max(
        0,
        min(3600, int(download.get("daily_cooldown_wait_seconds", 0))),
    )
    runtime.FULLTEXT_DOWNLOAD_DAILY_MAX = download.get(
        "daily_max", runtime.FULLTEXT_DOWNLOAD_DAILY_MAX
    )
    runtime.FULLTEXT_DOWNLOAD_PUBLISHER_MAX = download.get(
        "publisher_daily_max", runtime.FULLTEXT_DOWNLOAD_PUBLISHER_MAX
    )
    runtime.FULLTEXT_DOWNLOAD_DELAY_MIN = download.get(
        "delay_min_seconds", runtime.FULLTEXT_DOWNLOAD_DELAY_MIN
    )
    runtime.FULLTEXT_DOWNLOAD_DELAY_MAX = download.get(
        "delay_max_seconds", runtime.FULLTEXT_DOWNLOAD_DELAY_MAX
    )


def _apply_openalex(runtime, settings):
    openalex = settings.get("openalex", {})
    runtime.OPENALEX_ENABLED = bool(openalex.get("enabled", runtime.OPENALEX_ENABLED))
    runtime.OPENALEX_API_KEY = str(
        openalex.get(
            "api_key",
            runtime.OPENALEX_API_KEY,
        )
        or os.getenv("OPENALEX_API_KEY", "")
    ).strip()
    runtime.OPENALEX_MAX_CONCURRENCY = max(
        1,
        int(openalex.get("max_concurrency", runtime.OPENALEX_MAX_CONCURRENCY)),
    )
    runtime.OPENALEX_REQUESTS_PER_SECOND = max(
        0.1,
        float(
            openalex.get(
                "requests_per_second",
                runtime.OPENALEX_REQUESTS_PER_SECOND,
            )
        ),
    )
    runtime.OPENALEX_TIMEOUT = max(
        1,
        int(openalex.get("timeout_seconds", runtime.OPENALEX_TIMEOUT)),
    )
    runtime.OPENALEX_MAX_ATTEMPTS = max(
        1,
        int(openalex.get("max_attempts", runtime.OPENALEX_MAX_ATTEMPTS)),
    )
    runtime.OPENALEX_BACKOFF_MAX_SECONDS = max(
        0,
        float(
            openalex.get(
                "backoff_max_seconds",
                runtime.OPENALEX_BACKOFF_MAX_SECONDS,
            )
        ),
    )


def _apply_source_access(runtime, settings):
    # Source access 参数。``publisher`` 为迁移前的旧键，保留读取兼容，
    # 以免现有部署升级后丢失访问路由；新配置应使用 ``source_access``。
    source_access = settings.get("source_access")
    if source_access is None:
        source_access = settings.get("publisher", {})
        if source_access:
            logging.getLogger("config").warning(
                "Deprecated settings key 'publisher'; use 'source_access' instead"
            )
    if not isinstance(source_access, dict):
        source_access = {}

    runtime.PUBLISHER_PAGE_DELAY_MIN = source_access.get(
        "page_delay_min", runtime.PUBLISHER_PAGE_DELAY_MIN
    )
    runtime.PUBLISHER_PAGE_DELAY_MAX = source_access.get(
        "page_delay_max", runtime.PUBLISHER_PAGE_DELAY_MAX
    )
    for key, attribute in (
        ("phase_c_attempt_budget_seconds", "PHASE_C_ATTEMPT_BUDGET_SECONDS"),
        ("phase_e2_page_attempt_budget_seconds", "PHASE_E2_PAGE_ATTEMPT_BUDGET_SECONDS"),
        (
            "phase_e2_download_attempt_budget_seconds",
            "PHASE_E2_DOWNLOAD_ATTEMPT_BUDGET_SECONDS",
        ),
        ("prewarm_budget_seconds", "PUBLISHER_PREWARM_BUDGET_SECONDS"),
        ("navigation_timeout_seconds", "PUBLISHER_NAVIGATION_TIMEOUT_SECONDS"),
    ):
        setattr(
            runtime,
            attribute,
            max(1, int(source_access.get(key, getattr(runtime, attribute)))),
        )
    runtime.PUBLISHER_MAX_CONSECUTIVE_FAILURES = source_access.get(
        "max_consecutive_failures", runtime.PUBLISHER_MAX_CONSECUTIVE_FAILURES
    )
    runtime.PUBLISHER_CHALLENGE_MAX_RELOADS = source_access.get(
        "challenge_max_reloads", runtime.PUBLISHER_CHALLENGE_MAX_RELOADS
    )
    runtime.PUBLISHER_CHALLENGE_RELOAD_WAIT_MS = source_access.get(
        "challenge_reload_wait_ms", runtime.PUBLISHER_CHALLENGE_RELOAD_WAIT_MS
    )
    cfg_proxy = source_access.get("routes", source_access.get("proxy"))
    if cfg_proxy is not None:
        if not isinstance(cfg_proxy, dict) or any(
            not isinstance(route, dict) or not route.get("server")
            for route in cfg_proxy.values()
        ):
            raise ValueError("source_access.routes entries must contain a proxy server")
        runtime.PUBLISHER_PROXY = cfg_proxy
    for legacy_key in ("paper_budget_seconds", "phase_c_pool"):
        if legacy_key in source_access:
            logging.getLogger("config").warning(
                "source_access.%s no longer controls production retries; "
                "use the phase attempt budgets and source routes",
                legacy_key,
            )
    fallback_proxy_url = source_access.get(
        "fallback_proxy_url",
        runtime.PUBLISHER_FALLBACK_PROXY_URL,
    )
    runtime.PUBLISHER_FALLBACK_PROXY_URL = str(fallback_proxy_url or "").strip()
    runtime.PHASE_C_POOL = source_access.get("phase_c_pool", {"enabled": False})
    browser_cfg = source_access.get("browser", {})
    if not isinstance(browser_cfg, dict):
        raise ValueError("source_access.browser must be a mapping")
    supported_backends = {"camoufox", "cloakbrowser"}
    primary_backend = (
        str(
            browser_cfg.get(
                "primary",
                runtime.BROWSER_PRIMARY_BACKEND,
            )
        )
        .strip()
        .lower()
    )
    fallback_backend = (
        str(
            browser_cfg.get(
                "fallback",
                runtime.BROWSER_FALLBACK_BACKEND,
            )
        )
        .strip()
        .lower()
    )
    if primary_backend not in supported_backends:
        raise ValueError(f"Unsupported primary browser backend: {primary_backend}")
    if fallback_backend not in supported_backends:
        raise ValueError(f"Unsupported fallback browser backend: {fallback_backend}")
    runtime.BROWSER_PRIMARY_BACKEND = primary_backend
    runtime.BROWSER_FALLBACK_BACKEND = fallback_backend
    runtime.BROWSER_FALLBACK_ON_TASK_FAILURE = bool(
        browser_cfg.get(
            "fallback_on_task_failure",
            runtime.BROWSER_FALLBACK_ON_TASK_FAILURE,
        )
    )
    runtime.PUBLISHER_SKIP_IF_CROSSREF_ABSTRACT = bool(
        source_access.get(
            "skip_if_crossref_abstract",
            runtime.PUBLISHER_SKIP_IF_CROSSREF_ABSTRACT,
        )
    )
    runtime.PUBLISHER_BOT_RETRY_COOLDOWN_HOURS = max(
        1,
        int(
            source_access.get(
                "bot_retry_cooldown_hours",
                runtime.PUBLISHER_BOT_RETRY_COOLDOWN_HOURS,
            )
        ),
    )
    runtime.PUBLISHER_BOT_MAX_RETRIES = max(
        1,
        int(source_access.get("bot_max_retries", runtime.PUBLISHER_BOT_MAX_RETRIES)),
    )


def _apply_formula(runtime, formula_cfg):
    # 公式修复
    runtime.FORMULA_FIX_CONCURRENT_MAX = max(
        1,
        int(
            formula_cfg.get(
                "concurrent_max",
                runtime.FORMULA_FIX_CONCURRENT_MAX,
            )
        ),
    )
    runtime.FORMULA_FIX_MAX_REPAIR_ROUNDS = max(
        1,
        int(
            formula_cfg.get(
                "max_repair_rounds",
                runtime.FORMULA_FIX_MAX_REPAIR_ROUNDS,
            )
        ),
    )
    runtime.SKIP_FORMULA_FIX = formula_cfg.get(
        "skip",
        runtime.SKIP_FORMULA_FIX,
    )
    runtime.FORCE_FORMULA_FIX = formula_cfg.get(
        "force",
        runtime.FORCE_FORMULA_FIX,
    )


def _apply_email(runtime, settings, data_dir):
    # 邮件模板配置
    email_cfg = settings.get("email", {})
    email_default = email_cfg.get("template", "default")
    runtime.EMAIL_TEMPLATE_DEFAULT = email_default
    email_override = data_dir / "email_template_override.txt"
    if email_override.exists():
        runtime.EMAIL_TEMPLATE_NAME = email_override.read_text(encoding="utf-8").strip()
    else:
        runtime.EMAIL_TEMPLATE_NAME = email_default
