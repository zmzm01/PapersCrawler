"""Routing, deadlines, and publisher rate limits for online pipeline attempts."""

import time
from urllib.parse import unquote, urlsplit
from dataclasses import dataclass

from config import CFG
from sources.publisher import AccessBudgetExceeded, NonResearchPageError, PageParseError

AUTH_COOLDOWN_SECONDS = 15 * 60


@dataclass(frozen=True)
class AccessRoute:
    """One browser backend and its effective publisher route."""

    backend: str
    proxy: dict | None
    name: str
    reason: str | None = None


def access_routes(phase, primary_proxy):
    """Build the ordered, distinct routes available to one paper."""
    primary = CFG.BROWSER_PRIMARY_BACKEND
    fallback = CFG.BROWSER_FALLBACK_BACKEND
    name = "source_proxy" if primary_proxy else "direct"
    routes = [AccessRoute(primary, primary_proxy, name)]
    proxy_url = CFG.PUBLISHER_FALLBACK_PROXY_URL
    if phase == "C" and proxy_url and not primary_proxy:
        routes.append(AccessRoute(
            primary, {"server": proxy_url}, "fallback", "proxy",
        ))
    if fallback != primary:
        proxy = routes[-1].proxy if phase == "C" else primary_proxy
        route_name = routes[-1].name if phase == "C" else name
        routes.append(AccessRoute(fallback, proxy, route_name, "task_backend"))
    return routes


def launch_options(deadline):
    """Bound Playwright startup by the remaining attempt time and 30 seconds."""
    remaining = int((deadline - time.monotonic()) * 1000)
    if remaining <= 0:
        raise AccessBudgetExceeded("Browser launch", 0)
    return {"timeout": min(CFG.PUBLISHER_NAVIGATION_TIMEOUT_SECONDS * 1000, remaining)}


def publisher_cooldowns(db):
    """Read scheduling hints, leaving actual access checks to publisher_paused."""
    reader = getattr(type(db), "publisher_cooldowns", None)
    return reader(db) if reader is not None else {}


def publisher_paused(db, publisher):
    """Return whether a publisher's Retry-After is still active this run."""
    reader = getattr(type(db), "publisher_rate_limited", None)
    if reader is not None:
        return reader(db, publisher)
    pauses = getattr(db, "_publisher_pauses", None)
    return isinstance(pauses, dict) and pauses.get(publisher, 0) > time.monotonic()


def pause_publisher(db, publisher, seconds):
    """Share a publisher's Retry-After across phases of this run."""
    writer = getattr(type(db), "defer_publisher_until", None)
    if writer is not None:
        writer(db, publisher, time.time() + seconds)
        return
    if not isinstance(getattr(db, "_publisher_pauses", None), dict):
        db._publisher_pauses = {}
    db._publisher_pauses[publisher] = time.monotonic() + seconds


def fetch_article(scraper, url, doi, deadline, budget, *, need_pdf=False,
                  need_abstract=False):
    """Fetch and validate the target article for the requesting phase."""
    target = doi.strip().lower()

    missing = "document"

    def parse_ready():
        nonlocal missing
        missing = "parse"
        try:
            paper = scraper.parse_page()
        except PageParseError:
            return None
        except NonResearchPageError:
            citation_doi = getattr(type(scraper), "article_citation_doi", None)
            if citation_doi is not None:
                observed = (citation_doi(scraper) or "").strip().lower()
                if observed and observed != target:
                    return None
            raise
        if not paper:
            return None
        observed = (getattr(paper, "doi", None) or "").strip().lower()
        if observed and observed != target:
            missing = "doi_mismatch"
            return None
        page_url = str(getattr(scraper, "page_url", url))
        page_path = unquote(urlsplit(page_url).path).rstrip("/").lower()
        if not observed and not page_path.endswith("/" + target):
            missing = "doi"
            return None
        if need_pdf:
            missing = "pdf_url"
            return paper if paper.pdf_url else None
        missing = "title" if not paper.title else "abstract"
        return paper if paper.title and (paper.abstract or not need_abstract) else None

    scraper._paper_deadline = deadline
    scraper._page_attempt_seconds = budget
    scraper._page_readiness = parse_ready
    try:
        result = scraper.fetch_page(url, timeout=0)
        if result is not None:
            return result
        result = parse_ready()
        if result is None:
            raise PageParseError("Target article fields unavailable")
        return result
    except PageParseError as error:
        if "Target article fields unavailable" in str(error):
            raise PageParseError(f"{error} (stage=fields missing={missing})") from error
        raise
    finally:
        scraper._page_attempt_seconds = CFG.PUBLISHER_PAPER_BUDGET_SECONDS
        scraper._page_readiness = None
        scraper._paper_deadline = None
