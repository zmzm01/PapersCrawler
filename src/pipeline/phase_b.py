"""
Phase B: CrossRef metadata enrichment.
"""

import json
import logging
from datetime import datetime

import requests

from common import format_error_for_record
from config import CFG
from db.database import DatabaseClient, FetchStatus
from pipeline.access import pause_publisher, publisher_paused
from pipeline.article_types import _crossref_notice, _title_reason
from sources.crossref import CrossrefClient, NotFoundError
from sources.openalex import (
    OpenAlexAccessDenied,
    OpenAlexClient,
    OpenAlexNotFoundError,
    OpenAlexRateLimited,
)

logger = logging.getLogger(__name__)

__all__ = ["phase_b_crossref", "DatabaseClient"]


def _crossref_links(metadata):
    """Extract external full-text links from a Crossref metadata object."""
    links = []
    for link in (getattr(metadata, "raw", None) or {}).get("link", []):
        url = link.get("URL") if isinstance(link, dict) else None
        if url:
            links.append({
                "url": url,
                "source": "crossref",
                "is_oa": bool(link.get("content-version") == "vor"),
                "version": link.get("content-version"),
                "license": None,
            })
    return links


def _merge_openalex_result(db, doi: str, timestamp: str, metadata, error) -> str:
    """Isolate malformed metadata to one DOI without masking database failures."""
    if metadata is not None:
        try:
            db.update_openalex_metadata(doi, metadata, timestamp)
        except (ValueError, TypeError, AttributeError, OverflowError) as merge_error:
            error = merge_error
        else:
            db.update_openalex_status(doi, FetchStatus.SUCCESS.value, None, timestamp)
            if hasattr(db, "get_metadata_gaps"):
                missing = db.get_metadata_gaps(doi)
            else:
                fields = ("title", "authors", "published", "abstract")
                if isinstance(metadata, dict):
                    missing = [field for field in fields if not metadata.get(field)]
                else:
                    missing = [field for field in fields if not getattr(metadata, field, None)]
            outcome = "incomplete" if missing else "complete"
            logger.info(
                "OpenAlex fallback [%s]: %s; missing fields: %s",
                doi, outcome, ", ".join(missing) or "none",
            )
            return outcome

    if error is None:
        error = RuntimeError("No OpenAlex result")
    if isinstance(error, OpenAlexNotFoundError):
        status = FetchStatus.SKIPPED.value
        outcome = "not_found"
        logger.info("OpenAlex fallback [%s]: no record", doi)
    else:
        status = FetchStatus.FAILED.value
        outcome = "failed"
        logger.warning("OpenAlex fallback failed [%s]: %s", doi, error)
    db.update_openalex_status(doi, status, format_error_for_record(error), timestamp)
    return outcome


def _fetch_openalex_fallbacks(db, fallback_tasks):
    """Fetch queued OpenAlex fallbacks concurrently, then merge serially."""
    if (not fallback_tasks or not CFG.OPENALEX_ENABLED
            or not hasattr(db, "update_openalex_metadata")):
        if fallback_tasks:
            logger.info(
                "OpenAlex fallback unavailable: %d paper(s) remain unresolved",
                len(fallback_tasks),
            )
        return
    if publisher_paused(db, "openalex"):
        logger.info("OpenAlex metadata fallback deferred by source cooldown")
        return
    counts = {"complete": 0, "incomplete": 0, "not_found": 0, "failed": 0}
    client = OpenAlexClient(
        api_key=CFG.OPENALEX_API_KEY,
        timeout=CFG.OPENALEX_TIMEOUT,
        max_retries=CFG.OPENALEX_MAX_ATTEMPTS,
        requests_per_second=CFG.OPENALEX_REQUESTS_PER_SECOND,
        backoff_max_seconds=CFG.OPENALEX_BACKOFF_MAX_SECONDS,
    )
    try:
        metadata_by_doi, errors_by_doi = client.fetch_many(
            [doi for doi, _ in fallback_tasks],
            max_concurrency=CFG.OPENALEX_MAX_CONCURRENCY,
            return_errors=True,
        )
    except Exception as error:
        logger.exception("OpenAlex fallback batch failed")
        metadata_by_doi = {}
        errors_by_doi = {doi: error for doi, _ in fallback_tasks}
    finally:
        client.close()

    cooldown = max(
        (error.seconds for error in errors_by_doi.values()
         if isinstance(error, OpenAlexRateLimited)),
        default=0,
    )
    if cooldown:
        pause_publisher(db, "openalex", cooldown)
    if any(isinstance(error, OpenAlexAccessDenied) for error in errors_by_doi.values()):
        pause_publisher(db, "openalex", 3600)

    for doi, timestamp in fallback_tasks:
        outcome = _merge_openalex_result(
            db, doi, timestamp, metadata_by_doi.get(doi), errors_by_doi.get(doi),
        )
        counts[outcome] += 1
    logger.info(
        "OpenAlex fallback done: %d complete, %d incomplete, %d not found, %d failed",
        counts["complete"], counts["incomplete"], counts["not_found"], counts["failed"],
    )


def _aps_vor_url(doi, metadata):
    """Match an APS version of record to the requested DOI and publisher URL."""
    raw = metadata.raw
    if raw["DOI"].casefold() != doi.casefold():
        raise ValueError("Crossref DOI mismatch")
    expected = {
        f"{scheme}://{path}".casefold()
        for scheme in ("http", "https")
        for path in (f"link.aps.org/article/{doi}",
                     f"harvest.aps.org/v2/journals/articles/{doi}/fulltext")
    }
    for link in raw.get("link", []):
        if link.get("content-version") == "vor" and link["URL"].casefold() in expected:
            return link["URL"]
    return None


def _refresh_aps_rechecks(db, budget):
    """Bound background lookups and leave normal Phase C checks independent."""
    if not budget or not hasattr(type(db), "due_aps_rechecks"):
        return
    dois = db.due_aps_rechecks(min(20, budget))
    if not dois:
        return
    found = 0
    with CrossrefClient(mailto=CFG.CROSSREF_MAILTO, timeout=CFG.REQUEST_TIMEOUT,
                        max_retries=1) as client:
        for doi in dois:
            try:
                url = _aps_vor_url(doi, client.fetch_by_doi(doi))
            except NotFoundError:
                continue
            except requests.RequestException as error:
                logger.warning("APS recheck stopped [%s]: %s", doi, type(error).__name__)
                break
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                logger.warning("Invalid APS recheck [%s]: %s", doi, type(error).__name__)
                continue
            db.record_aps_recheck(doi, url)
            found += int(bool(url))
    logger.info("Phase B APS: %d selected, %d version-of-record hints", len(dois), found)


def phase_b_crossref(db):
    """Enrich paper metadata via CrossRef API.

    Parameters
    ----------
    db : DatabaseClient
    """
    if CFG.SKIP_PHASE_B:
        logger.info("Phase B: CFG.SKIP_PHASE_B=True, skipping")
        return
    logger.info("--- Phase B: CrossRef metadata ---")
    paper_tasks = db.get_pendings("cr_metadata_fetched_status")
    if CFG.MAX_PAPERS_PER_PHASE:
        paper_tasks = paper_tasks[:CFG.MAX_PAPERS_PER_PHASE]
    remaining = (max(0, CFG.MAX_PAPERS_PER_PHASE - len(paper_tasks))
                 if CFG.MAX_PAPERS_PER_PHASE else 50)
    retries = []
    if CFG.OPENALEX_ENABLED and remaining and hasattr(type(db), "get_openalex_mismatches"):
        retries = db.get_openalex_mismatches(min(50, remaining))
    recheck_budget = remaining - len(retries) if CFG.MAX_PAPERS_PER_PHASE else 20
    if not paper_tasks:
        _refresh_aps_rechecks(db, recheck_budget)
        _fetch_openalex_fallbacks(db, [(doi, str(datetime.now())) for doi in retries])
        logger.info("Phase B: no pending Crossref papers")
        return

    crClient = CrossrefClient(
        mailto=CFG.CROSSREF_MAILTO, timeout=CFG.REQUEST_TIMEOUT,
    )
    logger.info(f"Phase B: {len(paper_tasks)} papers pending")
    openalex_fallback_tasks = [(doi, str(datetime.now())) for doi in retries]

    for paper_task in paper_tasks:
        paperDOI = paper_task["doi"]
        timestamp = str(datetime.now())

        try:
            crossrefPaper = crClient.fetch_by_doi(paperDOI)

            if (CFG.PREFETCH_NON_RESEARCH and hasattr(type(db), "exclude_article")
                    and "article_filter" in paper_task.keys() and not paper_task["article_filter"]):
                reason = _crossref_notice(getattr(crossrefPaper, "raw", None), paperDOI)
                reason = reason or _title_reason(paper_task["publisher"], crossrefPaper.title)
                if reason:
                    db.exclude_article(paperDOI, reason)
                    continue

            if not crossrefPaper.authors:
                # 设计契约：作者为空视为 FAILED（tasks.md 2026-05-23 / design.md）
                # 不再走 SUCCESS 分支，避免下游 Phase F/E 拿不到作者信息时静默失败
                logger.warning(f"CrossRef author data missing: {paperDOI}")
                db.update_error_message(
                    paperDOI, "cr_metadata_fetched_status",
                    FetchStatus.FAILED.value,
                    "cr_metadata_fetched_error", "CrossRef returned no authors",
                    "cr_metadata_fetched_date", timestamp,
                )
                # Crossref can still provide useful title/abstract/links even
                # when its author list is incomplete. Persist those fields,
                # then let OpenAlex fill only what remains missing.
                db.update_crossref_metadata(
                    paperDOI, crossrefPaper.title, "",
                    crossrefPaper.published, crossrefPaper.abstract or "",
                    _crossref_links(crossrefPaper),
                )
                openalex_fallback_tasks.append((paperDOI, timestamp))
            else:
                authors_json = json.dumps(crossrefPaper.authors, ensure_ascii=False)
                db.update_crossref_metadata(
                    paperDOI, crossrefPaper.title,
                    authors_json, crossrefPaper.published,
                    crossrefPaper.abstract or "",
                    _crossref_links(crossrefPaper),
                )
                db.update_process_status(
                    paperDOI, "cr_metadata_fetched_status",
                    FetchStatus.SUCCESS.value,
                    "cr_metadata_fetched_date", timestamp,
                )
                missing_crossref_fields = any((
                    not crossrefPaper.title,
                    not crossrefPaper.authors,
                    not crossrefPaper.published,
                    not crossrefPaper.abstract,
                ))
                if not missing_crossref_fields:
                    if hasattr(db, "update_openalex_status"):
                        db.update_openalex_status(
                            paperDOI, FetchStatus.SKIPPED.value,
                            "Crossref abstract available", timestamp,
                        )
                else:
                    openalex_fallback_tasks.append((paperDOI, timestamp))

        except NotFoundError as e:
            logger.warning(f"CrossRef no record: {paperDOI}")
            db.update_error_message(
                paperDOI, "cr_metadata_fetched_status",
                FetchStatus.FAILED.value,
                "cr_metadata_fetched_error", format_error_for_record(e),
                "cr_metadata_fetched_date", timestamp,
            )
            openalex_fallback_tasks.append((paperDOI, timestamp))

        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code == 429:
                logger.warning(f"CrossRef rate limited (429) [{paperDOI}]")
            else:
                logger.error(f"CrossRef HTTP error [{paperDOI}]: {e}")
            db.update_error_message(
                paperDOI, "cr_metadata_fetched_status",
                FetchStatus.FAILED.value,
                "cr_metadata_fetched_error", format_error_for_record(e),
                "cr_metadata_fetched_date", timestamp,
            )
            openalex_fallback_tasks.append((paperDOI, timestamp))

        except Exception as e:
            logger.exception("CrossRef failed [%s]", paperDOI)
            db.update_error_message(
                paperDOI, "cr_metadata_fetched_status",
                FetchStatus.FAILED.value,
                "cr_metadata_fetched_error", format_error_for_record(e),
                "cr_metadata_fetched_date", timestamp,
            )
            openalex_fallback_tasks.append((paperDOI, timestamp))

    _fetch_openalex_fallbacks(db, openalex_fallback_tasks)
    close_client = getattr(crClient, "close", None)
    if close_client:
        close_client()
    _refresh_aps_rechecks(db, recheck_budget)
    logger.info(
        "Phase B done: %d processed, %d OpenAlex fallback queued",
        len(paper_tasks), len(openalex_fallback_tasks),
    )
