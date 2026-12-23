"""Dashboard, pipeline history and source diagnostics."""

import json
from datetime import datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from config import load_publishers
from db.database import EFFECTIVE_RELEVANCE_CATEGORY_SQL, LATEST_RELEVANCE_REVIEW_CTE
from pipeline.run_history import list_runs

from .. import runtime, shared
from ..shared import open_database, templates
from ..source_quality import _report as _quality_report

router = APIRouter()


def _classify_error(error_text: str) -> str:
    """Classify an error message into a user-friendly category."""
    e = (error_text or "").lower()
    if not e:
        return "Unknown"
    patterns = [
        (["cloudflare", "bot block", "challenge-platform",
          "cf-ray", "turnstile", "radware", "bot manager"], "Bot / Cloudflare"),
        (["nonresearchpageerror", "non-research",
          "not a research article", "nonresearchprefetch"], "Non-research article"),
        (["timeout", "connection refused", "connection error",
          "connection unexpectedly closed"], "Network / Timeout"),
        (["llmapicallerror", "llmresponseparseerror",
          "llmconfigurationerror", "llmcontextlengthexceed",
          "api key", "apikey", "401", "402", "429", "500", "502", "503"], "LLM API Error"),
        (["mineru", "parse_pdf", "pdf parse"], "MinerU Error"),
        (["pageparseerror", "page structure",
          "citation_", "no dc.type", "metadata"], "Page Parse Error"),
        (["empty", "not found", "404", "no mineru"], "Data Missing"),
        (["publisher disabled"], "Publisher Disabled"),
    ]
    for keywords, category in patterns:
        for kw in keywords:
            if kw in e:
                return category
    return "Other"


def _pipeline_status():
    """Build pipeline status dict for Dashboard API."""
    version = runtime.runtime_status()
    with open_database() as db:
        total = db.conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        stats = db.get_phase_stats()
        phases = {}
        for ps in stats:
            counts = ps["status_counts"]
            out = dict(counts)
            # Classify error texts into user-friendly categories
            breakdown: dict[str, int] = {}
            for err_text in ps["error_texts"]:
                cat = _classify_error(err_text)
                breakdown[cat] = breakdown.get(cat, 0) + 1
            if breakdown:
                out["failed_breakdown"] = breakdown
            phases[ps["label"]] = out
        # Only full-text-adjudicated papers with complete summaries are reportable.
        pending_report = db.conn.execute(
            f"""
            {LATEST_RELEVANCE_REVIEW_CTE}
            SELECT COUNT(*)
            FROM papers AS p
            LEFT JOIN latest_relevance_review
              ON latest_relevance_review.doi = p.doi
            WHERE p.llm_summary_status = 'success'
              AND p.report_date IS NULL
              AND p.llm_relevance_status = 'success'
              AND {EFFECTIVE_RELEVANCE_CATEGORY_SQL} IN ('A', 'B')
              AND p.llm_relevance_basis = 'fulltext'
            """
        ).fetchone()[0]
        return {
            "runtime": version,
            "total": total,
            "phases": phases,
            "pending_report": pending_report,
        }


# ── Routes ─────────────────────────────────────────────────────────────────────

@router.get("/")
async def root_redirect():
    """重定向到 Dashboard（Home 页面已删除）。"""
    return RedirectResponse("/dashboard", status_code=302)


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(request: Request):
    """Render the pipeline dashboard page."""
    status_data = _pipeline_status()
    publishers = load_publishers()
    return templates.TemplateResponse(
        request, "dashboard.html", {
            "publisher_count": len(publishers),
            "initial_status": status_data,
            "history_start": (datetime.now().date() - timedelta(days=29)).isoformat(),
        }
    )


@router.get("/pipeline/status")
def pipeline_status_api():
    """Return the current pipeline status as JSON."""
    return JSONResponse(_pipeline_status())


@router.get("/pipeline/run-history")
def pipeline_run_history(
    mode: str | None = None, start: str | None = None, end: str | None = None,
    limit: int = 20, offset: int = 0,
):
    """Return a read-only page of durable pipeline history."""
    try:
        return list_runs(shared.DB_PATH, mode=mode, start=start, end=end, limit=limit, offset=offset)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/source-errors", response_class=HTMLResponse)
def source_errors_page(request: Request, phase: str = "", doi: str = "", page: int = 1):
    """Render failed C/E2 attempts and their response evidence.

    Parameters
    ----------
    request : Request
        The browser request used by the page template.
    phase : str, optional
        Either C or E2, or empty for both.
    doi : str, optional
        Exact DOI to inspect.
    page : int, optional
        One-based page number.
    """
    phase = phase if phase in ("C", "E2") else ""
    doi = doi.strip()[:300]
    page = min(max(1, page), 100_000)
    page_size = 25
    with open_database() as db:
        rows = db.get_source_errors(
            phase=phase, doi=doi, limit=page_size + 1, offset=(page - 1) * page_size,
        )
    events = []
    for row in rows[:page_size]:
        event = dict(row)
        try:
            evidence = json.loads(row["response_json"] or "{}")
        except ValueError:
            evidence = {}
        event["response"] = evidence if isinstance(evidence, dict) else {}
        events.append(event)

    def page_url(number):
        return "/source-errors?" + urlencode({"phase": phase, "doi": doi, "page": number})

    return templates.TemplateResponse(request, "source_errors.html", {
        "events": events, "phase": phase, "doi": doi, "page": page,
        "previous_url": page_url(page - 1) if page > 1 else None,
        "next_url": page_url(page + 1) if len(rows) > page_size else None,
    })


@router.get("/pipeline/weekly-stats")
def pipeline_weekly_stats():
    """Return daily intake with disjoint chart groups and raw failure totals."""
    with open_database() as db:
        today = datetime.now()
        days = []
        for i in range(6, -1, -1):
            d = today - timedelta(days=i)
            days.append({
                "date": d.strftime("%Y%m%d"),
                "weekday": d.strftime("%a"),
                "total": 0,
                "reportable": 0,
                "publisher_failed": 0,
                "mineru_failed": 0,
                "summary_failed": 0,
                "total_failed": 0,
                "failed_not_reportable": 0,
            })

        day_start = days[0]["date"]
        day_end = days[-1]["date"]
        rows = db.conn.execute(f"""
            {LATEST_RELEVANCE_REVIEW_CTE}
            , intake AS (
                SELECT p.created_date AS day,
                       CASE WHEN p.llm_summary_status = 'success'
                             AND p.report_date IS NULL
                             AND p.llm_relevance_status = 'success'
                             AND {EFFECTIVE_RELEVANCE_CATEGORY_SQL} IN ('A', 'B')
                             AND p.llm_relevance_basis = 'fulltext'
                            THEN 1 ELSE 0 END AS reportable,
                       p.publisher_page_fetched_status = 'failed' AS publisher_failed,
                       p.mineru_parse_status = 'failed' AS mineru_failed,
                       p.llm_summary_status = 'failed' AS summary_failed
                FROM papers AS p
                LEFT JOIN latest_relevance_review ON latest_relevance_review.doi = p.doi
                WHERE p.created_date BETWEEN ? AND ?
            )
            SELECT day, COUNT(*) AS total, SUM(reportable) AS reportable,
                   COUNT(*) FILTER (WHERE publisher_failed) AS publisher_failed,
                   COUNT(*) FILTER (WHERE mineru_failed) AS mineru_failed,
                   COUNT(*) FILTER (WHERE summary_failed) AS summary_failed,
                   COUNT(*) FILTER (WHERE publisher_failed OR mineru_failed OR summary_failed)
                       AS total_failed,
                   COUNT(*) FILTER (WHERE NOT reportable AND
                       (publisher_failed OR mineru_failed OR summary_failed)) AS failed_not_reportable
            FROM intake
            GROUP BY day
            ORDER BY day
        """, (day_start, day_end)).fetchall()

        day_map = {row["day"]: row for row in rows}
        for day in days:
            row = day_map.get(day["date"])
            if row:
                for field in day.keys() - {"date", "weekday"}:
                    day[field] = row[field]

        return {"ok": True, "days": days}


@router.get("/source-quality", response_class=HTMLResponse)
def source_quality(request: Request, days: int = 7, doi: str = ""):
    """Show source attempts and recovery events.

    Parameters
    ----------
    request : Request
        Current WebUI request.
    days : int
        Selected calendar window.
    doi : str
        Optional exact paper identifier.
    """
    if days not in (7, 30, 90):
        raise HTTPException(422, "请选择 7、30 或 90 天。")
    with open_database() as database:
        report = _quality_report(database.conn, days, doi.strip()[:300])
    return templates.TemplateResponse(request, "source_quality.html", report)
