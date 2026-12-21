"""Publisher page recovery and manual article review."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from config import load_publishers

from .. import phase_c as phase_c_center
from .. import shared
from ..shared import _external_paper_url, open_database, templates

router = APIRouter()


@router.get("/phase-c", response_class=HTMLResponse)
def phase_c_page(request: Request, search: str = "", publisher: str = "",
                 state: str = "", page: int = 1):
    """Render unresolved publisher page failures.

    Parameters
    ----------
    request : Request
        Browser request.
    search, publisher, state : str
        Title or DOI, publisher key and cooldown filter.
    page : int
        One-based page number.
    """
    enabled = {item["publisher"] for item in load_publishers() if item.get("enabled", True)}
    with open_database() as db:
        context = phase_c_center._queue_context(
            db, search.strip()[:300], publisher, state, page, enabled, _external_paper_url,
        )
    return templates.TemplateResponse(request, "phase_c.html", context)


@router.get("/phase-c/reviews", response_class=HTMLResponse)
def article_reviews(request: Request, search: str = "", action: str = "", page: int = 1):
    """List publication decisions without serving archived HTML.

    Parameters
    ----------
    request : Request
        Browser request.
    search, action : str
        Search phrase and action filter.
    page : int
        One-based page number.
    """
    with open_database() as db:
        context = phase_c_center._history(db, search.strip()[:300], action, page)
    return templates.TemplateResponse(request, "article_reviews.html", context)


@router.post("/api/phase-c/{paper_id}/{action}")
async def phase_c_action(request: Request, paper_id: int, action: str):
    """Preview local HTML, save reviewed fields or retry one article.

    Parameters
    ----------
    request : Request
        Versioned recovery request.
    paper_id : int
        Local paper identifier.
    action : str
        Preview, save, retry or record a publication decision.
    """
    limits = {"replay": 0, "preview": 10 * 1024 * 1024, "save": 16 * 1024 * 1024,
              "retry": 0, **dict.fromkeys(phase_c_center._REASONS_BY_ACTION, 16 * 1024 * 1024)}
    if action not in limits:
        raise HTTPException(404, "未知操作")
    version = request.headers.get("x-paper-version")
    if not version or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "请从处理中心执行操作。")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limits[action]:
            raise HTTPException(413, "内容过大，HTML 上限 10 MiB。")
        body.extend(chunk)
    return await run_in_threadpool(
        phase_c_center._process, shared.DB_PATH, paper_id, action, version, bytes(body),
    )
