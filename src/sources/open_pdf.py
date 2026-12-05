"""Bounded HTTP transport for explicitly identified open-access PDFs."""

import ipaddress
import socket
import time
from urllib.parse import urljoin, urlsplit

import requests

from sources.publisher import _diagnostic_url, check_source_response
from sources.response_evidence import response_evidence

MAX_PDF_BYTES = 100 * 1024 * 1024


def _public_host(url):
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username is not None or parts.password is not None):
        raise ValueError("Invalid external PDF URL")
    addresses = socket.getaddrinfo(
        parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
        type=socket.SOCK_STREAM,
    )
    if not addresses or any(
        not ipaddress.ip_address(address[4][0]).is_global for address in addresses
    ):
        raise ValueError("Open PDF URL does not resolve to a public host")
    return parts.hostname.lower()


def fetch_open_pdf(url, deadline, permit_host, diagnostics):
    """Fetch a public PDF without publisher cookies, validating each redirect.

    Parameters
    ----------
    url : str
        An explicitly identified open PDF URL.
    deadline : float
        Monotonic deadline for this transfer and its redirects.
    permit_host : callable
        Returns whether the public hostname can currently be requested.
    diagnostics : dict
        Audit information, updated in place without URL query strings.

    Returns
    -------
    bytes
        Validated PDF payload.
    """
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({"User-Agent": "PapersCrawler", "Accept": "application/pdf"})
        for _ in range(5):
            hostname = _public_host(url)
            deadline_remaining = deadline - time.monotonic()
            if deadline_remaining <= 0:
                raise TimeoutError("Open PDF download timed out")
            if not permit_host(hostname):
                raise PermissionError("Open PDF origin is in cooldown")
            diagnostics["origin"] = hostname
            diagnostics["final_url"] = _diagnostic_url(url)
            diagnostics["request_count"] = diagnostics.get("request_count", 0) + 1
            with session.get(
                url, stream=True, allow_redirects=False,
                timeout=min(30, deadline_remaining),
            ) as response:
                diagnostics.update(
                    http_status=response.status_code,
                    content_type=response.headers.get("Content-Type", ""),
                )
                previous = diagnostics.get("response", {})
                fields = response_evidence(response)
                if previous.get("login_redirect"):
                    fields["login_redirect"] = True
                diagnostics["response"] = fields
                check_source_response(response)
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                if response.status_code != 200:
                    raise ValueError("Open PDF returned an incomplete response")
                if "html" in diagnostics["content_type"].lower():
                    raise ValueError("Open PDF endpoint returned HTML")
                payload = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Open PDF download timed out")
                    if len(payload) + len(chunk) > MAX_PDF_BYTES:
                        raise ValueError("Open PDF exceeded the size limit")
                    payload.extend(chunk)
                    if len(payload) >= 5 and not payload.startswith(b"%PDF-"):
                        raise ValueError("Invalid PDF signature")
                if not payload.startswith(b"%PDF-"):
                    raise ValueError("Invalid PDF signature")
                return bytes(payload)
    raise ValueError("Too many redirects for the open PDF")
