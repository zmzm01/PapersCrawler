"""Bounded, sticky browser access through the Phase C node pool."""

import json
import logging
import os
import random
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from config import CFG
from db.database import FetchStatus
from pipeline.base import SCRAPER_MAP, record_browser_event
from sources.proxy_pool import PoolUnavailable, ProxyPool
from sources.publisher import (
    AcceptedPaperError, NonResearchPageError, PageParseError,
)

logger = logging.getLogger(__name__)


class PoolPageFailure(PageParseError):
    """A bounded page attempt failed for a classified reason.

    Parameters
    ----------
    kind : str
        Sanitized failure classification.
    """

    def __init__(self, kind):
        super().__init__(f'Pool page attempt: {kind}')
        self.kind = kind


class RateLimited(PoolUnavailable):
    """The publisher requested a pause across all nodes.

    Parameters
    ----------
    retry_after : float
        Absolute epoch time at which another attempt may be made.
    """

    def __init__(self, retry_after):
        super().__init__('Publisher HTTP 429; waiting for Retry-After')
        self.retry_after = retry_after


def _retry_after(value):
    try:
        return time.time() + max(1, int(value))
    except (ValueError, TypeError):
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(time.time() + 1, parsed.timestamp())
        except Exception:
            return time.time() + 3600


class PoolBrowser:
    """Reuse a browser only while publisher, node and backend remain fixed.

    Parameters
    ----------
    pool : ProxyPool
        Run-scoped pool with exclusive ownership of its selector.
    publisher : str
        Publisher whose parser and profile namespace to use.
    db : DatabaseClient, optional
        Browser audit destination; omitted for non-mutating diagnostics.
    """

    def __init__(self, pool, publisher, db=None):
        self.pool, self.publisher, self.db = pool, publisher, db
        self.scraper = None
        self.node = None
        self.retry_at = None
        self.http_status = None
        self.attempts = []

    def close(self):
        """Close the owned browser while retaining its isolated profile."""
        if self.scraper is not None:
            self.scraper.close()
            self.scraper = None
        self.node = None

    def _response(self, response):
        try:
            if (response.request.is_navigation_request()
                    and response.request.frame == self.scraper.page.main_frame):
                self.http_status = response.status
                if response.status == 429:
                    self.retry_at = _retry_after(response.headers.get('retry-after'))
        except Exception:
            pass

    def _launch(self, node, deadline):
        if self.scraper is not None and self.node == node:
            return
        self.close()
        self.pool.select(node)
        backends = list(dict.fromkeys([
            CFG.BROWSER_PRIMARY_BACKEND, CFG.BROWSER_FALLBACK_BACKEND,
        ]))
        for backend in backends:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            directory = self.pool.root / 'profiles' / self.publisher / node / backend
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            scraper = SCRAPER_MAP[self.publisher][0](directory)
            scraper.preserve_profile = True
            scraper.browser_launch_options = {
                'timeout': max(1, int(min(30, remaining) * 1000)),
                'env': {key: value for key, value in os.environ.items()
                        if key.lower() not in ('http_proxy', 'https_proxy',
                                               'all_proxy', 'no_proxy')},
            }
            try:
                scraper.start_browser(self.pool.proxy, backend=backend)
                self.scraper, self.node = scraper, node
                scraper.page.on('response', self._response)
                record_browser_event(
                    self.db, 'C', self.publisher, None, 'launch', backend,
                    'success', node_id=node, proxy_route='phase_c_pool',
                    is_fallback=backend != CFG.BROWSER_PRIMARY_BACKEND,
                    fallback_kind=('launch_backend' if
                                   backend != CFG.BROWSER_PRIMARY_BACKEND else None),
                )
                return
            except Exception:
                scraper.close()
                record_browser_event(
                    self.db, 'C', self.publisher, None, 'launch', backend,
                    'failed', failure_kind='launch_error', node_id=node,
                    proxy_route='phase_c_pool',
                )
        raise PoolUnavailable(
            'Both browser backends failed to launch within the page access time limit',
        )

    def _page(self, url, doi, deadline):
        from pipeline.phase_c import _has_bot_markers, _extract_page_title

        scraper = self.scraper
        scraper.html = ''
        scraper.page_url = url
        self.retry_at = None
        self.http_status = None
        origin = scraper.page.url
        navigation_failed = False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PoolPageFailure('network')
        try:
            response = scraper.page.goto(url, wait_until='domcontentloaded',
                              timeout=max(1, int(min(30, remaining) * 1000)))
            if response is not None:
                self.http_status = response.status
        except Exception:
            navigation_failed = True
        while time.monotonic() < deadline:
            if self.retry_at:
                raise RateLimited(self.retry_at)
            try:
                # Never parse or save the previous paper after failed navigation.
                if navigation_failed and scraper.page.url == origin:
                    raise PoolPageFailure('network')
                scraper.html = scraper.page.content()
                parsed = scraper.parse_page()
                if (parsed.doi or '').strip().lower() == doi.strip().lower():
                    if parsed.abstract and self.http_status == 200:
                        return parsed
            except NonResearchPageError:
                citation = getattr(type(scraper), "article_citation_doi", None)
                observed = (citation(scraper) or "").strip().lower() if citation else ""
                if not observed or observed == doi.strip().lower():
                    raise
            except PoolPageFailure:
                raise
            except Exception:
                pass
            scraper.page.wait_for_timeout(
                max(1, int(min(2, max(0, deadline - time.monotonic())) * 1000)))
        if self.retry_at:
            raise RateLimited(self.retry_at)
        blocked = _has_bot_markers(scraper.html, _extract_page_title(scraper.html))
        kind = 'challenge' if blocked else 'network' if navigation_failed else 'parse'
        raise PoolPageFailure(kind)

    def fetch(self, url, doi, max_nodes=None, node_id=None):
        """Fetch and parse one DOI with bounded node failover.

        Parameters
        ----------
        url, doi : str
            Target page and expected DOI.
        max_nodes : int, optional
            Diagnostic override capped by the configured attempt limit.
        node_id : str, optional
            Pin a diagnostic attempt to one node from the snapshot.

        Returns
        -------
        Paper
            Validated current paper, without database mutation.
        """
        paper_deadline = time.monotonic() + CFG.PUBLISHER_PAPER_BUDGET_SECONDS
        attempted = []
        last_error = None
        reason = 'preferred_or_initial'
        limit = min(max_nodes or self.pool.settings['max_nodes_per_paper'],
                    self.pool.settings['max_nodes_per_paper'])
        for index in range(limit):
            if time.monotonic() >= paper_deadline:
                break
            try:
                node = node_id or self.pool.choose(self.publisher, attempted)
            except PoolUnavailable:
                if last_error is not None:
                    raise last_error from None
                raise
            attempted.append(node)
            started = time.monotonic()
            deadline = min(
                paper_deadline,
                started + self.pool.settings['node_budget_seconds'],
            )
            outcome = 'success'
            backend = CFG.BROWSER_PRIMARY_BACKEND
            try:
                self._launch(node, deadline)
                backend = getattr(self.scraper, "browser_backend", backend)
                page = self._page(url, doi, deadline)
                self.pool.record(
                    self.publisher, node, 'success', time.monotonic() - started)
                return page
            except (AcceptedPaperError, NonResearchPageError):
                self.pool.record(
                    self.publisher, node, 'success', time.monotonic() - started)
                raise
            except RateLimited as error:
                outcome = 'rate_limited'
                self.pool.record(self.publisher, node, outcome,
                                 time.monotonic() - started, error.retry_after)
                raise
            except PoolPageFailure as error:
                last_error = error
                outcome = error.kind
                self.pool.record(
                    self.publisher, node, outcome, time.monotonic() - started)
                if self.scraper and self.scraper.html:
                    self.scraper._save_error_html(url, f'pool_{node}')
                self.close()
                if outcome == 'parse':
                    raise
            except PoolUnavailable:
                outcome = 'infrastructure'
                raise
            except Exception:
                outcome = 'infrastructure'
                raise PoolUnavailable(
                    'Unexpected pool infrastructure failure') from None
            finally:
                event = dict(node_id=node, outcome=outcome, switch_reason=reason,
                             http_status=self.http_status,
                             duration_ms=round((time.monotonic() - started) * 1000))
                self.attempts.append(event)
                record_browser_event(
                    self.db, 'C', self.publisher, doi, 'page_fetch',
                    backend,
                    'success' if outcome == 'success' else 'failed',
                    failure_kind=None if outcome == 'success' else outcome,
                    duration_ms=event['duration_ms'], is_fallback=index > 0,
                    fallback_kind='pool_node' if index else None,
                    proxy_route='phase_c_pool', retry_index=index,
                    node_id=node, switch_reason=reason,
                )
            reason = outcome
        raise last_error or PoolPageFailure('network')


def run_pool_publisher(db, publisher, papers, settings):
    """Process a publisher through the pool without changing other stages.

    Parameters
    ----------
    db : DatabaseClient
        Pipeline state and audit database.
    publisher : str
        Enabled publisher key.
    papers : list
        Already filtered pending papers.
    settings : dict
        Pool configuration.
    """
    from pipeline.phase_c import _record_publisher_failure
    from pipeline.article_types import _title_reason

    with ProxyPool(settings) as pool:
        browser = PoolBrowser(pool, publisher, db)
        failures = 0
        try:
            for paper in papers:
                doi, url = paper['doi'], paper['page_url']
                timestamp = str(datetime.now())
                keep = dict(paper).get("article_filter") == "keep"
                reason = _title_reason(publisher, paper["title"])
                if CFG.PREFETCH_NON_RESEARCH and not keep and reason:
                    db.exclude_article(doi, reason)
                    continue
                if not url:
                    _record_publisher_failure(db, doi, 'MissingPageURL', timestamp)
                    continue
                try:
                    page = browser.fetch(url, doi)
                    if CFG.POSTFETCH_NON_RESEARCH and not keep and _title_reason(publisher, page.title):
                        raise NonResearchPageError('Non-research page')
                    db.update_publisher_page(
                        doi, page.abstract or '',
                        json.dumps(page.authors or [], ensure_ascii=False),
                        page.pdf_url or '', page.date or '',
                        FetchStatus.SUCCESS.value, timestamp,
                    )
                    failures = 0
                    logger.info('Publisher page OK via node pool: %s', doi)
                except AcceptedPaperError:
                    db.defer_accepted(doi, getattr(browser.scraper, "html", "") or "")
                    failures = 0
                except NonResearchPageError as error:
                    if keep:
                        _record_publisher_failure(
                            db, doi, "人工保留的条目无法由当前栏目解析器处理",
                            timestamp, failure_kind="parse_error",
                        )
                    else:
                        reason = str(error) if str(error).startswith("Science section: ") else "非研究栏目"
                        db.exclude_article(doi, "出版社页面 · " + reason)
                    failures = 0
                except PoolPageFailure as error:
                    blocked = error.kind == 'challenge'
                    retry_after = None
                    if blocked:
                        retry_after = str(datetime.now() + timedelta(
                            hours=CFG.PUBLISHER_BOT_RETRY_COOLDOWN_HOURS))
                    _record_publisher_failure(
                        db, doi, str(error), timestamp,
                        failure_kind='bot_block' if blocked else error.kind,
                        retry_after=retry_after,
                    )
                    logger.warning('Publisher pool failed [%s]: %s', doi, error.kind)
                    failures += 1
                    if failures >= CFG.PUBLISHER_MAX_CONSECUTIVE_FAILURES:
                        logger.warning(
                            'Publisher %s: stopping remaining article page access '
                            'for this run after %s consecutive article page failures',
                            publisher, failures,
                        )
                        break
                time.sleep(random.uniform(CFG.PUBLISHER_PAGE_DELAY_MIN,
                                          CFG.PUBLISHER_PAGE_DELAY_MAX))
        finally:
            browser.close()
