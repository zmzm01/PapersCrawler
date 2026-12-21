"""Public publisher scrapers, response checks and exceptions.

Each adapter inherits BasePublisherScraper. Call fetch_page with a URL or
local HTML path, then parse_page to obtain a Paper. Close the scraper after use.
"""

from common import Paper

from .publishers.aip import AIPScraper
from .publishers.aps import APSScraper
from .publishers.base import BasePublisherScraper
from .publishers.cambridge import CambridgeScraper
from .publishers.diagnostics import _diagnostic_url as _diagnostic_url
from .publishers.errors import (
    AcceptedPaperError,
    AccessBudgetExceeded,
    ArticleNavigationError,
    ArticleNavigationTimeout,
    NonResearchPageError,
    PageParseError,
    PublisherBotBlock,
    SourceAccessDenied,
    SourceRateLimited,
    check_source_response,
)
from .publishers.iop import IOPScraper
from .publishers.nature import NatureScraper
from .publishers.optica import OpticaScraper
from .publishers.science import ScienceScraper

__all__ = [
    "AIPScraper",
    "APSScraper",
    "AcceptedPaperError",
    "AccessBudgetExceeded",
    "ArticleNavigationError",
    "ArticleNavigationTimeout",
    "BasePublisherScraper",
    "CambridgeScraper",
    "IOPScraper",
    "NatureScraper",
    "NonResearchPageError",
    "OpticaScraper",
    "PageParseError",
    "Paper",
    "PublisherBotBlock",
    "ScienceScraper",
    "SourceAccessDenied",
    "SourceRateLimited",
    "check_source_response",
]
