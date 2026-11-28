"""
Phase E2: MinerU PDF full-text parsing.
"""

import inspect
import logging
import random
import time
from datetime import datetime

from common import format_error_for_record
from config import BROWSER_SESSION_DIR, CFG, MINERU_OUTPUT_DIR
from db.database import FetchStatus
from pipeline.base import SCRAPER_MAP, record_browser_event
from processors.mineru_paper_parser import MinerUParser
from sources.fulltext import is_probable_pdf_url, resolve_candidates
from sources.publisher import BasePublisherScraper

logger = logging.getLogger(__name__)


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
    return False


def _launch_downloader(db, publisher, downloader_class, session_dir, proxy,
                       preferred_backend=None):
    """Launch an E2 downloader with configured backend fallback."""
    primary = preferred_backend or CFG.BROWSER_PRIMARY_BACKEND
    fallback = CFG.BROWSER_FALLBACK_BACKEND
    backends = [primary] + ([fallback] if fallback != primary else [])
    last_error = None
    for index, backend in enumerate(backends):
        backend_session_dir = session_dir / f"backend_{backend}"
        backend_session_dir.mkdir(parents=True, exist_ok=True)
        downloader = downloader_class(backend_session_dir)
        is_fallback = (
            backend == fallback and backend != CFG.BROWSER_PRIMARY_BACKEND
        )
        started = time.monotonic()
        try:
            parameters = inspect.signature(
                downloader.start_browser,
            ).parameters
            if "backend" in parameters:
                downloader.start_browser(proxy, backend=backend)
            else:
                downloader.start_browser(proxy)
            if not hasattr(downloader, "browser_backend"):
                downloader.browser_backend = backend
            downloader.is_fallback_backend = is_fallback
            record_browser_event(
                db,
                "E2", publisher, None, "launch", backend, "success",
                duration_ms=round((time.monotonic() - started) * 1000),
                is_fallback=is_fallback,
                fallback_kind="launch_backend" if is_fallback else None,
                retry_index=index,
            )
            return downloader
        except Exception as error:
            last_error = error
            record_browser_event(
                db,
                "E2", publisher, None, "launch", backend, "failed",
                failure_kind="launch_error", error=str(error),
                duration_ms=round((time.monotonic() - started) * 1000),
                is_fallback=is_fallback,
                fallback_kind="launch_backend" if is_fallback else None,
                retry_index=index,
            )
            downloader.close()
    raise last_error


def _is_fallback_downloader(downloader):
    """Return whether the active downloader represents a fallback backend."""
    return bool(getattr(downloader, "is_fallback_backend", False))


def _fallback_event_fields(downloader):
    """Return unambiguous audit fields for the active downloader backend."""
    if not _is_fallback_downloader(downloader):
        return {"is_fallback": False}
    return {
        "is_fallback": True,
        "fallback_kind": "task_backend",
        "retry_index": 1,
    }


def _switch_downloader_backend(db, publisher, downloader, downloader_class,
                               session_dir, proxy, target_backend):
    """Replace an active downloader without nesting sync Playwright loops.

    Parameters
    ----------
    db : DatabaseClient
        Database used for browser audit events.
    publisher : str
        Publisher key for audit events.
    downloader : BasePublisherScraper
        Currently active downloader. It is closed before the replacement is
        launched because Playwright sync managers cannot be nested safely.
    downloader_class : type
        Scraper class used to create the replacement.
    session_dir : pathlib.Path
        Base browser session directory.
    proxy : dict or None
        Publisher-specific proxy configuration.
    target_backend : str
        Browser backend to activate.

    Returns
    -------
    tuple
        ``(active_downloader, launch_error)``. When the target backend cannot
        start, the primary backend is restored when possible and the original
        target launch exception is returned.
    """
    downloader.close()
    try:
        replacement = _launch_downloader(
            db, publisher, downloader_class, session_dir, proxy,
            preferred_backend=target_backend,
        )
        return replacement, None
    except Exception as launch_error:
        try:
            restored = _launch_downloader(
                db, publisher, downloader_class, session_dir, proxy,
                preferred_backend=CFG.BROWSER_PRIMARY_BACKEND,
            )
        except Exception:
            raise launch_error
        return restored, launch_error


def _failure_kind(error):
    """Classify a download error for audit and future retry policy."""
    message = str(error).lower()
    if "bot block" in message or "captcha" in message:
        return "bot_block"
    if "accepted paper" in message or "not_yet_published" in message:
        return "not_yet_published"
    if "403" in message or "401" in message or "login" in message:
        return "auth_required"
    if "429" in message or "rate" in message:
        return "rate_limited"
    if "timeout" in message:
        return "timeout"
    if "invalid pdf" in message or "no pdf" in message:
        return "invalid_pdf"
    return "download_error"


def _select_download_candidates(candidates, publisher_pdf_url, has_page_parser):
    """Select candidates that are safe to pass to the PDF transport.

    When a publisher scraper is available, its article page is the source of
    truth for a missing PDF URL.  Landing-page-only candidates from Crossref
    or OpenAlex must not be treated as direct PDF endpoints after that page
    lookup fails.  A legacy or page-parsed ``publisher_pdf_url`` remains
    authoritative even when its endpoint has an unusual URL shape.

    Parameters
    ----------
    candidates : list of dict
        Full-text candidates returned by ``resolve_candidates``.
    publisher_pdf_url : str or None
        PDF URL already present on the paper row or obtained from the page.
    has_page_parser : bool
        Whether E2 can use a concrete Publisher scraper to resolve the page.

    Returns
    -------
    list of dict
        Candidates suitable for the PDF download loop.
    """
    candidates = list(candidates or [])
    if publisher_pdf_url or not has_page_parser:
        return candidates
    return [
        candidate for candidate in candidates
        if is_probable_pdf_url(candidate.get("url"))
    ]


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
        return bool(saver(url, f"phaseE2_{operation}_{doi}"))
    except Exception as error:
        logger.warning("Could not save E2 HTML snapshot [%s]: %s", doi, error)
        return False


def _is_accepted_url(url):
    """Return whether a Publisher URL denotes an unpublished accepted paper."""
    return "/accepted/" in str(url or "").lower()


def _is_valid_pdf_file(file_path):
    """Return whether ``file_path`` exists and starts with a PDF signature."""
    try:
        if not file_path.is_file() or file_path.stat().st_size <= 0:
            return False
        with file_path.open("rb") as stream:
            return stream.read(5) == b"%PDF-"
    except OSError:
        return False


def phase_e2_mineru(db):
    """Download PDF and parse full text via MinerU API.

    Parameters
    ----------
    db : DatabaseClient
    """
    logger.info("--- Phase E2: MinerU PDF parsing ---")
    if CFG.SKIP_PHASE_E2:
        logger.info("Phase E2: SKIP_PHASE_E2=True, skipping")
        return

    if not CFG.MINERU_TOKEN:
        logger.info("Phase E2: MINERU_TOKEN not configured, skipping")
        return

    papers_with_pdf = db.get_relevance_screen_candidates(
        require_pdf_url=False,
    )
    if not papers_with_pdf:
        logger.info("Phase E2: no PDFs pending")
        return

    logger.info(f"Phase E2: {len(papers_with_pdf)} PDFs pending")

    # Reserve quota before launching any browser. Existing valid local PDFs
    # do not consume quota; failed network attempts do.
    reserved = []
    skipped_count = 0
    deferred_count = 0
    for paper in papers_with_pdf:
        candidates = resolve_candidates(db, paper)
        paper = dict(paper)
        paper["_pdf_candidates"] = candidates
        safe_doi = paper["doi"].replace("/", "_").replace("\\", "_").replace("..", "_")
        local_pdf = MINERU_OUTPUT_DIR / safe_doi / "paper.pdf"
        if _is_valid_pdf_file(local_pdf):
            reserved.append(dict(paper, _quota_reserved=False, _local_pdf=True))
            continue
        # Papers without a URL may still obtain one through the delayed
        # publisher page resolver below.  Do not reserve quota yet.
        if not paper["pdf_url"]:
            if _is_accepted_url(paper.get("page_url")):
                db.update_mineru_error(
                    paper["doi"], "not_yet_published: Accepted Paper",
                    FetchStatus.SKIPPED.value, str(datetime.now()),
                )
                skipped_count += 1
                logger.info("Phase E2 skipped [%s]: not_yet_published", paper["doi"])
                continue
            reserved.append(dict(paper, _quota_reserved=False))
            continue
        if _reserve_pdf_download(db, paper):
            reserved.append(dict(paper, _quota_reserved=True))
        else:
            deferred_count += 1

    papers_with_pdf = reserved
    if not papers_with_pdf:
        logger.info(
            "Phase E2 done: 0 success, 0 failed, %d skipped, %d deferred",
            skipped_count, deferred_count,
        )
        return

    parser = MinerUParser(CFG.MINERU_TOKEN)

    # Group papers by publisher for per-publisher scraper with proper proxy
    papers_by_publisher = {}
    for p in papers_with_pdf:
        publisher = p["publisher"] or "__unknown__"
        papers_by_publisher.setdefault(
            (publisher, bool(p.get("_local_pdf"))), [],
        ).append(dict(p))

    success_count = 0
    failed_count = 0

    for (publisher, local_only), group in papers_by_publisher.items():
        next_download_at = 0.0
        downloader = None
        # 使用独立 session 目录，不碰 publisher 主缓存
        dl_dir = BROWSER_SESSION_DIR / "mineru_download" / publisher
        if not local_only:
            dl_dir.mkdir(parents=True, exist_ok=True)

        # 从 SCRAPER_MAP 获取 scraper 类
        scraper_config = SCRAPER_MAP.get(publisher)
        scraper_class = scraper_config[0] if scraper_config else None

        # 如 publisher 启用了 skip_phase_c_if_crossref_abstract，则需使用
        # 具体 Scraper 类（有 parse_page() 能力）做延迟页面访问补齐 pdf_url。
        # 其他 publisher 使用 BasePublisherScraper（无 parse_page() 开销）。
        has_parse = (
            scraper_class
            and bool(getattr(
                CFG, "PUBLISHER_SKIP_IF_CROSSREF_ABSTRACT", True,
            ))
            and getattr(
                scraper_class, "skip_phase_c_if_crossref_abstract", True,
            )
        )
        downloader_class = scraper_class if has_parse else BasePublisherScraper

        # Source-specific routes apply to every visit to that source.  In
        # particular, E2's lazy Optica page fetch needs the same regional
        # route as Phase C before it can discover or download a PDF.
        proxy = scraper_config[2] if scraper_config else None

        if not local_only:
            logger.info(f"Phase E2: launching browser for '{publisher}' ({len(group)} papers)")
            try:
                downloader = _launch_downloader(
                    db, publisher, downloader_class, dl_dir, proxy,
                )
                logger.info(f"Phase E2: browser ready for '{publisher}'")
            except Exception as e:
                logger.error(f"Phase E2: browser launch failed for '{publisher}': {e}")
                for paper in group:
                    db.update_mineru_error(
                        paper["doi"], f"Browser launch failed: {e}"[:500],
                        FetchStatus.FAILED.value, str(datetime.now()),
                    )
                    if paper.get("_quota_reserved"):
                        db.finish_fulltext_download(paper["doi"], "failed", str(e)[:500])
                    failed_count += 1
                try:
                    downloader.close()
                except Exception:
                    pass
                continue

        # ── 延迟页面访问：补齐 Phase C 跳过导致的缺失 pdf_url ──
        # 仅对启用了 skip_phase_c_if_crossref_abstract 的 publisher 执行：
        # 浏览器已启动，用 parse_page() 提取 citation_pdf_url 后写回 DB。
        lazy_pending = [
            p for p in group
            if not p["pdf_url"]
            and not (
                getattr(scraper_class, "prefer_known_pdf_candidates", False)
                and any(
                    is_probable_pdf_url(candidate.get("url"))
                    for candidate in p.get("_pdf_candidates", [])
                )
            )
            and not _is_valid_pdf_file(
                MINERU_OUTPUT_DIR
                / p["doi"].replace("/", "_").replace("\\", "_")
                .replace("..", "_")
                / "paper.pdf"
            )
        ] if has_parse and not local_only else []
        if lazy_pending:
            logger.info(
                f"{publisher}: lazy page fetch for {len(lazy_pending)} papers"
            )
            for paper in lazy_pending:
                doi = paper["doi"]
                page_url = paper["page_url"]
                if not page_url:
                    continue
                try:
                    started = time.monotonic()
                    downloader.fetch_page(page_url, timeout=30000)
                    parsed = downloader.parse_page()
                    if parsed and parsed.pdf_url:
                        db.update_publisher_pdf_url(doi, parsed.pdf_url)
                        paper["pdf_url"] = parsed.pdf_url
                        paper["_pdf_candidates"] = [{
                            "url": parsed.pdf_url,
                            "source": "publisher",
                            "priority": 100,
                        }]
                        logger.info(
                            f"Lazy fetch OK: {doi} → {parsed.pdf_url}"
                        )
                        record_browser_event(
                            db,
                            "E2", publisher, doi, "lazy_page_fetch",
                            downloader.browser_backend, "success",
                            duration_ms=round(
                                (time.monotonic() - started) * 1000
                            ),
                            **_fallback_event_fields(downloader),
                        )
                    else:
                        raise RuntimeError(
                            f"Lazy fetch returned no pdf_url for {doi}"
                        )
                except Exception as e:
                    _save_e2_error_html(
                        downloader, page_url, doi, "lazy_page_fetch",
                    )
                    record_browser_event(
                        db,
                        "E2", publisher, doi, "lazy_page_fetch",
                        downloader.browser_backend, "failed",
                        failure_kind=type(e).__name__,
                        error=format_error_for_record(e),
                        duration_ms=round(
                            (time.monotonic() - started) * 1000
                        ),
                        **_fallback_event_fields(downloader),
                    )
                    logger.warning(
                        f"Lazy fetch failed [{doi}]: {e}"
                    )
                    if (
                        CFG.BROWSER_FALLBACK_ON_TASK_FAILURE
                        and downloader.browser_backend
                        != CFG.BROWSER_FALLBACK_BACKEND
                    ):
                        downloader, fallback_launch_error = (
                            _switch_downloader_backend(
                                db, publisher, downloader, downloader_class,
                                dl_dir, proxy, CFG.BROWSER_FALLBACK_BACKEND,
                            )
                        )
                        if fallback_launch_error is not None:
                            logger.warning(
                                "Fallback browser launch failed [%s]: %s",
                                doi,
                                fallback_launch_error,
                            )
                        else:
                            fallback_started = time.monotonic()
                            try:
                                downloader.fetch_page(
                                    page_url, timeout=30000,
                                )
                                parsed = downloader.parse_page()
                                if not parsed or not parsed.pdf_url:
                                    raise RuntimeError(
                                        "Fallback lazy fetch returned no pdf_url"
                                    )
                                db.update_publisher_pdf_url(doi, parsed.pdf_url)
                                paper["pdf_url"] = parsed.pdf_url
                                paper["_pdf_candidates"] = [{
                                    "url": parsed.pdf_url,
                                    "source": "publisher",
                                    "priority": 100,
                                }]
                                record_browser_event(
                                    db,
                                    "E2", publisher, doi, "lazy_page_fetch",
                                    downloader.browser_backend,
                                    "success",
                                    duration_ms=round(
                                        (time.monotonic() - fallback_started)
                                        * 1000
                                    ), is_fallback=True,
                                    fallback_kind="task_backend",
                                    retry_index=1,
                                )
                            except Exception as fallback_error:
                                _save_e2_error_html(
                                    downloader, page_url, doi,
                                    "lazy_page_fetch_fallback",
                                )
                                record_browser_event(
                                    db,
                                    "E2", publisher, doi, "lazy_page_fetch",
                                    downloader.browser_backend,
                                    "failed",
                                    failure_kind=type(fallback_error).__name__,
                                    error=format_error_for_record(fallback_error),
                                    duration_ms=round(
                                        (time.monotonic() - fallback_started)
                                        * 1000
                                    ), is_fallback=True,
                                    fallback_kind="task_backend",
                                    retry_index=1,
                                )
                downloader.page.wait_for_timeout(3000)

        try:
            for paper in group:
                doi = paper["doi"]
                pdf_url = paper["pdf_url"]
                page_url = paper["page_url"]
                timestamp = str(datetime.now())

                safe_doi = (
                    doi.replace("/", "_")
                    .replace("\\", "_")
                    .replace("..", "_")
                )
                mineru_output_dir = MINERU_OUTPUT_DIR / safe_doi
                mineru_output_dir.mkdir(parents=True, exist_ok=True)
                pdf_save_path = mineru_output_dir / "paper.pdf"
                local_pdf_is_valid = _is_valid_pdf_file(pdf_save_path)

                # A valid manually imported PDF is sufficient; only network
                # downloads require a URL.
                candidates = paper.get("_pdf_candidates") or []
                download_candidates = _select_download_candidates(
                    candidates, pdf_url, has_parse,
                )
                if not pdf_url and not local_pdf_is_valid and not download_candidates:
                    logger.warning("PDF download failed [%s]: no PDF URL", doi)
                    db.update_mineru_error(
                        doi, "No PDF URL available (lazy fetch failed or Phase C returned empty)",
                        FetchStatus.FAILED.value, timestamp,
                    )
                    failed_count += 1
                    if paper.get("_quota_reserved"):
                        db.finish_fulltext_download(doi, "failed", "No PDF URL")
                    continue

                if not local_pdf_is_valid and not paper.get("_quota_reserved"):
                    if not _reserve_pdf_download(db, paper):
                        deferred_count += 1
                        continue
                    paper["_quota_reserved"] = True

                network_attempted = False
                operation = "PDF download"
                try:
                    # Reuse existing PDF if already downloaded and valid
                    if local_pdf_is_valid:
                        logger.info(f"PDF already exists, reusing: {pdf_save_path}")
                    elif pdf_save_path.exists():
                        logger.warning(
                            "Existing PDF is invalid, re-downloading: %s",
                            pdf_save_path,
                        )
                        pdf_save_path.unlink()
                    if not pdf_save_path.exists():
                        remaining_delay = next_download_at - time.monotonic()
                        if remaining_delay > 0:
                            time.sleep(remaining_delay)
                        network_attempted = True
                        download_errors = []
                        pdf_bytes = None
                        candidates = download_candidates or [
                            {"url": pdf_url, "source": "publisher"}
                        ]
                        for candidate in candidates:
                            candidate_url = candidate.get("url")
                            if not candidate_url:
                                continue
                            try:
                                download_started = time.monotonic()
                                logger.info("Downloading PDF: %s ← %s", doi, candidate_url)
                                candidate_bytes = downloader.download_pdf(
                                    candidate_url, page_url=page_url,
                                )
                                if candidate_bytes and candidate_bytes[:5] == b"%PDF-":
                                    pdf_bytes = candidate_bytes
                                    paper["_selected_location"] = candidate
                                    record_browser_event(
                                        db,
                                        "E2", publisher, doi, "pdf_download",
                                        downloader.browser_backend, "success",
                                        duration_ms=round(
                                            (time.monotonic() - download_started)
                                            * 1000
                                        ),
                                        **_fallback_event_fields(downloader),
                                    )
                                    break
                                download_errors.append(
                                    f"{candidate_url}: invalid PDF content"
                                )
                                _save_e2_error_html(
                                    downloader, candidate_url, doi,
                                    "pdf_download",
                                )
                                record_browser_event(
                                    db, "E2", publisher, doi, "pdf_download",
                                    downloader.browser_backend, "failed",
                                    failure_kind="invalid_pdf",
                                    error="invalid PDF content",
                                    duration_ms=round(
                                        (time.monotonic() - download_started)
                                        * 1000
                                    ),
                                    **_fallback_event_fields(downloader),
                                )
                            except Exception as error:
                                if _failure_kind(error) == "not_yet_published":
                                    record_browser_event(
                                        db, "E2", publisher, doi, "pdf_download",
                                        downloader.browser_backend, "skipped",
                                        failure_kind="not_yet_published",
                                        error=format_error_for_record(error),
                                        **_fallback_event_fields(downloader),
                                    )
                                    raise
                                _save_e2_error_html(
                                    downloader, candidate_url, doi,
                                    "pdf_download",
                                )
                                record_browser_event(
                                    db,
                                    "E2", publisher, doi, "pdf_download",
                                    downloader.browser_backend, "failed",
                                    failure_kind=_failure_kind(error),
                                    error=format_error_for_record(error),
                                    duration_ms=round(
                                        (time.monotonic() - download_started)
                                        * 1000
                                    ),
                                    **_fallback_event_fields(downloader),
                                )
                                download_errors.append(f"{candidate_url}: {error}")
                        if (
                            not pdf_bytes
                            and CFG.BROWSER_FALLBACK_ON_TASK_FAILURE
                            and downloader.browser_backend
                            != CFG.BROWSER_FALLBACK_BACKEND
                        ):
                            downloader, fallback_launch_error = (
                                _switch_downloader_backend(
                                    db, publisher, downloader, downloader_class,
                                    dl_dir, proxy, CFG.BROWSER_FALLBACK_BACKEND,
                                )
                            )
                            if fallback_launch_error is not None:
                                download_errors.append(
                                    "fallback launch: "
                                    f"{fallback_launch_error}"
                                )
                            else:
                                for candidate in candidates:
                                    candidate_url = candidate.get("url")
                                    if not candidate_url:
                                        continue
                                    download_started = time.monotonic()
                                    try:
                                        candidate_bytes = downloader.download_pdf(
                                            candidate_url, page_url=page_url,
                                        )
                                        if candidate_bytes and candidate_bytes[:5] == b"%PDF-":
                                            pdf_bytes = candidate_bytes
                                            paper["_selected_location"] = candidate
                                            record_browser_event(
                                                db,
                                                "E2", publisher, doi,
                                                "pdf_download",
                                                downloader.browser_backend,
                                                "success",
                                                duration_ms=round(
                                                    (time.monotonic()
                                                     - download_started) * 1000
                                                ), is_fallback=True,
                                                fallback_kind="task_backend",
                                                retry_index=1,
                                            )
                                            break
                                        record_browser_event(
                                            db,
                                            "E2", publisher, doi,
                                            "pdf_download",
                                            downloader.browser_backend,
                                            "failed",
                                            failure_kind="invalid_pdf",
                                            error="invalid PDF content",
                                            duration_ms=round(
                                                (time.monotonic()
                                                 - download_started) * 1000
                                            ), is_fallback=True,
                                            fallback_kind="task_backend",
                                            retry_index=1,
                                        )
                                        download_errors.append(
                                            "fallback "
                                            f"{candidate_url}: invalid PDF content"
                                        )
                                        _save_e2_error_html(
                                            downloader, candidate_url, doi,
                                            "pdf_download_fallback",
                                        )
                                    except Exception as error:
                                        if _failure_kind(error) == "not_yet_published":
                                            record_browser_event(
                                                db, "E2", publisher, doi, "pdf_download",
                                                downloader.browser_backend, "skipped",
                                                failure_kind="not_yet_published",
                                                error=format_error_for_record(error),
                                                **_fallback_event_fields(downloader),
                                            )
                                            raise
                                        _save_e2_error_html(
                                            downloader, candidate_url, doi,
                                            "pdf_download_fallback",
                                        )
                                        record_browser_event(
                                            db,
                                            "E2", publisher, doi,
                                            "pdf_download",
                                            downloader.browser_backend,
                                            "failed",
                                            failure_kind=_failure_kind(error),
                                            error=format_error_for_record(error),
                                            duration_ms=round(
                                                (time.monotonic()
                                                 - download_started) * 1000
                                            ), is_fallback=True,
                                            fallback_kind="task_backend",
                                            retry_index=1,
                                        )
                                        download_errors.append(
                                            f"fallback {candidate_url}: {error}"
                                        )
                        if not pdf_bytes:
                            raise RuntimeError("; ".join(download_errors)[:500] or
                                               "No PDF candidate succeeded")

                        pdf_save_path.write_bytes(pdf_bytes)
                        logger.info(f"PDF saved ({len(pdf_bytes)} bytes): {pdf_save_path}")
                        del pdf_bytes  # 释放 PDF 原始字节，避免堆积在内存中

                    operation = "MinerU parsing"
                    mineru_output_dir = parser.parse_pdf(
                        pdf_save_path, output_dir=mineru_output_dir,
                    )
                    full_md_path = mineru_output_dir / "full.md"

                    if full_md_path.exists():
                        rel_dir = str(mineru_output_dir.relative_to(MINERU_OUTPUT_DIR.parent))
                        db.update_mineru_result(
                            doi, "", rel_dir,
                            FetchStatus.SUCCESS.value, timestamp,
                        )
                        success_count += 1
                        if paper.get("_quota_reserved"):
                            diagnostics = dict(
                                getattr(downloader, "last_download_diagnostics", {})
                            )
                            diagnostics.update({
                                "location_source": (paper.get(
                                    "_selected_location", {}
                                ).get("source", "publisher")),
                                "failure_kind": None,
                            })
                            db.finish_fulltext_download(
                                doi, "success", details=diagnostics,
                            )
                        logger.info(f"MinerU success: {doi} ({full_md_path.stat().st_size} bytes)")
                    else:
                        raise RuntimeError("MinerU output missing full.md")

                except Exception as e:
                    failure_kind = _failure_kind(e)
                    if failure_kind == "not_yet_published":
                        skipped_count += 1
                        logger.info("Phase E2 skipped [%s]: %s", doi, e)
                    else:
                        logger.warning("%s failed [%s]: %s", operation, doi, e)
                    terminal_status = (
                        FetchStatus.SKIPPED.value
                        if failure_kind == "not_yet_published"
                        else FetchStatus.FAILED.value
                    )
                    db.update_mineru_error(
                        doi, format_error_for_record(e), terminal_status, timestamp,
                    )
                    if terminal_status == FetchStatus.FAILED.value:
                        failed_count += 1
                    if paper.get("_quota_reserved"):
                        diagnostics = dict(
                            getattr(downloader, "last_download_diagnostics", {})
                        )
                        diagnostics.update({
                            "location_source": (paper.get(
                                "_selected_location", {}
                            ).get("source", "publisher")),
                            "failure_kind": failure_kind,
                        })
                        db.finish_fulltext_download(
                            doi,
                            "skipped" if failure_kind == "not_yet_published"
                            else "failed",
                            format_error_for_record(e), diagnostics,
                        )

                if network_attempted:
                    next_download_at = time.monotonic() + random.uniform(
                        CFG.FULLTEXT_DOWNLOAD_DELAY_MIN,
                        CFG.FULLTEXT_DOWNLOAD_DELAY_MAX,
                    )

        finally:
            if downloader is not None:
                try:
                    downloader.close()
                except Exception:
                    pass

    close_parser = getattr(parser, "close", None)
    if close_parser:
        close_parser()
    logger.info(
        "Phase E2 done: %d success, %d failed, %d skipped, %d deferred",
        success_count, failed_count, skipped_count, deferred_count,
    )
