"""
Phase E2: MinerU PDF full-text parsing.
"""

import inspect
import logging
import random
import time
from datetime import datetime
from io import BytesIO
from urllib.parse import urlsplit

from common import format_error_for_record
from config import BROWSER_SESSION_DIR, CFG, MINERU_OUTPUT_DIR
from db.database import FetchStatus
from local_pdf import is_valid_pdf_file as _is_valid_pdf_file
from local_pdf import is_valid_pdf_stream, pdf_directory_name, store_pdf_if_missing
from pipeline.access import (
    AUTH_COOLDOWN_SECONDS,
    access_routes,
    fetch_article,
    launch_options,
    pause_publisher,
    publisher_cooldowns,
    publisher_paused,
)
from pipeline.base import (
    SCRAPER_MAP,
    _page_response,
    record_browser_event,
    source_proxy,
)
from pipeline.run_history import record_phase_issue
from processors.mineru_paper_parser import MinerUParser
from sources.fulltext import eligible_oa_pdf, is_probable_pdf_url, resolve_candidates
from sources.open_pdf import fetch_open_pdf
from sources.openalex import (
    OpenAlexAccessDenied,
    OpenAlexClient,
    OpenAlexNotFoundError,
    OpenAlexRateLimited,
)
from sources.publisher import (
    AcceptedPaperError,
    AccessBudgetExceeded,
    ArticleNavigationError,
    ArticleNavigationTimeout,
    BasePublisherScraper,
    NonResearchPageError,
    PageParseError,
    PublisherBotBlock,
    SourceAccessDenied,
    SourceRateLimited,
    _diagnostic_url,
)

logger = logging.getLogger(__name__)

OA_MISS_SECONDS = 7 * 24 * 3600
PUBLISHER_DOMAINS = {
    "aip": ("aip.org", "scitation.org"),
    "aps": ("aps.org",),
    "cambridge": ("cambridge.org",),
    "iop": ("iop.org",),
    "nature": ("nature.com",),
    "optica": ("optica.org", "osa.org"),
    "science": ("science.org", "sciencemag.org"),
}


class MissingPdfCandidate(PageParseError):
    """No eligible PDF address has been discovered for the paper."""


def _reserve_pdf_download(db, paper):
    """Reserve a PDF download or log why this attempt was deferred."""
    doi = paper["doi"]
    publisher = paper["publisher"]
    reservation = db.reserve_fulltext_download(
        doi, publisher, CFG.FULLTEXT_DOWNLOAD_DAILY_MAX,
        CFG.FULLTEXT_DOWNLOAD_PUBLISHER_MAX,
    )
    if reservation.status == "reserved":
        return True
    paper["_defer_reason"] = reservation.status
    _log_pdf_deferral(doi, publisher, reservation)
    return False


def _log_pdf_deferral(doi, publisher, reservation):
    if reservation.status == "already_reserved":
        logger.info("Phase E2 PDF download deferred [%s]: DOI already reserved today", doi)
    else:
        scope = (
            "overall" if reservation.status == "daily_limit"
            else f"publisher {publisher}"
        )
        logger.info(
            "Phase E2 PDF download deferred [%s]: %s daily PDF download count "
            "limit reached (%s/%s attempts reserved)",
            doi, scope, reservation.used, reservation.limit,
        )


class _DownloadBrowser:
    """Keep at most one browser open for a publisher."""

    def __init__(self, publisher, scraper_class):
        self.directory = BROWSER_SESSION_DIR / "mineru_download" / publisher
        self.publisher = publisher
        self.scraper_class = scraper_class
        self.scraper = None
        self.route = None

    def open(self, route, deadline):
        if self.scraper is not None and self.route == route:
            return self.scraper
        self.close()
        directory = self.directory / f"{route.name}_{route.backend}"
        directory.mkdir(parents=True, exist_ok=True)
        scraper = self.scraper_class(directory)
        scraper.browser_only_pdf = self.publisher in CFG.PDF_BROWSER_ONLY_PUBLISHERS
        scraper.browser_launch_options = launch_options(deadline)
        try:
            parameters = inspect.signature(scraper.start_browser).parameters
            if "backend" in parameters:
                scraper.start_browser(route.proxy, backend=route.backend)
            else:
                scraper.start_browser(route.proxy)
        except Exception:
            _close_downloader(scraper)
            raise
        self.scraper, self.route = scraper, route
        return scraper

    def close(self):
        _close_downloader(self.scraper)
        self.scraper, self.route = None, None


def _close_downloader(scraper):
    if scraper is not None:
        try:
            scraper.close()
        except Exception:
            logger.debug("E2 browser cleanup failed", exc_info=True)


def _failure_kind(error):
    """Classify a download error for audit and future retry policy."""
    if isinstance(error, SourceRateLimited):
        return "rate_limited"
    if isinstance(error, AccessBudgetExceeded):
        return "access_budget"
    if isinstance(error, MissingPdfCandidate):
        return "no_eligible_pdf"
    if isinstance(error, ArticleNavigationTimeout):
        return "navigation_timeout"
    if isinstance(error, ArticleNavigationError):
        return "navigation_failed"
    if isinstance(error, PublisherBotBlock):
        return "bot_block"
    if isinstance(error, SourceAccessDenied):
        return "auth_required"
    if isinstance(error, AcceptedPaperError):
        return "not_yet_published"
    if isinstance(error, NonResearchPageError):
        return "non_research"
    message = str(error).lower()
    if "bot block" in message or "captcha" in message:
        return "bot_block"
    if "accepted paper" in message or "not_yet_published" in message:
        return "not_yet_published"
    if "403" in message or "401" in message or "login" in message:
        return "auth_required"
    if "429" in message or "rate limited" in message:
        return "rate_limited"
    if "timeout" in message:
        return "timeout"
    if "invalid pdf" in message or "未返回有效 pdf" in message:
        return "invalid_pdf"
    return "download_error"


def _select_download_candidates(candidates, publisher_pdf_url):
    """Select candidates that are safe to pass to the PDF transport.

    The stored publisher PDF remains authoritative even when its endpoint
    has an unusual URL shape. Other metadata must identify a PDF endpoint.

    Parameters
    ----------
    candidates : list of dict
        Full-text candidates returned by ``resolve_candidates``.
    publisher_pdf_url : str or None
        PDF URL already present on the paper row or obtained from the page.

    Returns
    -------
    list of dict
        Candidates suitable for the PDF download loop.
    """
    direct = [
        candidate for candidate in candidates or ()
        if candidate.get("source") != "openalex" and not candidate.get("verified_oa")
        and _hostname(candidate["url"])
        and (
            candidate["url"] == publisher_pdf_url
            or is_probable_pdf_url(candidate["url"])
        )
    ]
    return sorted(direct, key=lambda item: item["url"] != publisher_pdf_url)


def _save_e2_error_html(downloader, url, doi, operation):
    """Best-effort save of the current page after an E2 access failure.

    The snapshot is diagnostic only.  A missing or unavailable page must not
    replace the original download/parse exception or interrupt other papers.

    Parameters
    ----------
    downloader : BasePublisherScraper
        Active E2 scraper or a compatible test double.
    url : str
        URL associated with the failed operation.
    doi : str
        DOI used to identify the failing paper in the filename.
    operation : str
        Short operation label such as ``pdf_download``.

    Returns
    -------
    bool
        Whether the scraper reported that an HTML snapshot was saved.
    """
    saver = getattr(downloader, "_save_error_html", None)
    if not callable(saver):
        return False
    try:
        return bool(saver(url.split("?")[0].split("#")[0], f"phaseE2_{operation}_{doi}"))
    except Exception as error:
        logger.warning("Could not save E2 HTML snapshot [%s]: %s", doi, error)
        return False


def _is_accepted_url(url):
    """Return whether a Publisher URL denotes an unpublished accepted paper."""
    return "/accepted/" in str(url or "").lower()


def _record_attempt(
    db, publisher, doi, route, operation, started, error=None, *, request_count=0,
    response=None,
):
    """Record exactly one event per executed page or download stage."""
    failure_kind = (
        "launch_error" if error and operation == "launch"
        else _failure_kind(error) if error else None
    )
    record_browser_event(
        db, "E2", publisher, doi, operation, route.backend,
        "skipped" if failure_kind in ("not_yet_published", "non_research")
        else "failed" if error else "success",
        failure_kind=failure_kind, error=format_error_for_record(error) if error else None,
        duration_ms=round((time.monotonic() - started) * 1000),
        is_fallback=route.reason is not None, fallback_kind=route.reason,
        proxy_route=route.name, request_count=request_count, response=response,
    )


def _resolve_pdf(db, browser, publisher, paper, route):
    """Find a usable PDF link without discarding known download candidates."""
    page_url = paper["page_url"]
    started = time.monotonic()
    budget = CFG.PHASE_E2_PAGE_ATTEMPT_BUDGET_SECONDS
    deadline = started + budget
    doi = paper["doi"]
    scraper = None
    try:
        scraper = browser.open(route, deadline)
        scraper.source_request_count = 0
        parsed = fetch_article(scraper, page_url, doi, deadline, budget, need_pdf=True)
        db.update_publisher_pdf_url(doi, parsed.pdf_url)
    except Exception as error:
        _record_attempt(
            db, publisher, doi, route, "lazy_page_fetch" if scraper else "launch", started, error,
            request_count=getattr(scraper, "source_request_count", 0),
            response=_page_response(scraper),
        )
        if scraper is not None and not isinstance(error, NonResearchPageError):
            _save_e2_error_html(scraper, page_url, doi, "lazy_page_fetch")
        if isinstance(error, (SourceRateLimited, SourceAccessDenied, PublisherBotBlock,
                              AcceptedPaperError, NonResearchPageError)):
            raise
        logger.warning("Lazy fetch failed [%s]: %s", doi, error)
        raise
    _record_attempt(
        db, publisher, doi, route, "lazy_page_fetch", started,
        request_count=scraper.source_request_count,
        response=_page_response(scraper),
    )
    paper["pdf_url"] = parsed.pdf_url
    return {"url": parsed.pdf_url, "source": "publisher"}


def _pdf_evidence(diagnostics):
    """Keep transport and request stage without persisting candidate URLs."""
    evidence = dict(diagnostics.get("response") or {})
    transport = diagnostics.get("route")
    if transport:
        evidence["transport"] = transport
    preflight = diagnostics.get("preflight") or {}
    if "pdf_request_sent" in preflight:
        evidence["pdf_request_sent"] = bool(preflight["pdf_request_sent"])
        evidence["article_preflight"] = bool(preflight.get("article_url"))
    return evidence or None


def _download_candidates(db, browser, publisher, paper, route, candidates):
    """Try ordered PDF candidates inside one browser and route deadline."""
    started = time.monotonic()
    deadline = started + CFG.PHASE_E2_DOWNLOAD_ATTEMPT_BUDGET_SECONDS
    doi = paper["doi"]
    operation = "launch"
    last_error = None
    scraper = None
    try:
        scraper = browser.open(route, deadline)
        scraper.source_request_count = 0
        operation = "pdf_download"
        for candidate in candidates:
            if time.monotonic() >= deadline:
                raise AccessBudgetExceeded(
                    "PDF download attempt", CFG.PHASE_E2_DOWNLOAD_ATTEMPT_BUDGET_SECONDS,
                )
            scraper._download_deadline = scraper._paper_deadline = deadline
            url = candidate["url"]
            scraper.last_download_diagnostics = {}
            attempt_diagnostics = {
                "location_source": candidate.get("source", "publisher"),
            }
            try:
                pdf = scraper.download_pdf(
                    url, page_url=None,
                )
                if not pdf or not is_valid_pdf_stream(BytesIO(pdf)):
                    raise RuntimeError("Invalid PDF content")
            except Exception as error:
                error.pdf_attempt_diagnostics = attempt_diagnostics
                if not isinstance(error, NonResearchPageError):
                    _save_e2_error_html(scraper, url, doi, "pdf_download")
                if _stops_publisher_retry(error):
                    raise
                last_error = error
            else:
                _record_attempt(
                    db, publisher, doi, route, operation, started,
                    request_count=scraper.source_request_count,
                    response=_pdf_evidence(scraper.last_download_diagnostics),
                )
                return pdf, attempt_diagnostics
            finally:
                attempt_diagnostics.update(
                    getattr(scraper, "last_download_diagnostics", {}),
                )
                preflight = attempt_diagnostics.get("preflight", {})
                if "navigation_timeout" in preflight or "accepted_signals" in preflight:
                    logger.info(
                        "Phase E2 PDF preflight [%s] route=%s source=%s %s",
                        doi, route.name, attempt_diagnostics["location_source"], preflight,
                    )
                scraper._download_deadline = scraper._paper_deadline = None
        raise last_error or PageParseError("No PDF candidate succeeded")
    except Exception as error:
        _record_attempt(
            db, publisher, doi, route, operation, started, error,
            request_count=getattr(scraper, "source_request_count", 0),
            response=_pdf_evidence(getattr(error, "pdf_attempt_diagnostics", {})),
        )
        raise


def _stops_publisher_retry(error):
    return _failure_kind(error) in {
        "rate_limited", "auth_required", "bot_block", "not_yet_published", "non_research",
    }


def _publisher_cooldown(db, publisher, error):
    if isinstance(error, SourceRateLimited):
        pause_publisher(db, publisher, error.seconds)
    elif _failure_kind(error) == "bot_block":
        pause_publisher(db, publisher, CFG.PUBLISHER_BOT_RETRY_COOLDOWN_HOURS * 3600)
    elif _failure_kind(error) == "auth_required":
        pause_publisher(db, publisher, AUTH_COOLDOWN_SECONDS)


def _openalex_pdf_candidates(db, paper, client):
    doi = paper["doi"]
    if (client is None or publisher_paused(db, "openalex")
            or db.fulltext_oa_lookup_deferred(doi)):
        return []
    before = getattr(client, "request_count", 0)
    outcome, reason = "failed", None
    started = time.monotonic()
    try:
        metadata = client.fetch_by_doi(doi)
    except OpenAlexRateLimited as error:
        pause_publisher(db, "openalex", error.seconds)
        outcome, reason = "skipped", "rate_limited"
        return []
    except OpenAlexAccessDenied:
        pause_publisher(db, "openalex", 3600)
        reason = "auth_required"
        return []
    except OpenAlexNotFoundError:
        outcome, reason = "skipped", "not_found"
        locations = []
    except Exception as error:
        reason = type(error).__name__
        logger.info("OpenAlex full-text lookup failed [%s]: %s", doi, type(error).__name__)
        return []
    else:
        outcome = "success"
        locations = metadata.locations or []
    finally:
        record_browser_event(
            db, "E2", paper["publisher"], doi, "openalex_lookup", "http", outcome,
            failure_kind=reason, proxy_route="openalex",
            duration_ms=round((time.monotonic() - started) * 1000),
            request_count=getattr(client, "request_count", 0) - before,
        )
    db.add_fulltext_locations(doi, locations)
    eligible = [item for item in resolve_candidates(db, paper) if eligible_oa_pdf(item)]
    if not eligible:
        db.cache_fulltext_oa_miss(doi, time.time() + OA_MISS_SECONDS)
    return eligible


def _hostname(url):
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    if parts.scheme in {"http", "https"} and parts.username is None:
        return parts.hostname
    return None


def _download_open_candidates(db, publisher, paper, candidates, attempted_urls, pace):
    deadline = time.monotonic() + CFG.PHASE_E2_DOWNLOAD_ATTEMPT_BUDGET_SECONDS
    domains = set(PUBLISHER_DOMAINS.get(publisher, ()))
    domains.update(filter(None, (_hostname(paper.get("page_url")), _hostname(paper.get("pdf_url")))))
    domains.discard("doi.org")
    domains.discard("dx.doi.org")

    def belongs_to_publisher(host):
        return any(host == domain or host.endswith("." + domain) for domain in domains)

    def permit_host(host):
        return not (
            publisher_paused(db, "pdf:" + host)
            or (belongs_to_publisher(host) and publisher_paused(db, publisher))
        )

    last_diagnostics = {}
    for candidate in sorted(candidates, key=lambda item: item["version"] != "publishedVersion"):
        url = candidate["url"]
        hostname = _hostname(url)
        if url in attempted_urls or not hostname:
            continue
        if not permit_host(hostname):
            last_diagnostics = last_diagnostics or {"failure_kind": "source_cooldown"}
            continue
        if not _claim_download(db, paper):
            return None, {"deferred": True}
        if not attempted_urls:
            pace()
            deadline = time.monotonic() + CFG.PHASE_E2_DOWNLOAD_ATTEMPT_BUDGET_SECONDS
        attempted_urls.add(url)
        diagnostics = {
            "location_source": "openalex",
            "location_version": candidate["version"],
            "location_license": candidate.get("license"),
            "route": "open_http",
            "requested_url": _diagnostic_url(url),
        }
        started = time.monotonic()
        try:
            payload = fetch_open_pdf(url, deadline, permit_host, diagnostics)
        except Exception as error:
            failure_kind = (
                "source_cooldown" if isinstance(error, PermissionError)
                else _failure_kind(error)
            )
            last_diagnostics = {**diagnostics, "failure_kind": failure_kind}
            host = diagnostics.get("origin", hostname)
            _publisher_cooldown(db, "pdf:" + host, error)
            if belongs_to_publisher(host):
                _publisher_cooldown(db, publisher, error)
            record_browser_event(
                db, "E2", publisher, paper["doi"], "pdf_download", "http", "failed",
                failure_kind=failure_kind,
                duration_ms=round((time.monotonic() - started) * 1000),
                proxy_route="open_http", request_count=diagnostics.get("request_count", 0),
                response=diagnostics.get("response"),
            )
        else:
            record_browser_event(
                db, "E2", publisher, paper["doi"], "pdf_download", "http", "success",
                duration_ms=round((time.monotonic() - started) * 1000), proxy_route="open_http", request_count=diagnostics.get("request_count", 0),
            )
            return payload, diagnostics
    return None, last_diagnostics


def _claim_download(db, paper):
    if not paper.get("_quota_reserved"):
        paper["_quota_reserved"] = _reserve_pdf_download(db, paper)
    return paper["_quota_reserved"]


def _publisher_download(
    db, browser, publisher, paper, routes, candidates, pace, *, discover_after=None,
):
    last_error = None
    attempted_primary_task = False
    for route in routes:
        if (route.reason == "task_backend" and not CFG.BROWSER_FALLBACK_ON_TASK_FAILURE
                and attempted_primary_task):
            continue
        try:
            if discover_after is not None and not candidates:
                pace()
                candidate = _resolve_pdf(db, browser, publisher, paper, route)
                if candidate["url"] in discover_after:
                    raise MissingPdfCandidate("Publisher page returned an already tried PDF")
                candidates = [candidate]
            if not _claim_download(db, paper):
                return None, {"deferred": True}
            pace()
            return _download_candidates(db, browser, publisher, paper, route, candidates)
        except Exception as error:
            if _stops_publisher_retry(error):
                _publisher_cooldown(db, publisher, error)
                raise
            attempted_primary_task = attempted_primary_task or browser.scraper is not None
            last_error = error
            if discover_after is not None and isinstance(error, PageParseError):
                break
    raise last_error or MissingPdfCandidate("No eligible PDF URL available")


def _fetch_pdf(db, browser, publisher, paper, routes, has_parse, pace, openalex=None):
    """Try verified open files and publisher PDFs before a lazy article lookup."""
    check_capacity = getattr(type(db), "check_fulltext_download", None)
    if check_capacity is not None:
        availability = check_capacity(
            db, paper["doi"], publisher, CFG.FULLTEXT_DOWNLOAD_DAILY_MAX,
            CFG.FULLTEXT_DOWNLOAD_PUBLISHER_MAX,
        )
        if availability.status != "available":
            paper["_defer_reason"] = availability.status
            _log_pdf_deferral(paper["doi"], publisher, availability)
            return None, {"deferred": True}
    candidates = resolve_candidates(db, paper)
    known_oa = [item for item in candidates if eligible_oa_pdf(item)]
    known_published = [item for item in known_oa if item["version"] == "publishedVersion"]
    attempted_urls = set()
    result = _download_open_candidates(
        db, publisher, paper, known_published, attempted_urls, pace,
    )
    if result[0] is not None or result[1].get("deferred"):
        return result
    open_failure = result[1]

    last_error = None
    accepted = _is_accepted_url(paper.get("page_url"))
    publisher_candidates = _select_download_candidates(candidates, paper["pdf_url"])
    if accepted:
        logger.info(
            "Phase E2 PDF preflight [%s] article_url=%s "
            "accepted_signals=stored_article_url pdf_request_sent=False",
            paper["doi"], _diagnostic_url(paper["page_url"]),
        )
        last_error = AcceptedPaperError("Accepted Paper has no publisher PDF")
    if publisher_candidates and not accepted and not publisher_paused(db, publisher):
        try:
            return _publisher_download(
                db, browser, publisher, paper, routes, publisher_candidates, pace,
            )
        except Exception as error:
            last_error = error
            attempted_urls.update(item["url"] for item in publisher_candidates)

    candidates = (
        [item for item in known_oa if item["version"] == "acceptedVersion"]
        if known_oa else _openalex_pdf_candidates(db, paper, openalex)
    )
    result = _download_open_candidates(db, publisher, paper, candidates, attempted_urls, pace)
    if result[0] is not None or result[1].get("deferred"):
        return result
    open_failure = result[1] or open_failure

    # An existing publisher-hosted OA link may itself be cooling down.
    # Check for independent repositories even when some OA URLs are known.
    if known_oa and publisher_paused(db, publisher) and openalex is not None:
        known_urls = {item["url"] for item in known_oa}
        refreshed = [
            item for item in _openalex_pdf_candidates(db, paper, openalex)
            if item["url"] not in known_urls
        ]
        if refreshed:
            result = _download_open_candidates(
                db, publisher, paper, refreshed, attempted_urls, pace,
            )
            if result[0] is not None or result[1].get("deferred"):
                return result
            open_failure = result[1] or open_failure

    previous_status = getattr(last_error, "pdf_attempt_diagnostics", {}).get("http_status")
    needs_publisher_pdf = not paper.get("pdf_url") or previous_status in (404, 410)
    if (has_parse and paper.get("page_url") and needs_publisher_pdf
            and not publisher_paused(db, publisher)
            and not (last_error and _stops_publisher_retry(last_error))):
        return _publisher_download(
            db, browser, publisher, paper, routes, (), pace, discover_after=attempted_urls,
        )
    if last_error:
        raise last_error
    if open_failure:
        if open_failure.get("failure_kind") in {"rate_limited", "source_cooldown"}:
            return None, open_failure
        error = RuntimeError("Open-access candidate did not return a usable PDF")
        error.pdf_attempt_diagnostics = open_failure
        raise error
    if publisher_paused(db, publisher):
        return None, {"deferred": True}
    raise MissingPdfCandidate("No eligible PDF URL available")


def _paper_directory(doi):
    """Map a DOI to its existing MinerU output directory."""
    return MINERU_OUTPUT_DIR / pdf_directory_name(doi)


def _record_download_result(db, status):
    recorder = getattr(type(db), "record_run_counter", None)
    if recorder is not None:
        recorder(db, "pdf_download", status)


def _record_deferral(db, doi, reason, counts):
    if hasattr(db, "record_e2_deferral"):
        db.record_e2_deferral(doi, reason)
    recorder = getattr(type(db), "record_run_counter", None)
    if recorder is not None:
        recorder(db, "pdf_deferrals", reason)
    logger.info("E2 deferred [%s]: %s", doi, reason)
    counts["deferred"] += 1
    _record_download_result(db, "deferred")


def phase_e2_mineru(db, window=None):
    """Download PDF and parse full text via MinerU API.

    Parameters
    ----------
    db : DatabaseClient
        Database used for candidate lookup, quotas and outcomes.
    window : DailyCooldownWindow, optional
        Shared daily deadline for imminent publisher releases.
    """
    logger.info("--- Phase E2: MinerU PDF parsing ---")
    if CFG.SKIP_PHASE_E2 or not CFG.MINERU_TOKEN:
        logger.info("Phase E2 disabled or MINERU_TOKEN is missing")
        return
    papers = db.get_relevance_screen_candidates(require_pdf_url=False)
    if not papers:
        logger.info("Phase E2: no PDFs pending")
        return

    groups = {}
    for paper in papers:
        paper = dict(paper)
        publisher = paper["publisher"] or "__unknown__"
        groups.setdefault(publisher, []).append(paper)
    parser = MinerUParser(CFG.MINERU_TOKEN)
    counts = dict(success=0, failed=0, skipped=0, deferred=0)
    openalex = None
    if CFG.OPENALEX_ENABLED and callable(getattr(type(db), "fulltext_oa_lookup_deferred", None)):
        openalex = OpenAlexClient(
            api_key=CFG.OPENALEX_API_KEY, timeout=CFG.OPENALEX_TIMEOUT,
            max_retries=CFG.OPENALEX_MAX_ATTEMPTS,
            requests_per_second=CFG.OPENALEX_REQUESTS_PER_SECOND,
            backoff_max_seconds=CFG.OPENALEX_BACKOFF_MAX_SECONDS,
        )

    def needs_download(paper):
        if paper.get("mineru_pdf_manual") or _is_valid_pdf_file(
            _paper_directory(paper["doi"]) / "paper.pdf"
        ):
            return False
        return db.check_fulltext_download(
            paper["doi"], paper["publisher"], CFG.FULLTEXT_DOWNLOAD_DAILY_MAX,
            CFG.FULLTEXT_DOWNLOAD_PUBLISHER_MAX,
        ).status == "available"

    def process(publisher, group, lookup, retry_window=None, release=None):
        config = SCRAPER_MAP.get(publisher)
        scraper_class = config[0] if config else None
        has_parse = bool(
            scraper_class and CFG.PUBLISHER_SKIP_IF_CROSSREF_ABSTRACT
            and getattr(scraper_class, "skip_phase_c_if_crossref_abstract", True)
        )
        browser = _DownloadBrowser(publisher, scraper_class if has_parse else BasePublisherScraper)
        routes = access_routes("E2", source_proxy(publisher))
        try:
            _process_group(db, parser, publisher, group, browser, routes, has_parse,
                           counts, lookup, retry_window, release)
        finally:
            browser.close()

    try:
        releases = publisher_cooldowns(db)
        for publisher in sorted(groups, key=lambda key: releases.get(key, 0)):
            process(publisher, groups[publisher], openalex, window, releases.get(publisher))
        if window:
            for publisher, group in window.retries(db, needs_download):
                process(publisher, group, None)
    finally:
        if openalex is not None:
            openalex.close()
        close_parser = getattr(parser, "close", None)
        if callable(close_parser):
            close_parser()
    logger.info(
        "Phase E2 done: %(success)d success, %(failed)d failed, "
        "%(skipped)d skipped, %(deferred)d deferred", counts,
    )


def _process_group(db, parser, publisher, group, browser, routes, has_parse, counts,
                   openalex=None, window=None, release=None):
    """Process papers sequentially, pacing publisher access between papers."""
    next_access_at = 0.0
    for paper in group:
        doi = paper["doi"]
        timestamp = str(datetime.now())
        directory = _paper_directory(doi)
        pdf_path = directory / "paper.pdf"
        local_pdf = _is_valid_pdf_file(pdf_path)
        started_network = False
        operation = "PDF download"
        diagnostics = {}

        def pace(deadline=next_access_at):
            nonlocal started_network
            if not started_network:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                started_network = True

        try:
            if local_pdf:
                _record_download_result(db, "manual" if paper.get("mineru_pdf_manual") else "reused")
            else:
                pdf, diagnostics = _fetch_pdf(
                    db, browser, publisher, paper, routes, has_parse, pace, openalex,
                )
                if pdf is None:
                    reason = paper.get("_defer_reason") or diagnostics.get(
                        "failure_kind", "publisher_cooldown",
                    )
                    if window and window.postpone(publisher, paper, reason, release):
                        continue
                    _record_deferral(db, doi, reason, counts)
                    if paper.get("_quota_reserved"):
                        db.finish_fulltext_download(
                            doi, "skipped", "Source cooldown", details=diagnostics,
                        )
                    continue
                installed = store_pdf_if_missing(pdf_path, BytesIO(pdf))
                if installed:
                    logger.info("PDF saved (%d bytes): %s", len(pdf), pdf_path)
                _record_download_result(db, "success" if installed else "reused")
                if paper.get("_quota_reserved"):
                    if installed:
                        db.finish_fulltext_download(doi, "success", details=diagnostics)
                    else:
                        db.finish_fulltext_download(doi, "skipped", "Local PDF already present")
                    paper["_quota_reserved"] = False
            operation = "MinerU parsing"
            output_dir = parser.parse_pdf(pdf_path, output_dir=directory)
            full_md_path = output_dir / "full.md"
            if not full_md_path.exists():
                raise RuntimeError("MinerU output missing full.md")
            rel_dir = str(output_dir.relative_to(MINERU_OUTPUT_DIR.parent))
            db.update_mineru_result(doi, "", rel_dir, FetchStatus.SUCCESS.value, timestamp)
            counts["success"] += 1
            logger.info("MinerU success: %s (%d bytes)", doi, full_md_path.stat().st_size)
        except SourceRateLimited as error:
            pause_publisher(db, publisher, error.seconds)
            logger.warning("Phase E2 %s paused for %.0fs after HTTP 429", publisher, error.seconds)
            _record_deferral(db, doi, "rate_limited", counts)
            if paper.get("_quota_reserved"):
                db.finish_fulltext_download(
                    doi, "skipped", "Publisher HTTP 429",
                    getattr(error, "pdf_attempt_diagnostics", None),
                )
        except Exception as error:
            failure_kind = _failure_kind(error)
            status = "skipped" if failure_kind in ("not_yet_published", "non_research") else "failed"
            message = format_error_for_record(error)
            if status == "skipped":
                logger.info("Phase E2 skipped [%s]: %s", doi, error)
            else:
                record_phase_issue(db, "E2", operation, error)
                logger.warning("%s failed [%s]: %s", operation, doi, error)
            db.update_mineru_error(doi, message, status, timestamp, f"{operation} · {failure_kind}")
            if operation == "PDF download" and (
                isinstance(error, AcceptedPaperError)
                or getattr(error, "pdf_attempt_diagnostics", {}).get("preflight", {}).get(
                    "accepted_signals"
                )
            ):
                db.defer_accepted(doi)
            counts[status] += 1
            if operation == "PDF download":
                _record_download_result(db, status)
            if paper.get("_quota_reserved"):
                if not diagnostics:
                    diagnostics = getattr(error, "pdf_attempt_diagnostics", {})
                db.finish_fulltext_download(
                    doi, status, message, {"failure_kind": failure_kind, **diagnostics},
                )
        finally:
            if browser.route is not None and browser.route.reason is not None:
                browser.close()
            if started_network:
                next_access_at = time.monotonic() + random.uniform(
                    CFG.FULLTEXT_DOWNLOAD_DELAY_MIN, CFG.FULLTEXT_DOWNLOAD_DELAY_MAX,
                )
