"""Manual relevance decisions and audit cohorts."""

import logging
from urllib.parse import quote, urlencode, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from config import DATA_DIR
from db.database import DataBaseDOINotExists

from ..shared import _external_paper_url, _is_report_path_in_directory, open_database, templates

router = APIRouter()


class RelevanceReviewPayload(BaseModel):
    """JSON payload submitted by the manual relevance review form."""

    doi: str
    decision: str
    notes: str = ""
    reviewer: str = ""
    scope: str = "fulltext"
    cohort: str = ""
    expected_review_id: int | None = Field(default=None, ge=0)


def _review_queue_url(**overrides) -> str:
    """Build an internal review queue URL from validated filter values."""
    parameters = {
        key: value for key, value in overrides.items()
        if value not in (None, "", False)
    }
    query = urlencode(parameters)
    return f"/relevance-review?{query}" if query else "/relevance-review"


def _safe_review_return_url(return_to: str, fallback: str) -> str:
    """Accept only a local relevance-review queue URL for back navigation."""
    if not return_to:
        return fallback
    parsed = urlsplit(return_to)
    if (
        not parsed.scheme
        and not parsed.netloc
        and parsed.path == "/relevance-review"
    ):
        return return_to
    return fallback


def _resolve_mineru_fulltext(output_dir: str):
    """Resolve a stored MinerU directory to its safe ``full.md`` path.

    Parameters
    ----------
    output_dir : str
        Relative output directory stored in the papers table.

    Returns
    -------
    Path or None
        Full-text path when it remains inside ``DATA_DIR`` and exists.
    """
    if not output_dir:
        return None
    candidate = (DATA_DIR / output_dir / "full.md").resolve()
    if not _is_report_path_in_directory(candidate, DATA_DIR):
        return None
    if not candidate.is_file():
        return None
    return candidate


@router.get("/relevance-review", response_class=HTMLResponse)
def relevance_review_page(
    request: Request,
    status: str = "pending",
    category: str = "all",
    confidence: str = "all",
    disagreement: bool = False,
    search: str = "",
    sort: str = "priority",
    page: int = 1,
    per_page: int = 50,
    scope: str = "fulltext",
    cohort: str = "",
):
    """Render the manual relevance review queue."""
    page = max(1, page)
    per_page = per_page if per_page in (50, 100, 200) else 50
    sort_by = sort if sort in ("priority", "summary") else "priority"
    review_scope = scope if scope in ("fulltext", "screen-audit") else "fulltext"
    offset = (page - 1) * per_page
    with open_database() as db:
        audit_cohorts = db.get_relevance_audit_cohorts()
        cohort_names = {row["cohort"] for row in audit_cohorts}
        selected_cohort = cohort if cohort in cohort_names else (
            audit_cohorts[0]["cohort"] if audit_cohorts else ""
        )
        if review_scope == "screen-audit" and selected_cohort:
            papers = db.get_relevance_audit_queue(
                selected_cohort, status_filter=status, search_text=search,
                limit=per_page, offset=offset,
            )
            total_count = db.count_relevance_audit_queue(
                selected_cohort, status_filter=status, search_text=search,
            )
            pending_count = db.count_relevance_audit_queue(
                selected_cohort, status_filter="pending",
            )
            reviewed_count = db.count_relevance_audit_queue(
                selected_cohort, status_filter="reviewed",
            )
        elif review_scope == "screen-audit":
            papers = []
            total_count = pending_count = reviewed_count = 0
        else:
            papers = db.get_relevance_review_queue(
                status_filter=status,
                category_filter=category,
                confidence_filter=confidence,
                disagreement_only=disagreement,
                search_text=search,
                sort_by=sort_by,
                limit=per_page,
                offset=offset,
            )
            total_count = db.count_relevance_review_queue(
                status_filter=status,
                category_filter=category,
                confidence_filter=confidence,
                disagreement_only=disagreement,
                search_text=search,
            )
            pending_count = db.count_relevance_review_queue(
                status_filter="pending",
            )
            reviewed_count = db.count_relevance_review_queue(
                status_filter="reviewed",
            )
    total_pages = max(1, (total_count + per_page - 1) // per_page)
    current_queue_url = _review_queue_url(
        scope=review_scope,
        cohort=selected_cohort if review_scope == "screen-audit" else "",
        status=status,
        category=category,
        confidence=confidence,
        disagreement=disagreement,
        search=search,
        sort=sort_by,
        page=min(page, total_pages),
        per_page=per_page,
    )
    scope_parameters = {
        "status": status,
        "category": category,
        "confidence": confidence,
        "disagreement": disagreement,
        "search": search,
        "sort": sort_by,
        "per_page": per_page,
    }
    fulltext_scope_url = _review_queue_url(
        scope="fulltext", **scope_parameters,
    )
    audit_scope_url = _review_queue_url(
        scope="screen-audit", cohort=selected_cohort, **scope_parameters,
    )
    detail_urls = {
        paper["doi"]: (
            f"/relevance-review/{quote(paper['doi'], safe='/')}?"
            + urlencode({
                "scope": review_scope,
                "cohort": selected_cohort,
                "return_to": current_queue_url,
            })
        )
        for paper in papers
    }
    random_url = "/relevance-review/random?" + urlencode({
        "scope": review_scope,
        "cohort": selected_cohort,
        "return_to": current_queue_url,
    })
    reset_filters_url = _review_queue_url(
        scope=review_scope,
        cohort=selected_cohort if review_scope == "screen-audit" else "",
    )
    has_active_filters = any((
        status != "pending",
        category != "all",
        confidence != "all",
        disagreement,
        bool(search),
        sort_by != "priority",
        per_page != 50,
    ))
    return templates.TemplateResponse(request, "relevance_review.html", {
        "papers": papers,
        "status_filter": status,
        "category_filter": category,
        "confidence_filter": confidence,
        "disagreement_only": disagreement,
        "search_text": search,
        "sort_by": sort_by,
        "page": min(page, total_pages),
        "per_page": per_page,
        "total_count": total_count,
        "total_pages": total_pages,
        "pending_count": pending_count,
        "reviewed_count": reviewed_count,
        "review_scope": review_scope,
        "audit_cohorts": audit_cohorts,
        "selected_cohort": selected_cohort,
        "detail_urls": detail_urls,
        "random_url": random_url,
        "reset_filters_url": reset_filters_url,
        "has_active_filters": has_active_filters,
        "fulltext_scope_url": fulltext_scope_url,
        "audit_scope_url": audit_scope_url,
    })


@router.get("/relevance-review/random")
def random_relevance_review(
    scope: str = "fulltext",
    cohort: str = "",
    return_to: str = "",
):
    """Redirect to a random pending item in the selected review scope."""
    review_scope = scope if scope in ("fulltext", "screen-audit") else "fulltext"
    with open_database() as db:
        if review_scope == "screen-audit":
            doi = db.get_random_relevance_audit_doi(cohort, pending_only=True)
        else:
            doi = db.get_random_relevance_review_doi(pending_only=True)
    fallback_url = _review_queue_url(scope=review_scope, cohort=cohort)
    queue_url = _safe_review_return_url(return_to, fallback_url)
    query = urlencode({
        "scope": review_scope,
        "cohort": cohort,
        "return_to": queue_url,
    })
    if not doi:
        return RedirectResponse(queue_url, status_code=303)
    encoded_doi = quote(doi, safe="/")
    return RedirectResponse(
        f"/relevance-review/{encoded_doi}?{query}", status_code=303,
    )


@router.get("/relevance-review/{doi:path}", response_class=HTMLResponse)
def relevance_review_detail(
    request: Request,
    doi: str,
    scope: str = "fulltext",
    cohort: str = "",
    return_to: str = "",
):
    """Render one paper and its current manual review state."""
    review_scope = scope if scope in ("fulltext", "screen-audit") else "fulltext"
    with open_database() as db:
        if review_scope == "screen-audit":
            paper = db.get_relevance_audit_detail(cohort, doi)
        else:
            paper = db.get_relevance_review_detail(doi)
    if paper is None:
        return HTMLResponse("Paper not found", status_code=404)

    fallback_url = _review_queue_url(scope=review_scope, cohort=cohort)
    queue_url = _safe_review_return_url(return_to, fallback_url)
    random_url = "/relevance-review/random?" + urlencode({
        "scope": review_scope,
        "cohort": cohort,
        "return_to": queue_url,
    })

    paper = dict(paper)
    for field in ("page_url", "pdf_url"):
        paper[field] = _external_paper_url(paper.get(field))

    fulltext = ""
    fulltext_path = None
    if review_scope == "fulltext":
        fulltext_path = _resolve_mineru_fulltext(paper["mineru_output_dir"])
    if fulltext_path:
        try:
            # Keep the detail page responsive while retaining enough context
            # for manual adjudication. The complete file remains on disk.
            with fulltext_path.open(encoding="utf-8") as stream:
                fulltext = stream.read(200_000)
        except (OSError, UnicodeError) as error:
            logging.getLogger("web.app").warning("Cannot read review full text %s: %s", doi, error)

    return templates.TemplateResponse(request, "relevance_review_detail.html", {
        "paper": paper,
        "fulltext": fulltext,
        "fulltext_available": bool(fulltext),
        "review_scope": review_scope,
        "audit_cohort": cohort,
        "queue_url": queue_url,
        "random_url": random_url,
    })


def _check_review_version(db, payload):
    """Serialize version checks with the append on this request's connection."""
    db.conn.execute("BEGIN IMMEDIATE")
    if payload.scope == "screen-audit":
        current = db.get_relevance_audit_detail(payload.cohort, payload.doi)
    else:
        current = db.get_relevance_review_detail(payload.doi)
    if current is None:
        return JSONResponse({"error": "该论文已不在审核范围，请刷新列表。"}, status_code=404)
    latest_id = current["review_id"] or 0
    if (
        latest_id
        and payload.decision.strip().casefold() == current["review_decision"].casefold()
        and payload.notes.strip() == (current["review_notes"] or "")
        and payload.reviewer.strip() == (current["review_reviewer"] or "")
    ):
        return JSONResponse({"ok": True, "review_id": latest_id, "unchanged": True})
    if latest_id != payload.expected_review_id:
        return JSONResponse(
            {"error": "审核已更新，请先复制备注，刷新页面后核对最新判定。"},
            status_code=409,
        )
    return None


@router.post("/api/relevance-reviews")
def save_relevance_review(payload: RelevanceReviewPayload):
    """Append a manual relevance review without changing LLM columns."""
    if not payload.doi.strip():
        return JSONResponse({"error": "DOI is required"}, status_code=422)
    if len(payload.notes) > 20000:
        return JSONResponse({"error": "Notes are too long"}, status_code=422)
    if len(payload.reviewer) > 200:
        return JSONResponse({"error": "Reviewer name is too long"}, status_code=422)
    if payload.scope not in {"fulltext", "screen-audit"}:
        return JSONResponse({"error": "Invalid review scope"}, status_code=422)
    if payload.scope == "screen-audit" and not payload.cohort.strip():
        return JSONResponse({"error": "Audit cohort is required"}, status_code=422)
    try:
        with open_database() as db:
            if payload.expected_review_id is not None:
                response = _check_review_version(db, payload)
                if response is not None:
                    db.conn.rollback()
                    return response
            if payload.scope == "screen-audit":
                review_id = db.save_relevance_audit_review(
                    payload.cohort, payload.doi, payload.decision,
                    payload.notes, payload.reviewer,
                )
            else:
                review_id = db.save_relevance_review(
                    payload.doi, payload.decision, payload.notes,
                    payload.reviewer,
                )
    except DataBaseDOINotExists:
        return JSONResponse({"error": "Paper not found"}, status_code=404)
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=422)
    return JSONResponse({"ok": True, "review_id": review_id})
