"""
PapersCrawler Web UI — FastAPI application.

Provides a web interface for dashboard monitoring and report viewing.

Usage:
    PYTHONPATH=src .venv/bin/python -m uvicorn src.web.app:app \
        --host 127.0.0.1 --port 8080

    # On headless server (Phase C needs display):
    xvfb-run -a bash -c 'PYTHONPATH=src .venv/bin/python -m uvicorn \
        src.web.app:app --host 127.0.0.1 --port 8080'
"""

import logging
import os
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# Ensure src/ is importable
_src_path = Path(__file__).resolve().parent.parent
if str(_src_path) not in sys.path:
    sys.path.insert(0, str(_src_path))

from . import runtime  # Capture the source snapshot before loading application modules.
from config import DATA_DIR, _check_mineru_token
from logging_config import configure_logging, resolve_log_dir

configure_logging(
    os.getenv("LOG_LEVEL", "DEBUG"),
    resolve_log_dir(DATA_DIR / "logs"),
)
logger = logging.getLogger(__name__)
_check_mineru_token()

from .routes import dashboard, e2, papers, phase_c, reports, reviews
from .shared import HERE

app = FastAPI(title="PapersCrawler")


@app.get("/healthz")
def health_check():
    """Check whether the service is running the current Python sources."""
    status = runtime.runtime_status()
    return JSONResponse(
        status, status_code=200 if status["state"] == "current" else 503,
        headers={"Cache-Control": "no-store"},
    )


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """注入安全响应头防止 clickjacking / MIME sniffing / 信息泄露。"""
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "Unhandled WebUI request: method=%s path=%s",
            request.method,
            request.url.path,
        )
        if request.url.path.startswith("/pipeline/"):
            response = JSONResponse(
                {"ok": False, "detail": "Internal server error"},
                status_code=500,
            )
        else:
            response = HTMLResponse("Internal server error", status_code=500)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    return response


app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

for route_group in (dashboard, papers, phase_c, e2, reviews, reports):
    app.include_router(route_group.router)


# Preserve direct Python calls to the original WebUI handlers.
root_redirect = dashboard.root_redirect
dashboard_page = dashboard.dashboard_page
pipeline_status_api = dashboard.pipeline_status_api
pipeline_run_history = dashboard.pipeline_run_history
source_errors_page = dashboard.source_errors_page
pipeline_weekly_stats = dashboard.pipeline_weekly_stats
source_quality = dashboard.source_quality
papers_page = papers.papers_page
phase_c_page = phase_c.phase_c_page
article_reviews = phase_c.article_reviews
phase_c_action = phase_c.phase_c_action
e2_failures_page = e2.e2_failures_page
upload_e2_pdf = e2.upload_e2_pdf
RelevanceReviewPayload = reviews.RelevanceReviewPayload
relevance_review_page = reviews.relevance_review_page
random_relevance_review = reviews.random_relevance_review
relevance_review_detail = reviews.relevance_review_detail
save_relevance_review = reviews.save_relevance_review
report_page = reports.report_page
report_list = reports.report_list
report_data = reports.report_data
download_report = reports.download_report
