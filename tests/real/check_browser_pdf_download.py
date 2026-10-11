"""Verify browser PDF delivery locally, without external APIs."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from sources.publisher import IOPScraper  # noqa: E402


def _sample_pdf():
    """Build a valid one-page PDF for the real browser's inline viewer."""
    stream = b"BT /F1 12 Tf 30 100 Td (Browser PDF diagnostic) Tj ET\n"
    # Exercise multiple base64 conversion chunks in the Firefox viewer.
    stream += b"%" + b"diagnostic padding " * 5000 + b"\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
        + stream + b"endstream",
    ]
    body = b"%PDF-1.4\n"
    offsets = [0]
    for index, content in enumerate(objects, 1):
        offsets.append(len(body))
        body += str(index).encode() + b" 0 obj\n" + content + b"\nendobj\n"
    xref_offset = len(body)
    body += b"xref\n0 6\n0000000000 65535 f \n"
    body += b"".join(
        f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:]
    )
    body += (
        b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n"
        + str(xref_offset).encode() + b"\n%%EOF\n"
    )
    return body


def main(argv=None):
    """Check inline, viewer data, attachment and CAPTCHA behavior locally.

    Parameters
    ----------
    argv : list of str, optional
        CLI arguments; defaults to the process arguments.

    Returns
    -------
    int
        Zero if all real browser checks pass, otherwise one.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--backend", choices=("camoufox", "cloakbrowser"), default="camoufox",
    )
    parser.add_argument(
        "--output", type=Path,
        default=PROJECT_ROOT / "data/diagnostics/browser-pdf.json",
    )
    args = parser.parse_args(argv)
    pdf_bytes = _sample_pdf()

    class LocalPDFHandler(BaseHTTPRequestHandler):
        """Serve fixed local responses for PDF delivery checks."""

        def do_GET(self):
            """Return a PDF, an attachment, or an HTTP 200 CAPTCHA page."""
            captcha = self.path == "/captcha"
            body = (
                b"<html><title>Radware Bot Manager Captcha</title></html>"
                if captcha else pdf_bytes
            )
            self.send_response(200)
            self.send_header(
                "Content-Type", "text/html" if captcha else "application/pdf",
            )
            self.send_header("Content-Length", str(len(body)))
            if self.path == "/attachment":
                self.send_header(
                    "Content-Disposition", 'attachment; filename="sample.pdf"',
                )
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format_string, *arguments):
            """Suppress routine local HTTP server logging.

            Parameters
            ----------
            format_string : str
                Server log format.
            *arguments : object
                Format arguments.
            """

    server = ThreadingHTTPServer(("127.0.0.1", 0), LocalPDFHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    results = []
    try:
        with tempfile.TemporaryDirectory(
            prefix="browser-pdf-", dir="/tmp",
        ) as profile:
            scraper = IOPScraper(Path(profile))
            try:
                scraper.start_browser(None, backend=args.backend)
                navigate = scraper.page.goto

                def navigate_without_body(*arguments, **options):
                    response = navigate(*arguments, **options)
                    if response is not None:
                        def unavailable_body():
                            raise RuntimeError(
                                "PDF viewer navigation body unavailable",
                            )
                        response.body = unavailable_body
                    return response

                for case, endpoint, expected in (
                    ("inline", "/inline", (
                        "inline_response" if args.backend == "camoufox"
                        else "chromium_pdf_fetch"
                    )),
                    ("viewer", "/viewer", "firefox_pdf_viewer"),
                    ("attachment", "/attachment", "attachment"),
                    ("captcha", "/captcha", None),
                ):
                    if case == "viewer" and args.backend != "camoufox":
                        continue
                    scraper.html = ""
                    scraper.page.goto = (
                        navigate_without_body if case == "viewer" else navigate
                    )
                    body = scraper._browser_nav_download(
                        f"http://127.0.0.1:{server.server_port}{endpoint}",
                        timeout=30000,
                    )
                    if case == "captcha":
                        passed = (
                            body is None and scraper._is_bot_page(scraper.html)
                        )
                    else:
                        passed = body == pdf_bytes and (
                            scraper.last_download_diagnostics.get("delivery")
                            == expected
                        )
                    results.append({
                        "case": case, "passed": passed,
                        "bytes": len(body) if body else 0,
                        "diagnostics": scraper.last_download_diagnostics,
                    })
                    if case == "viewer" and not passed:
                        context_script = """
                            () => ({
                                uri: document.documentURI,
                                app: typeof window.PDFViewerApplication,
                                wrapped: typeof window.wrappedJSObject,
                                wrappedApp: typeof window.wrappedJSObject
                                    ?.PDFViewerApplication,
                                frames: window.frames.length,
                            })
                        """
                        results[-1]["viewer_context"] = scraper.page.evaluate(
                            context_script,
                        )
                    print(json.dumps(results[-1]), flush=True)
            finally:
                scraper.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        "backend": args.backend, "external_requests": False, "cases": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if results and all(case["passed"] for case in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
