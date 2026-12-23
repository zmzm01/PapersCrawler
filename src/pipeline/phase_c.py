"""
Phase C: Publisher page scraping via a configurable anti-detect browser.
"""

import json
import logging
import random
import re
import time
from datetime import datetime, timedelta

from parsel import Selector

from article_evidence import _science_article
from common import format_error_for_record
from config import CFG
from db.database import FetchStatus
from pipeline.access import (
    AUTH_COOLDOWN_SECONDS,
    access_routes,
    fetch_article,
    launch_options,
    pause_publisher,
    publisher_cooldowns,
    publisher_paused,
)
from pipeline.article_types import _classify, _title_reason
from pipeline.base import (
    SCRAPER_MAP,
    _page_response,
    create_scraper,
    record_browser_event,
    source_proxy,
)
from sources.publisher import (
    AcceptedPaperError,
    AccessBudgetExceeded,
    ArticleNavigationError,
    ArticleNavigationTimeout,
    NonResearchPageError,
    PageParseError,
    PublisherBotBlock,
    SourceAccessDenied,
    SourceRateLimited,
)

logger = logging.getLogger(__name__)


def _limit_phase_papers(papers, processed_count, phase_limit):
    """Return the papers still allowed by the phase-wide limit.

    Parameters
    ----------
    papers : list
        Pending papers for the current publisher.
    processed_count : int
        Number of papers already selected by this Phase C invocation.
    phase_limit : int
        Maximum number for the whole phase; ``0`` means unlimited.

    Returns
    -------
    list
        A bounded view of ``papers``.
    """
    if not phase_limit:
        return papers
    remaining = max(phase_limit - processed_count, 0)
    return papers[:remaining]


def _extract_page_title(html):
    """从 HTML 中提取 <title> 内容。

    Parameters
    ----------
    html : str
        HTML 源码。

    Returns
    -------
    str
        页面标题（前 120 字符），提取失败返回空字符串。
    """
    if not isinstance(html, str):
        return ""
    match = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    return match.group(1).strip()[:120] if match else ""


def _has_bot_markers(html, page_title=""):
    """检查 HTML 中是否存在反爬挑战标记。

    覆盖以下反爬系统：
    - Cloudflare Challenge（challenge-platform、_cf_chl_opt、cf-browser-verification、
      cf-ray + 短 HTML、turnstile + challenge）
    - Radware Bot Manager（radware、bot manager）
    - Nature Client Challenge（client challenge 页面标题）
    - 通用 JS 禁用检测（javascript is disabled）

    Parameters
    ----------
    html : str
        页面 HTML 源码。
    page_title : str
        页面标题（可选），用于检测标题中的 bot 标记。

    Returns
    -------
    bool
        True 如果检测到 bot 拦截标记。
    """
    html_lower = html.lower()
    title_lower = page_title.lower()
    if (("meta-panel__type" in html or "news-article__hero__top-meta" in html)
            and "_cf_chl_opt" not in html_lower and "cf-browser-verification" not in html_lower
            and _science_article(Selector(text=html), page_title)):
        return False
    return (
        "challenge-platform" in html_lower
        or "_cf_chl_opt" in html_lower
        or "cf-browser-verification" in html_lower
        or ("cf-ray" in html_lower and len(html) < 2000)
        or ("turnstile" in html_lower and "challenge" in html_lower)
        or "radware" in html_lower
        or "bot manager" in html_lower
        or "javascript is disabled" in html_lower
        or "radware" in title_lower
        or "bot manager" in title_lower
        or "captcha" in title_lower
        or "client challenge" in title_lower
        or title_lower.strip().rstrip(".…") == "just a moment"
        or title_lower.strip().rstrip(".…") == "请稍候"
    )


def _record_publisher_failure(
        db, doi, error, status_date, failure_kind=None, retry_after=None):
    """Persist a Publisher failure with retry metadata when supported.

    The fallback keeps lightweight test doubles and third-party callers that
    implement only the historical ``update_error_message`` API compatible.

    Parameters
    ----------
    db : DatabaseClient
        Database client or compatible test double.
    doi : str
        DOI of the failed paper.
    error : str
        Human-readable failure message.
    status_date : str
        Failure timestamp.
    failure_kind : str, optional
        Stable failure class, such as ``"bot_block"``.
    retry_after : str, optional
        Earliest automatic retry timestamp.

    Returns
    -------
    int or None
        Consecutive Bot-block count when the database supports it.
    """
    recorder = getattr(db, "record_publisher_page_failure", None)
    if callable(recorder):
        return recorder(
            doi, error, status_date,
            failure_kind=failure_kind,
            retry_after=retry_after,
        )
    db.update_error_message(
        doi, "publisher_page_fetched_status", FetchStatus.FAILED.value,
        "publisher_page_fetched_error", str(error)[:500],
        "publisher_page_fetched_date", status_date,
    )
    return None


def _row_value(row, column, default=None):
    """Read a mapping-like database row while tolerating legacy test doubles."""
    if hasattr(row, "keys") and column not in row.keys():
        return default
    try:
        return row[column]
    except (KeyError, IndexError):
        return default


def phase_c_publisher(db, publishers):
    """Scrape publisher pages for abstracts and PDF links.

    Parameters
    ----------
    db : DatabaseClient
    publishers : list of dict
        Publisher configs from publishers.yaml.
        Used to check enabled/disabled status per publisher key.
    """
    logger.info("--- Phase C: Publisher page scraping ---")
    if CFG.SKIP_PHASE_C:
        logger.info("Phase C: CFG.SKIP_PHASE_C=True, skipping")
        return

    logger.info("Phase C: checking pending papers per publisher")
    # 构建已启用/禁用 publisher 集合
    all_publisher_keys = {j["publisher"] for j in publishers}
    enabled_publishers = {
        j["publisher"] for j in publishers if j.get("enabled", True)
    }

    if hasattr(type(db), "release_accepted"):
        db.release_accepted()
    if (CFG.PREFETCH_NON_RESEARCH and hasattr(db, "conn")
            and hasattr(type(db), "exclude_article")):
        excluded = _classify(db, apply=True)
        logger.info("Phase C: %d non-research records archived", len(excluded))
    processed_count = 0
    phase_limit = CFG.MAX_PAPERS_PER_PHASE

    releases = publisher_cooldowns(db)
    for publisher_key in sorted(all_publisher_keys, key=lambda key: (releases.get(key, 0), key)):
        # ── 禁用 publisher：标记已有论文为 skipped，不启动浏览器 ──
        if publisher_key not in enabled_publishers:
            disabled_papers = db.get_papers_by_status(
                "publisher_page_fetched_status", "pending",
            )
            disabled_for_pub = [
                p for p in disabled_papers
                if p["publisher"] == publisher_key
            ]
            if not disabled_for_pub:
                continue
            timestamp = str(datetime.now())
            skipped = 0
            for paper in disabled_for_pub:
                try:
                    db.update_error_message(
                        paper["doi"], "publisher_page_fetched_status",
                        FetchStatus.SKIPPED.value,
                        "publisher_page_fetched_error",
                        "Publisher disabled in publishers.yaml",
                        "publisher_page_fetched_date", timestamp,
                    )
                except Exception:
                    logger.exception("Failed to mark disabled publisher paper %s", paper["doi"])
                else:
                    skipped += 1
            logger.info(
                "Publisher %s is disabled, skipped %d papers", publisher_key, skipped,
            )
            continue

        if publisher_paused(db, publisher_key):
            logger.info("Phase C %s still cooling, leaving papers pending", publisher_key)
            continue

        # ── 检查该 publisher 是否有论文待抓取 ──
        scraper_class = SCRAPER_MAP.get(publisher_key, (None,))[0]
        should_skip_cr = (
            bool(getattr(
                CFG, "PUBLISHER_SKIP_IF_CROSSREF_ABSTRACT", True,
            ))
            and scraper_class is not None
            and getattr(
                scraper_class, "skip_phase_c_if_crossref_abstract", True,
            )
        )

        papers = db.get_pending_publisher_papers(
            publisher_key, skip_crossref_abstract=should_skip_cr,
        )

        if should_skip_cr:
            # 记录因已有 CrossRef 摘要而被过滤的论文数
            status_query = getattr(
                db, "get_papers_by_status_and_publisher", None,
            )
            if callable(status_query):
                all_for_pub = status_query(
                    "publisher_page_fetched_status", "pending", publisher_key,
                )
                if getattr(CFG, "PUBLISHER_FORCE_BOT_RETRY", False):
                    # 显式强制重试只恢复 Bot 阻断论文，不让所有已有
                    # CrossRef 摘要的论文同时失去页面短路优化。
                    pending_dois = {paper["doi"] for paper in papers}
                    bot_papers = [
                        paper for paper in all_for_pub
                        if paper["doi"] not in pending_dois
                        and (
                            _row_value(
                                paper, "publisher_page_failure_kind",
                            ) == "bot_block"
                            or "bot block" in (
                                _row_value(
                                    paper,
                                    "publisher_page_fetched_error",
                                    "",
                                ) or ""
                            ).lower()
                        )
                    ]
                    papers.extend(bot_papers)
                filtered = len(all_for_pub) - len(papers)
                if filtered:
                    logger.info(
                        f"{publisher_key}: {filtered}/{len(all_for_pub)} papers "
                        f"skipped (CrossRef has abstract)"
                    )

        papers = _limit_phase_papers(papers, processed_count, phase_limit)

        if not papers:
            continue

        if processed_count:
            time.sleep(15)
        logger.info("Processing publisher: %s (%d papers)", publisher_key, len(papers))
        processed_count += _scrape_publisher(db, publisher_key, papers)

    logger.info("Phase C done")


def _close_scraper(scraper):
    """Close one browser before starting another backend."""
    if scraper is not None:
        try:
            scraper.close()
        except Exception:
            logger.debug("Publisher scraper cleanup failed", exc_info=True)


def _scrape_publisher(db, publisher, papers, *, manual=False) -> int:
    """Return the number of papers visited before any early stop."""
    routes = access_routes("C", source_proxy(publisher))
    scraper = None
    active_route = None
    consecutive_failures = 0
    processed = 0
    try:
        for paper in papers:
            if publisher_paused(db, publisher):
                break
            processed += 1
            doi = paper["doi"]
            url = paper["page_url"]
            timestamp = str(datetime.now())
            if not url:
                _record_publisher_failure(
                    db, doi, "MissingPageURL: No publisher page URL", timestamp,
                )
                continue
            keep = _row_value(paper, "article_filter") == "keep"
            reason = _title_reason(publisher, paper["title"])
            if CFG.PREFETCH_NON_RESEARCH and not keep and reason:
                if manual:
                    logger.info("Manual retry skipped non-research title [%s]", doi)
                    return processed
                db.exclude_article(doi, reason)
                continue

            last_error = None
            bot_blocked = False
            attempted_page = False
            for index, route in enumerate(routes):
                if (
                    route.reason == "task_backend" and attempted_page
                    and not CFG.BROWSER_FALLBACK_ON_TASK_FAILURE
                ):
                    continue
                started = time.monotonic()
                budget = CFG.PHASE_C_ATTEMPT_BUDGET_SECONDS
                deadline = started + budget
                operation = "launch"
                outcome = "failed"
                failure_kind = None
                error_text = None
                try:
                    if scraper is not None:
                        scraper.source_request_count = 0
                    if active_route != route or scraper is None:
                        _close_scraper(scraper)
                        scraper = None
                        active_route = None
                        scraper = create_scraper(
                            publisher, proxy_override=route.proxy,
                            browser_backend=route.backend,
                            launch_options=launch_options(deadline),
                            profile=f"{route.name}_{route.backend}",
                        )
                        active_route = route
                        scraper.source_request_count = 0
                        operation = "prewarm"
                        prewarm_started = time.monotonic()
                        warmed = _prewarm(scraper, deadline)
                        if getattr(type(scraper), "prewarm_url", None):
                            record_browser_event(
                                db, "C", publisher, doi, operation, route.backend,
                                "failed" if warmed is False else "success",
                                failure_kind="prewarm_failed" if warmed is False else None,
                                duration_ms=round((time.monotonic() - prewarm_started) * 1000),
                                is_fallback=index > 0, fallback_kind=route.reason,
                                proxy_route=route.name, retry_index=index,
                                request_count=scraper.source_request_count,
                                response=getattr(scraper, "last_prewarm_diagnostics", None),
                            )
                            scraper.source_request_count = 0
                    operation = "page_fetch"
                    attempted_page = True
                    parsed = fetch_article(
                        scraper, url, doi, deadline, budget,
                        need_abstract=not _row_value(paper, "abstract"),
                    )
                    if CFG.POSTFETCH_NON_RESEARCH and not keep and _title_reason(publisher, parsed.title):
                        raise NonResearchPageError("Non-research page")
                    db.update_publisher_page(
                        doi, parsed.abstract or "", json.dumps(parsed.authors or [], ensure_ascii=False),
                        parsed.pdf_url or "", parsed.date or "", FetchStatus.SUCCESS.value,
                        timestamp,
                    )
                    logger.info("Publisher page OK via %s/%s: %s", route.name, route.backend, doi)
                    outcome = "success"
                    last_error = None
                    break
                except AcceptedPaperError:
                    db.defer_accepted(doi, getattr(scraper, "html", "") or "")
                    outcome = "skipped"
                    last_error = None
                    break
                except NonResearchPageError as error:
                    if keep:
                        _record_publisher_failure(
                            db, doi, "人工保留的条目无法由当前栏目解析器处理",
                            timestamp, failure_kind="parse_error",
                        )
                    elif not manual:
                        reason = str(error) if str(error).startswith("Science section: ") else "非研究栏目"
                        db.exclude_article(doi, "出版社页面 · " + reason)
                    outcome = "skipped"
                    last_error = None
                    break
                except SourceRateLimited as error:
                    pause_publisher(db, publisher, error.seconds)
                    failure_kind = "rate_limited"
                    error_text = "Publisher HTTP 429"
                    logger.warning("Phase C %s paused for %.0fs after HTTP 429", publisher, error.seconds)
                    last_error = None
                    break
                except Exception as error:
                    last_error = error
                    html = getattr(scraper, "html", "") or ""
                    blocked = isinstance(error, PublisherBotBlock) or (
                        operation == "page_fetch"
                        and _has_bot_markers(html, _extract_page_title(html))
                    )
                    bot_blocked = bot_blocked or blocked
                    failure_kind = (
                        "bot_block" if blocked else
                        "launch_error" if operation == "launch"
                        and not isinstance(error, SourceAccessDenied)
                        else _page_failure_kind(error)
                    )
                    error_text = format_error_for_record(error)
                    logger.info(
                        "Phase C %s via %s/%s failed [%s]: %s",
                        operation, route.name, route.backend, doi, error_text,
                    )
                    save = getattr(scraper, "_save_error_html", None)
                    if operation == "page_fetch" and callable(save):
                        _save_snapshot(save, url, doi)
                    if blocked:
                        pause_publisher(db, publisher, CFG.PUBLISHER_BOT_RETRY_COOLDOWN_HOURS * 3600)
                        break
                    if isinstance(error, SourceAccessDenied):
                        pause_publisher(db, publisher, AUTH_COOLDOWN_SECONDS)
                        break
                    if isinstance(error, (AccessBudgetExceeded, PageParseError)):
                        break
                finally:
                    response = None
                    if operation == "prewarm":
                        response = getattr(scraper, "last_prewarm_diagnostics", None)
                    elif operation == "page_fetch":
                        response = _page_response(scraper)
                    record_browser_event(
                        db, "C", publisher, doi, operation, route.backend, outcome,
                        failure_kind=failure_kind, error=error_text,
                        duration_ms=round((time.monotonic() - started) * 1000),
                        is_fallback=index > 0, fallback_kind=route.reason,
                        proxy_route=route.name, retry_index=index,
                        request_count=getattr(scraper, "source_request_count", 0),
                        response=response if isinstance(response, dict) else None,
                    )

            if last_error is None:
                consecutive_failures = 0
            else:
                _finish_failure(db, doi, timestamp, last_error, bot_blocked)
                consecutive_failures += 1
                if _page_failure_kind(last_error) == "proxy_connection":
                    logger.warning("Phase C %s: proxy unavailable, remaining papers pending", publisher)
                    break
                if consecutive_failures >= CFG.PUBLISHER_MAX_CONSECUTIVE_FAILURES:
                    logger.warning(
                        "Publisher %s: stopping remaining article page access for this run "
                        "after %d consecutive article page failures",
                        publisher, consecutive_failures,
                    )
                    break
            if manual or processed == len(papers) or publisher_paused(db, publisher):
                break
            time.sleep(random.uniform(CFG.PUBLISHER_PAGE_DELAY_MIN, CFG.PUBLISHER_PAGE_DELAY_MAX))
    finally:
        _close_scraper(scraper)
    return processed


def _prewarm(scraper, deadline):
    """Prewarm a newly opened browser inside the route deadline."""
    scraper._paper_deadline = deadline
    try:
        return scraper.prewarm()
    except (SourceRateLimited, PublisherBotBlock, SourceAccessDenied):
        raise
    except Exception:
        logger.debug("Publisher prewarm failed", exc_info=True)
        return False
    finally:
        scraper._paper_deadline = None


def _save_snapshot(save, url, doi):
    try:
        save(url, f"phaseC_fail_{doi}")
    except Exception:
        logger.debug("Could not save Phase C failure snapshot", exc_info=True)


def _finish_failure(db, doi, timestamp, error, bot_blocked):
    """Store the final article failure and apply the existing bot policy."""
    failure_kind = (
        "bot_block" if bot_blocked else
        _page_failure_kind(error)
    )
    retry_after = None
    if bot_blocked:
        retry_after = str(datetime.now() + timedelta(hours=CFG.PUBLISHER_BOT_RETRY_COOLDOWN_HOURS))
    count = _record_publisher_failure(
        db, doi, format_error_for_record(error), timestamp,
        failure_kind=failure_kind, retry_after=retry_after,
    )
    logger.warning("Phase C scrape failed [%s]: %s", doi, format_error_for_record(error))
    if bot_blocked:
        if count is not None and count >= CFG.PUBLISHER_BOT_MAX_RETRIES:
            logger.warning("Publisher Bot block quarantined [%s] after %d failures", doi, count)
        else:
            logger.info("Publisher Bot block cooldown [%s] until %s", doi, retry_after)


def _page_failure_kind(error):
    if isinstance(error, SourceAccessDenied):
        return "auth_required"
    if isinstance(error, ArticleNavigationTimeout):
        return "navigation_timeout"
    if isinstance(error, ArticleNavigationError):
        if str(error).startswith("Proxy connection failed"):
            return "proxy_connection"
        return "navigation_failed"
    if isinstance(error, AccessBudgetExceeded):
        return "access_budget"
    if isinstance(error, PageParseError):
        return "parse_error"
    return type(error).__name__
