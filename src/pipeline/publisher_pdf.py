"""Publisher browser lifecycle, PDF attempts, diagnostics and cooldown rules."""

import inspect
import logging
import time
from io import BytesIO

from common import format_error_for_record
from config import BROWSER_SESSION_DIR, CFG
from local_pdf import is_valid_pdf_stream
from pipeline.access import AUTH_COOLDOWN_SECONDS, fetch_article, launch_options, pause_publisher
from pipeline.base import _page_response, record_browser_event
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


class MissingPdfCandidate(PageParseError):
    """No eligible PDF address has been discovered for the paper."""


class _DownloadBrowser:
    """Keep at most one browser open for a publisher."""

    def __init__(self, publisher, scraper_class):
        self.directory = BROWSER_SESSION_DIR / "mineru_download" / publisher
        self.publisher = publisher
        self.scraper_class = scraper_class
        self.scraper = None
        self.route = None

    def open(self, route, deadline):
        """Reuse the current browser or launch the selected route before its deadline."""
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
        """Release the current browser even after an unsuccessful attempt."""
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
