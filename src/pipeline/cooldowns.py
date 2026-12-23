"""Bound daily download retries by one deadline shared across publishers."""

import logging
import time
from dataclasses import dataclass, field

from pipeline.access import publisher_cooldowns

logger = logging.getLogger(__name__)


@dataclass
class DailyCooldownWindow:
    """Hold only unreserved downloads awaiting an imminent publisher release."""

    deadline: float
    waited: float = 0.0
    _pending: dict[str, set[str]] = field(default_factory=dict)

    def postpone(self, publisher, paper, reason, release):
        """Queue one DOI only when its publisher can recover within the window.

        Parameters
        ----------
        publisher : str
            Source key for the current download group.
        paper : dict
            Current DOI and download reservation flags.
        reason : str
            Deferral reason returned by the first pass.
        release : float or None
            Publisher cooldown expiry observed at phase start.

        Returns
        -------
        bool
            Whether final deferral accounting should wait for a second pass.
        """
        if (reason not in {"publisher_cooldown", "source_cooldown"}
                or paper.get("mineru_pdf_manual") or paper.get("_quota_reserved")
                or not release or release > self.deadline):
            return False
        self._pending.setdefault(publisher, set()).add(paper["doi"])
        return True

    @staticmethod
    def _remaining(db, publisher, dois):
        return [
            dict(row) for row in db.get_relevance_screen_candidates(require_pdf_url=False)
            if row["doi"] in dois and row["publisher"] == publisher
        ]

    def retries(self, db, needs_download):
        """Yield fresh candidates once per publisher, earliest release first.

        Parameters
        ----------
        db : DatabaseClient
            Pipeline database with live publisher limits and candidate status.
        needs_download : callable
            Test whether waiting can still enable a network download.

        Yields
        ------
        tuple[str, list[dict]]
            Publisher and remaining papers after rechecking manual intervention.
        """
        while self._pending:
            releases = publisher_cooldowns(db)
            publisher = min(self._pending, key=lambda key: releases.get(key, 0))
            dois = self._pending.pop(publisher)
            release = releases.get(publisher, 0)
            group = self._remaining(db, publisher, dois)
            if not group:
                continue
            if time.time() < release <= self.deadline and any(map(needs_download, group)):
                delay = max(0, release - time.time())
                logger.info("Phase E2 waiting %.1fs for %s", delay, publisher)
                started = time.monotonic()
                time.sleep(delay)
                self.waited += time.monotonic() - started
                group = self._remaining(db, publisher, dois)
            if group:
                yield publisher, group
