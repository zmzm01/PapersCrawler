"""Allowlisted response metadata for source access diagnostics."""

import re
from collections.abc import Mapping
from urllib.parse import urljoin, urlsplit

_RAY_ID = re.compile(r"[0-9a-fA-F]{8,32}(?:-[A-Z0-9]{2,8})?")
_HOST = re.compile(r"[a-zA-Z0-9.:%-]{1,253}")


def is_login_url(url: str) -> bool:
    """Check whether a response URL ends at a known sign-in endpoint."""
    try:
        path = urlsplit(url).path.rstrip("/").lower()
    except (TypeError, ValueError, AttributeError):
        return False
    return path.endswith(("/login", "/signin", "/sign-in", "/sign_in"))


def response_evidence(response) -> dict:
    """Extract status, final host, login indication and safe Cloudflare headers."""
    if response is None:
        return {}
    evidence = {}
    status = getattr(response, "status", getattr(response, "status_code", None))
    if isinstance(status, int) and 100 <= status <= 599:
        evidence["http_status"] = status
    url = getattr(response, "url", "")
    if isinstance(url, str):
        try:
            host = urlsplit(url).hostname
        except ValueError:
            host = None
        if host and _HOST.fullmatch(host):
            evidence["final_host"] = host
    history = getattr(response, "history", ())
    if is_login_url(url) or (isinstance(history, (list, tuple)) and any(
        is_login_url(getattr(hop, "url", "")) for hop in history
    )):
        evidence["login_redirect"] = True
    headers = getattr(response, "headers", {})
    if isinstance(headers, Mapping):
        headers = {name.lower(): value for name, value in headers.items()}
        location = headers.get("location")
        if (
            isinstance(status, int) and 300 <= status < 400
            and isinstance(url, str) and isinstance(location, str)
        ):
            try:
                if is_login_url(urljoin(url, location)):
                    evidence["login_redirect"] = True
            except ValueError:
                pass
        ray = headers.get("cf-ray")
        if isinstance(ray, str) and _RAY_ID.fullmatch(ray):
            evidence["cf_ray"] = ray
        mitigation = headers.get("cf-mitigated")
        if isinstance(mitigation, str) and mitigation.strip().lower() == "challenge":
            evidence["cf_mitigated"] = "challenge"
    return evidence
