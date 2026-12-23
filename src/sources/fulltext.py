"""Full-text URL candidate resolution.

This module deliberately resolves URLs only.  It never downloads OpenAlex's
hosted content, and leaves transport/authentication to the publisher layer.
"""

from urllib.parse import parse_qs, unquote, urlsplit

PUBLISHER_DOMAINS = {
    "aip": ("aip.org", "scitation.org"),
    "aps": ("aps.org",),
    "cambridge": ("cambridge.org",),
    "iop": ("iop.org",),
    "nature": ("nature.com",),
    "optica": ("optica.org", "osa.org"),
    "science": ("science.org", "sciencemag.org"),
}


def is_probable_pdf_url(url):
    """Return whether a URL has the shape of a direct PDF endpoint.

    Publisher metadata APIs frequently expose an article landing page when a
    direct PDF URL is unavailable.  This conservative check is used by E2 to
    distinguish those landing pages from candidates that can be downloaded as
    PDF bytes.  It intentionally does not perform network access.

    Parameters
    ----------
    url : str
        Candidate URL to classify.

    Returns
    -------
    bool
        ``True`` when the path or query strongly indicates a PDF download.
    """
    if not url:
        return False
    try:
        parsed = urlsplit(str(url))
    except ValueError:
        return False
    path = unquote(parsed.path or "").lower()
    query = parse_qs(parsed.query or "", keep_blank_values=True)
    normalized_query = {
        key.lower(): [value.lower() for value in values]
        for key, values in query.items()
    }
    return (
        path.endswith(".pdf")
        or path.endswith("/pdf")
        or ".pdf/" in path
        or "/pdf/" in path
        or "article-pdf" in path
        or any(
            value in {"true", "1", "yes"}
            for value in normalized_query.get("download", [])
        )
    )


def resolve_candidates(db, paper):
    """Return deduplicated full-text candidates for a paper.

    Parameters
    ----------
    db : DatabaseClient
        Database containing discovered URL candidates.
    paper : mapping
        Paper row with ``doi`` and optional legacy ``pdf_url`` fields.

    Returns
    -------
    list of dict
        Candidates ordered by source priority, with legacy ``pdf_url`` kept
        as the final fallback for compatibility.
    """
    candidates = []
    try:
        candidates.extend(db.get_fulltext_locations(paper["doi"]))
    except (AttributeError, KeyError):
        pass
    if hasattr(paper, "get"):
        legacy_url = paper.get("pdf_url")
    else:
        try:
            legacy_url = paper["pdf_url"]
        except (KeyError, TypeError, IndexError):
            legacy_url = None
    if legacy_url:
        candidates.append({
            "url": legacy_url,
            "source": "publisher",
            "priority": 100,
        })
    result = []
    seen = {}
    for candidate in sorted(candidates, key=lambda item: item.get("priority", 100)):
        url = candidate.get("url")
        if not url or "content.openalex.org" in url:
            continue
        verified_oa = bool(candidate.get("openalex_oa_pdf"))
        if not verified_oa and "/accepted/" in url.lower():
            continue
        if url in seen:
            continue
        enriched = {**candidate}
        if verified_oa:
            enriched["verified_oa"] = True
        seen[url] = enriched
        result.append(enriched)
    return result


def eligible_oa_pdf(candidate: dict) -> bool:
    """Require explicit OpenAlex direct-PDF evidence and an eligible version."""
    return bool(candidate.get("verified_oa") and candidate.get("version") in (
        "publishedVersion", "acceptedVersion",
    ))
