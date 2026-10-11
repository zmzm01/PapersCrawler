#!/usr/bin/env python
"""Inspect IOP PDF candidates and access evidence without changing papers."""

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from urllib.parse import quote, urlsplit, urlunsplit

import requests
from parsel import Selector

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from config import CFG, DATA_DIR, DB_PATH, RAW_PAGE_DIR  # noqa: E402
from sources.fulltext import is_probable_pdf_url  # noqa: E402
from sources.publisher import IOPScraper, PageParseError  # noqa: E402


def _safe_url(url):
    """Remove credentials, query tokens and fragments from diagnostic URLs."""
    parsed = urlsplit(str(url or ""))
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    authority = f"{host}:{parsed.port}" if parsed.port else host
    return urlunsplit((parsed.scheme, authority, parsed.path, "", ""))


def _safe_error(error):
    """Keep useful exception details while removing URL and token secrets."""
    message = re.sub(
        r"https?://[^\s\"']+",
        lambda match: _safe_url(match.group()), str(error),
    )
    return re.sub(
        r"(?i)(password|token|api_key)=\S+", r"\1=[redacted]", message,
    )[:600]


def inspect_html(html, expected_doi):
    """Classify saved or fetched IOP HTML using the production parser.

    Parameters
    ----------
    html : str
        Response HTML, including possible HTTP 200 verification pages.
    expected_doi : str
        DOI requested by this diagnostic.

    Returns
    -------
    dict
        Page title, parsed DOI/PDF URL and an explicit failure classification.
    """
    scraper = IOPScraper(PROJECT_ROOT)
    scraper.html = html
    title = Selector(text=html).css("title").xpath("string()").get() or ""
    result = {"title": title, "page_doi": None, "pdf_url": None}
    if scraper._is_bot_page(html, title):
        result["classification"] = "bot_block"
        return result
    try:
        paper = scraper.parse_page()
    except PageParseError:
        result["classification"] = "parse_error"
        return result
    result.update(page_doi=paper.doi, pdf_url=_safe_url(paper.pdf_url) or None)
    if paper.doi and paper.doi.lower() != expected_doi.lower():
        result["classification"] = "doi_mismatch"
    else:
        result["classification"] = (
            "pdf_link_found" if paper.pdf_url else "missing_pdf_url"
        )
    return result


def _database_evidence(database_path, doi):
    if not database_path.is_file():
        return {"paper": None, "candidates": [], "database_missing": True}
    connection = sqlite3.connect(
        database_path.resolve().as_uri() + "?mode=ro", uri=True,
    )
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT doi, title, pdf_url, page_url, mineru_parse_status, "
            "mineru_parse_error FROM papers WHERE doi = ? COLLATE NOCASE",
            (doi,),
        ).fetchone()
        candidates = [dict(record) for record in connection.execute(
            "SELECT url, source, priority FROM paper_fulltext_locations "
            "WHERE doi = ? COLLATE NOCASE ORDER BY priority, id", (doi,),
        )]
        for candidate in candidates:
            candidate["recognized_as_pdf"] = is_probable_pdf_url(
                candidate["url"],
            )
            candidate["url"] = _safe_url(candidate["url"])
        paper = dict(row) if row else None
        if paper:
            for key in ("pdf_url", "page_url"):
                paper[key] = _safe_url(paper[key]) or None
            # Full production errors may contain credential-bearing URLs.
            paper["mineru_parse_error_present"] = bool(
                paper.pop("mineru_parse_error"),
            )
        return {"paper": paper, "candidates": candidates}
    finally:
        connection.close()


def _snapshot_evidence(snapshot_dir, doi):
    identifier = re.sub(r"[^A-Za-z0-9_-]", "_", doi)
    paths = sorted(
        snapshot_dir.glob(f"*{identifier}*.html"),
        key=lambda path: path.stat().st_mtime,
    )
    classifications = Counter()
    recent = []
    for path in paths:
        evidence = inspect_html(
            path.read_text(encoding="utf-8", errors="replace"), doi,
        )
        classifications[evidence["classification"]] += 1
        recent.append({"path": str(path), **evidence})
    return {
        "count": len(paths), "classifications": dict(classifications),
        "latest": recent[-2:],
    }


def _route_proxy(route):
    if route == "no-proxy":
        return None
    if route == "fallback-proxy":
        if not CFG.PUBLISHER_FALLBACK_PROXY_URL:
            raise ValueError("No fallback proxy is configured")
        return {"server": CFG.PUBLISHER_FALLBACK_PROXY_URL}
    return CFG.PUBLISHER_PROXY.get("iop")


def _http_probe(url, doi, proxy, timeout, output_dir):
    started = time.monotonic()
    result = {"requested_url": _safe_url(url), "transport": "requests"}
    try:
        with requests.Session() as session:
            session.trust_env = False
            if proxy:
                proxy_url = proxy["server"]
                if proxy.get("username"):
                    parsed = urlsplit(proxy_url)
                    credentials = (
                        quote(proxy["username"], safe="") + ":"
                        + quote(proxy.get("password", ""), safe="")
                    )
                    proxy_url = urlunsplit(parsed._replace(
                        netloc=credentials + "@" + parsed.netloc,
                    ))
                session.proxies.update(http=proxy_url, https=proxy_url)
            with session.get(url, timeout=timeout, stream=True) as response:
                chunks = []
                sampled_bytes = 0
                is_pdf = False
                for chunk in response.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    if not chunks:
                        is_pdf = chunk.startswith(b"%PDF-")
                    chunks.append(chunk)
                    sampled_bytes += len(chunk)
                    if is_pdf or sampled_bytes >= 1024 * 1024:
                        break
                body = b"".join(chunks)
                result.update(
                    http_status=response.status_code,
                    final_url=_safe_url(response.url),
                    content_type=response.headers.get("Content-Type", ""),
                    redirects=[
                        {"url": _safe_url(hop.url), "status": hop.status_code}
                        for hop in response.history
                    ],
                    sampled_bytes=len(body), is_pdf=is_pdf,
                )
                if is_pdf:
                    result["classification"] = (
                        "pdf_ok" if response.ok else "http_error"
                    )
                else:
                    html = body.decode(
                        response.encoding or "utf-8", errors="replace",
                    )
                    result.update(inspect_html(html, doi))
                    if (
                        not response.ok
                        and result["classification"] != "bot_block"
                    ):
                        result["classification"] = "http_error"
                    snapshot = output_dir / f"http-{time.time_ns()}.html"
                    snapshot.write_text(html, encoding="utf-8")
                    result["snapshot"] = str(snapshot)
    except requests.RequestException as error:
        result.update(
            classification="request_error", error_type=type(error).__name__,
            error=_safe_error(error),
        )
    result["duration_ms"] = round((time.monotonic() - started) * 1000)
    return result


def _browser_probe(doi, backend, proxy, output_dir, wait_ms, pdf_only=False):
    started = time.monotonic()
    profile = output_dir / "profiles" / backend
    profile.mkdir(parents=True, exist_ok=True)
    scraper = IOPScraper(profile)
    article_url = "https://iopscience.iop.org/article/" + doi
    result = {
        "backend": backend,
        "requested_url": article_url + "/pdf" if pdf_only else article_url,
    }
    try:
        print(
            f"[{backend}] Launching isolated browser",
            file=sys.stderr, flush=True,
        )
        scraper.start_browser(proxy, backend=backend)
        if pdf_only:
            result["page"] = {"classification": "not_probed"}
        else:
            try:
                print(
                    f"[{backend}] Fetching article page",
                    file=sys.stderr, flush=True,
                )
                scraper.fetch_page(article_url, timeout=wait_ms)
                result["page"] = inspect_html(scraper.html, doi)
            except Exception as error:
                result["page"] = {
                    **inspect_html(scraper.html, doi),
                    "error_type": type(error).__name__,
                    "error": _safe_error(error),
                }
        result["page_final_url"] = _safe_url(scraper.page.url)
        if scraper.last_page_diagnostics:
            result["http_fallback"] = {
                key: _safe_url(value) if key.endswith("url") else value
                for key, value in scraper.last_page_diagnostics.items()
            }
        snapshot = output_dir / ("browser-" + str(time.time_ns()) + ".html")
        snapshot.write_text(scraper.html, encoding="utf-8")
        result["snapshot"] = str(snapshot)
        print(
            f"[{backend}] Article: {result['page']['classification']}; "
            "probing PDF",
            file=sys.stderr, flush=True,
        )
        # This diagnostic endpoint is not inserted into production metadata.
        pdf_url = result["page"].get("pdf_url") or article_url + "/pdf"
        try:
            if pdf_only:
                body = scraper._browser_nav_download(pdf_url, timeout=60000)
                if not scraper._is_pdf_bytes(body):
                    raise RuntimeError(
                        "Browser navigation returned no valid PDF",
                    )
            else:
                body = scraper.download_pdf(pdf_url, page_url=article_url)
            pdf_path = output_dir / ("pdf-" + doi.replace("/", "_") + ".pdf")
            pdf_path.write_bytes(body)
            result["pdf"] = {
                "url": pdf_url, "is_pdf": body.startswith(b"%PDF-"),
                "bytes": len(body), "classification": "pdf_ok",
                "path": str(pdf_path),
                "sha256": hashlib.sha256(body).hexdigest(),
            }
        except Exception as error:
            page_evidence = inspect_html(scraper.html, doi)
            pdf_snapshot = output_dir / f"pdf-error-{time.time_ns()}.html"
            pdf_snapshot.write_text(scraper.html, encoding="utf-8")
            result["pdf"] = {
                "url": pdf_url, "is_pdf": False,
                "error_type": type(error).__name__,
                "error": _safe_error(error),
                "classification": (
                    "bot_block"
                    if page_evidence["classification"] == "bot_block"
                    else "download_failed"
                ),
                "page_after_download": page_evidence,
                "snapshot": str(pdf_snapshot),
            }
        result["pdf"]["diagnostics"] = {
            key: (_safe_url(value) if key.endswith("url")
                  else _safe_error(value) if key in (
                      "error", "response_body_error_message",
                  ) else value)
            for key, value in scraper.last_download_diagnostics.items()
        }
        result["final_url"] = _safe_url(scraper.page.url)
    except Exception as error:
        result.update(
            classification="browser_error", error_type=type(error).__name__,
            error=_safe_error(error),
        )
    finally:
        scraper.close()
    result["duration_ms"] = round((time.monotonic() - started) * 1000)
    return result


def main(argv=None):
    """Collect IOP diagnostic evidence without migrating or writing the DB.

    Parameters
    ----------
    argv : list of str, optional
        CLI arguments; defaults to the process arguments.

    Returns
    -------
    int
        Zero when evidence was collected, including recorded access failures.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--doi", action="append", required=True)
    parser.add_argument(
        "--http", action="store_true", help="Probe DOI/article/PDF with HTTP",
    )
    parser.add_argument(
        "--browser", nargs="?", const="camoufox",
        choices=("camoufox", "cloakbrowser"),
        help="Probe with an isolated browser; defaults to Camoufox",
    )
    parser.add_argument(
        "--pdf-only", action="store_true",
        help="Navigate directly to PDF, without article/prewarm",
    )
    parser.add_argument(
        "--route", choices=("configured", "no-proxy", "fallback-proxy"),
        default="configured",
    )
    parser.add_argument(
        "--timeout", type=int, default=30, help="HTTP timeout in seconds",
    )
    parser.add_argument(
        "--wait-ms", type=int, default=30000,
        help="Browser page settling wait",
    )
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument(
        "--snapshot-dir", type=Path, default=RAW_PAGE_DIR / "error",
    )
    parser.add_argument(
        "--output-root", type=Path, default=DATA_DIR / "diagnostics" / "iop",
    )
    args = parser.parse_args(argv)
    if args.pdf_only and not args.browser:
        parser.error("--pdf-only requires --browser")
    if not 1 <= len(args.doi) <= 3 or any(
        not re.fullmatch(r"10\.1088/[A-Za-z0-9._/-]+", doi) for doi in args.doi
    ):
        parser.error("Supply one to three valid IOP DOI values")
    if not 1 <= args.timeout <= 120 or not 0 <= args.wait_ms <= 60000:
        parser.error("timeout must be 1–120 seconds; wait-ms must be 0–60000")
    try:
        proxy = _route_proxy(args.route)
    except ValueError as error:
        parser.error(str(error))
    args.output_root.mkdir(parents=True, exist_ok=True)
    output_dir = Path(tempfile.mkdtemp(
        prefix=datetime.now().strftime("run-%Y%m%d-%H%M%S-"),
        dir=args.output_root,
    ))
    logging.basicConfig(level=logging.ERROR)
    report = {
        "route": args.route, "explicit_proxy": bool(proxy),
        "environment_proxy_present": any(os.getenv(key) for key in (
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
            "http_proxy", "https_proxy", "all_proxy",
        )),
        "http_probe_trust_env": False,
        "browser_curl_fallback_inherits_environment": True,
        "curl_cffi_available": (
            importlib.util.find_spec("curl_cffi") is not None
        ),
        "browser_wait_ms": args.wait_ms, "browser_pdf_only": args.pdf_only,
        "papers": [],
    }
    for doi in args.doi:
        evidence = {
            "doi": doi, "database": _database_evidence(args.db, doi),
            "snapshots": _snapshot_evidence(args.snapshot_dir, doi),
        }
        if args.http:
            article_url = "https://iopscience.iop.org/article/" + doi
            evidence["http"] = [
                _http_probe(url, doi, proxy, args.timeout, output_dir)
                for url in (
                    "https://doi.org/" + doi, article_url, article_url + "/pdf",
                )
            ]
        if args.browser:
            evidence["browser"] = _browser_probe(
                doi, args.browser, proxy, output_dir, args.wait_ms,
                pdf_only=args.pdf_only,
            )
        report["papers"].append(evidence)
        print(json.dumps(evidence, ensure_ascii=False), flush=True)
    result_path = output_dir / "results.json"
    result_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print(f"Diagnostic report: {result_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
