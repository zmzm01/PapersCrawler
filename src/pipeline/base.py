"""
Shared context for pipeline phases.

Holds SCRAPER_MAP, scraper factory, logger configuration,
and shared utilities (journal overrides loading).
"""

import json
import logging
import os

from config import CFG, BROWSER_SESSION_DIR, JOURNAL_OVERRIDES_PATH
from sources.publisher import (
    NatureScraper, ScienceScraper, APSScraper,
    AIPScraper, IOPScraper, CambridgeScraper, OpticaScraper,
)

logger = logging.getLogger(__name__)

SCRAPER_MAP = {
    "nature":    (NatureScraper, BROWSER_SESSION_DIR / "nature",    None),
    "science":   (ScienceScraper, BROWSER_SESSION_DIR / "science",   None),
    "aps":       (APSScraper, BROWSER_SESSION_DIR / "aps",       None),
    "aip":       (AIPScraper, BROWSER_SESSION_DIR / "aip",       None),
    "iop":       (IOPScraper, BROWSER_SESSION_DIR / "iop",       None),
    "cambridge": (CambridgeScraper, BROWSER_SESSION_DIR / "cambridge", None),
    "optica":    (OpticaScraper, BROWSER_SESSION_DIR / "optica", None),
}


def _page_response(scraper):
    details = getattr(scraper, "last_page_diagnostics", None)
    if not isinstance(details, dict):
        return None
    response = dict(details.get("response") or {})
    if details.get("transport"):
        response["transport"] = details["transport"]
    return response or None


def record_browser_event(db, *args, **kwargs):
    """Record browser telemetry without affecting pipeline execution."""
    recorder = getattr(db, "record_browser_backend_event", None)
    if recorder:
        try:
            phase = args[0] if args else kwargs.get("phase")
            if phase == "C":
                kwargs["delay_range"] = f"{CFG.PUBLISHER_PAGE_DELAY_MIN}–{CFG.PUBLISHER_PAGE_DELAY_MAX}s"
            elif phase == "E2":
                kwargs["delay_range"] = f"{CFG.FULLTEXT_DOWNLOAD_DELAY_MIN}–{CFG.FULLTEXT_DOWNLOAD_DELAY_MAX}s"
            recorder(*args, **kwargs)
        except Exception as error:
            logger.warning("Could not record browser backend event: %s", error)


def source_proxy(publisher):
    """Return the current explicit route for a source."""
    configured = SCRAPER_MAP.get(publisher, (None, None, None))[2]
    return CFG.PUBLISHER_PROXY.get(publisher, configured)


def create_scraper(publisher, proxy_override=None, browser_backend=None,
                   launch_options=None, profile=None):
    """Create and initialize a scraper instance for the given publisher.

    Parameters
    ----------
    publisher : str
        Publisher identifier (e.g. "nature", "aps").
    proxy_override : dict or None, optional
        Optional Playwright proxy configuration. When provided, it takes
        precedence over the publisher's normal proxy configuration.
    browser_backend : str, optional
        Explicit browser backend. Defaults to the configured primary backend.

    launch_options : dict, optional
        Browser launch settings for the current attempt.
    profile : str, optional
        Isolated child profile for the attempt.

    Returns
    -------
    BasePublisherScraper
        Initialized scraper with browser started.

    Raises
    ------
    ValueError
        Publisher not found in SCRAPER_MAP.
    """
    config = SCRAPER_MAP.get(publisher)
    if not config:
        raise ValueError(f"No scraper config for publisher: {publisher}")
    scraper_class, user_data_dir, _ = config
    proxy = source_proxy(publisher)
    if profile:
        user_data_dir /= profile
    if proxy_override is not None:
        proxy = proxy_override
    os.makedirs(user_data_dir, exist_ok=True)
    scraper = scraper_class(user_data_dir)
    if launch_options is not None:
        scraper.browser_launch_options = launch_options
    try:
        if browser_backend is None:
            scraper.start_browser(proxy)
        else:
            scraper.start_browser(proxy, backend=browser_backend)
    except Exception:
        try:
            scraper.close()
        except Exception:
            logger.debug("Failed to clean up scraper launch", exc_info=True)
        raise
    return scraper


# ---- Journal override utilities (shared by phase_a and web/app) ----

def load_journal_overrides():
    """Load per-journal enable/disable overrides from journal_overrides.json.

    Returns a dict keyed by journal id, with fields:
    enabled, rss_enabled, cr_enabled.
    Missing keys fall back to publishers.yaml defaults.

    Returns
    -------
    dict
        {"journals": {jid: {...}, ...}} or {"journals": {}} on file missing/error.
    """
    if not JOURNAL_OVERRIDES_PATH.exists():
        return {"journals": {}}
    try:
        return json.loads(JOURNAL_OVERRIDES_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, Exception):
        return {"journals": {}}


def journal_effective(journal, overrides, field):
    """Resolve effective setting for a journal field.

    Priority: journal_overrides.json > publishers.yaml.

    Parameters
    ----------
    journal : dict
        Single journal config entry from publishers.yaml.
    overrides : dict
        Loaded from journal_overrides.json (keyed by journal id).
    field : str
        One of 'enabled', 'rss_enabled', 'cr_enabled'.

    Returns
    -------
    bool
    """
    jid = journal["id"]
    ov = overrides.get("journals", {}).get(jid, {})
    if field in ov:
        return ov[field]
    if field in ("rss_enabled", "cr_enabled") and "enabled" in ov:
        return ov["enabled"]
    if field in ("rss_enabled", "cr_enabled"):
        if field in journal:
            return journal[field]
        return journal.get("enabled", True)
    return journal.get(field, True)
