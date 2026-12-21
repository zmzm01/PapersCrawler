"""PDF recovery, upload and reuse."""

from tempfile import SpooledTemporaryFile
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from config import MINERU_OUTPUT_DIR
from local_pdf import is_valid_pdf_file, is_valid_pdf_stream, local_pdf_path, store_pdf_if_missing

from ..pdf_identity import _pdf_identity
from ..shared import _external_paper_url, open_database, templates

router = APIRouter()

PDF_UPLOAD_LIMIT = 100 * 1024 * 1024
E2_PAGE_SIZE = 25


@router.get("/e2-failures", response_class=HTMLResponse)
def e2_failures_page(request: Request, search: str = "", page: int = 1):
    """Render the Phase E2 failures and their manual recovery actions.

    Parameters
    ----------
    request : Request
        Browser request for the failure queue.
    search : str, optional
        Search text for title or DOI.
    page : int, optional
        One-based page number.
    """
    search = search.strip()[:300]
    with open_database() as db:
        rows, total, page = db.get_e2_failures(search, page, E2_PAGE_SIZE)
        locations = db.get_openalex_locations_for_page(row["doi"] for row in rows)
    papers = []
    for row in rows:
        paper = dict(row)
        paper["page_url"] = _external_paper_url(row["page_url"])
        paper["pdf_url"] = _external_paper_url(row["pdf_url"])
        paper["doi_url"] = "https://doi.org/" + quote(row["doi"], safe="/")
        paper["open_locations"] = [
            {"url": url, "host": urlsplit(url).hostname, "version": item["version"]}
            for item in locations[row["doi"]]
            if (url := _external_paper_url(item["url"]))
        ]
        paper["local_pdf"] = False
        paper["path_unavailable"] = False
        paper["invalid_local_pdf"] = False
        if paper["eligible"]:
            try:
                path = local_pdf_path(MINERU_OUTPUT_DIR, row["doi"])
                paper["local_pdf"] = is_valid_pdf_file(path)
                paper["invalid_local_pdf"] = not paper["local_pdf"] and path.is_file()
            except ValueError:
                paper["path_unavailable"] = True
        papers.append(paper)
    return templates.TemplateResponse(request, "e2_failures.html", {
        "papers": papers,
        "search": search,
        "page": page,
        "total": total,
        "pages": max(1, (total + E2_PAGE_SIZE - 1) // E2_PAGE_SIZE),
        "upload_limit_mib": PDF_UPLOAD_LIMIT // (1024 * 1024),
    })


def _queue_e2_pdf(paper_id, upload, confirmed=False):
    """Install a complete PDF and commit the guarded E2 state transition."""
    with open_database() as db:
        row = db.conn.execute(
            "SELECT doi FROM papers WHERE id = ?", (paper_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "missing")
        try:
            path = local_pdf_path(MINERU_OUTPUT_DIR, row["doi"])
        except ValueError as error:
            raise HTTPException(409, "unavailable") from error
        identity = _pdf_identity(upload, row["doi"]) if upload else None
        with db.conn:
            if not db.reset_mineru_parse(
                row["doi"], recovery_only=True, imported_pdf=upload is not None,
            ):
                raise HTTPException(409, "unavailable")
            if upload is None:
                if not is_valid_pdf_file(path):
                    raise HTTPException(409, "no_local_pdf")
                return
            if is_valid_pdf_file(path):
                raise HTTPException(409, "local_pdf_exists")
            if identity == "mismatch":
                raise HTTPException(422, "doi_mismatch")
            if identity == "unknown" and not confirmed:
                raise HTTPException(428, "confirm_doi")
            db._e2_event(row["doi"], "identity", identity)
            if not store_pdf_if_missing(path, upload):
                raise HTTPException(409, "local_pdf_exists")


@router.post("/api/e2-failures/{paper_id}/pdf")
async def upload_e2_pdf(request: Request, paper_id: int, reuse: bool = False):
    """Queue a browser-uploaded or previously downloaded PDF for Phase E2.

    Parameters
    ----------
    request : Request
        The raw PDF upload request, with media type application/pdf.
    paper_id : int
        Database identifier of the failed paper.
    reuse : bool, optional
        Submit the existing local PDF for parsing again.
    """
    # application/pdf is not a CORS-safelisted request content type.
    if request.headers.get("content-type") != "application/pdf":
        raise HTTPException(415, "invalid_pdf")
    if reuse:
        await run_in_threadpool(_queue_e2_pdf, paper_id, None)
    else:
        with SpooledTemporaryFile(max_size=1024 * 1024) as upload:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > PDF_UPLOAD_LIMIT:
                    raise HTTPException(413, "too_large")
                await run_in_threadpool(upload.write, chunk)
            if not await run_in_threadpool(is_valid_pdf_stream, upload):
                raise HTTPException(422, "invalid_pdf")
            await run_in_threadpool(
                _queue_e2_pdf, paper_id, upload,
                request.headers.get("x-confirm-doi") == "yes",
            )
    return {"ok": True}
