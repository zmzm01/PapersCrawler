"""Report listing, preview and download."""

from datetime import datetime
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from config import AUTO_REPORT_DIR, DATA_DIR, USER_REPORT_DIR

from ..shared import _is_report_path_in_directory, templates

router = APIRouter()


def _timeago(timestamp: float) -> str:
    """Return a human-readable relative time string for a Unix timestamp."""
    if not timestamp:
        return ""
    delta = datetime.now() - datetime.fromtimestamp(timestamp)
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    if seconds < 604800:
        return f"{seconds // 86400}d ago"
    return f"{seconds // 604800}w ago"


@lru_cache(maxsize=512)
def _report_paper_count(path: Path, mtime_ns: int, size: int, ctime_ns: int) -> int:
    """Cache only the count, keyed by file path and revision metadata."""
    return path.read_text(encoding="utf-8").count("**DOI**")


def _directories():
    return {"auto": AUTO_REPORT_DIR, "user": USER_REPORT_DIR}


def _list_reports():
    """Skip unreadable or incomplete entries without losing other reports."""
    reports = []
    for source, directory in _directories().items():
        for path in directory.glob("report_*.md"):
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                stat = path.stat()
                count = _report_paper_count(
                    path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns,
                )
            except (OSError, UnicodeError):
                continue
            reports.append({
                "filename": path.name,
                "source": source,
                "path": str(path.relative_to(DATA_DIR.parent)),
                "mtime": stat.st_mtime,
                "timeago": _timeago(stat.st_mtime),
                "paper_count": count,
            })
    reports.sort(key=lambda report: report["mtime"], reverse=True)
    return reports


@router.get("/report", response_class=HTMLResponse)
def report_page(request: Request, show: str = "", source: str = ""):
    """Select by source and filename, preserving auto priority for old links."""
    reports = _list_reports()
    candidates = [
        report for report in reports
        if (not show or report["filename"] == show)
        and (not source or report["source"] == source)
    ]
    if show and not source:
        candidates.sort(key=lambda report: report["source"] != "auto")
    selected = candidates[0] if candidates else {}
    return templates.TemplateResponse(
        request, "report.html", {
            "reports": reports, "selected_filename": selected.get("filename", ""),
            "selected_source": selected.get("source", ""),
        }
    )


@router.get("/report/list")
def report_list():
    """Return the available report metadata as JSON."""
    return JSONResponse({"ok": True, "reports": _list_reports()})


def _serve_report(filename: str, source: str, download: bool):
    """Resolve both actions against the same set of report directories."""
    directories = _directories()
    if source and source not in directories:
        return JSONResponse({"error": "Invalid source"}, status_code=400)
    if not filename or Path(filename).name != filename or "\x00" in filename:
        return JSONResponse({"error": "Invalid path"}, status_code=400)
    if filename.endswith(".md"):
        for origin, directory in directories.items():
            if source and origin != source:
                continue
            path = directory / filename
            try:
                if path.is_symlink() or not _is_report_path_in_directory(path, directory):
                    return JSONResponse({"error": "Invalid path"}, status_code=400)
                if not path.is_file():
                    continue
                if download:
                    return FileResponse(str(path), filename=filename, media_type="text/markdown")
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                return JSONResponse({"error": "Cannot read report"}, status_code=422)
            return JSONResponse({"ok": True, "content": content, "filename": filename})
    return JSONResponse({"error": "Report not found"}, status_code=404)


@router.get("/report/data/{filename:path}")
def report_data(filename: str, source: str = ""):
    """Return the contents of one Markdown report."""
    return _serve_report(filename, source, False)


@router.get("/report/download/{filename:path}")
def download_report(filename: str, source: str = ""):
    """Download one Markdown report."""
    return _serve_report(filename, source, True)
