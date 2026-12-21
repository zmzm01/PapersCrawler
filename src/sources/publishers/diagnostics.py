"""Capture navigation and prewarm evidence without URL credentials or queries."""

import time
from collections import Counter
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit

from sources.response_evidence import response_evidence

from . import logger


def _diagnostic_url(url):
    if not isinstance(url, str) or not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1],
                       parts.path, "", ""))


@contextmanager
def _observe_main_response(page, update):
    def responded(response):
        try:
            request = response.request
            if request.is_navigation_request() and request.frame == page.main_frame:
                fields = response_evidence(response)
                if fields:
                    update(fields)
        except Exception:
            # A redirect can invalidate the frame before Playwright reports it.
            return

    subscribe = getattr(page, "on", None)
    subscribed = False
    try:
        if callable(subscribe):
            subscribe("response", responded)
            subscribed = True
    except Exception:
        logger.debug("Could not observe source response", exc_info=True)
    try:
        yield
    finally:
        if subscribed:
            try:
                page.remove_listener("response", responded)
            except Exception:
                logger.debug("Could not remove response observer", exc_info=True)


@contextmanager
def _observe_pdf_prewarm(page):
    started = time.monotonic()
    pending = {}
    failures = Counter()
    document = {}

    def group(request):
        return (urlsplit(_diagnostic_url(request.url) or "").hostname or "",
                request.resource_type)

    def requested(request):
        if not request.is_navigation_request():
            pending[request] = group(request)

    def finished(request):
        pending.pop(request, None)

    def failed(request):
        resource = pending.pop(request, None)
        if resource is not None:
            failures[resource] += 1

    def responded(response):
        request = response.request
        try:
            if request.is_navigation_request() and request.frame == page.main_frame:
                document.update(
                    document_http_status=response.status,
                    document_response_ms=round((time.monotonic() - started) * 1000),
                )
        except Exception:
            # Playwright can report a navigation before its frame exists.
            pass

    def snapshot():
        # Copy request counts before querying the browser, which can dispatch
        # further network events while evaluating the ready state.
        result = dict(document)
        for key, counts in (("pending", Counter(pending.values())),
                            ("failed", failures)):
            result[key] = [
                {"host": host, "type": kind, "count": count}
                for (host, kind), count in counts.most_common(10)
            ]
        result["page_url"] = _diagnostic_url(page.url)
        try:
            result["ready_state"] = page.locator(":root").evaluate(
                "() => document.readyState", timeout=250,
            )
        except Exception:
            result["ready_state"] = None
        return result

    handlers = (("request", requested), ("requestfinished", finished),
                ("requestfailed", failed), ("response", responded))
    registered = []
    try:
        for name, handler in handlers:
            page.on(name, handler)
            registered.append((name, handler))
        yield snapshot
    finally:
        for name, handler in registered:
            page.remove_listener(name, handler)
