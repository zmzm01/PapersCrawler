"""Paper list and filters."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ..shared import open_database, templates

router = APIRouter()


@router.get("/papers", response_class=HTMLResponse)
def papers_page(
    request: Request,
    sort: str = "created",
    category: str = "ab",
    has_summary: bool = False,
    page: int = 1,
    per_page: int = 100,
    search: str = "",
):
    """Render a filtered and paginated paper list."""
    with open_database() as db:
        sort_by = sort if sort in ("created", "published", "summary") else "created"
        category_filter = category if category in ("a", "b", "ab", "all") else "ab"
        per_page = per_page if per_page in (50, 100, 200) else 100
        search = search.strip()[:300]
        filters = {
            "category_filter": category_filter, "has_summary": has_summary, "search": search,
        }
        db.conn.execute("BEGIN")
        total_count = db.get_papers_count(**filters)
        total_pages = max(1, (total_count + per_page - 1) // per_page)
        page = min(max(1, page), total_pages)
        papers = db.get_papers(
            limit=per_page, offset=(page - 1) * per_page, sort_by=sort_by, **filters,
        )
    return templates.TemplateResponse(request, "papers.html", {
        "papers": papers, "sort_by": sort_by, "category_filter": category_filter,
        "has_summary_filter": has_summary, "search": search, "total_pages": total_pages,
        "page": page, "per_page": per_page, "total_count": total_count,
    })
