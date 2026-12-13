"""Conservative, reversible publication type screening before publisher access."""

import logging
import re
import time
import unicodedata

import requests

from config import CFG

logger = logging.getLogger(__name__)

_SCIENCE_SECTIONS = {
    "research highlights", "in brief", "in science journals", "in other journals", "letter", "letters", "letter to the editor", "news", "scienceinsider",
    "policy forum", "editorial", "perspective", "perspectives", "news focus",
    "news of the week", "book review", "books et al", "new products",
    "careers working life", "careers | working life", "careers: working life",
    "introduction to special issue", "working life", "in memoriam", "obituary", "comment", "published erratum",
    "expression of concern", "retraction of publication", "technical comment",
}
_NOTICE = re.compile(
    r"^(guest editorial|editorial|retraction(?: notice)?|notice of retraction|"
    r"editor['’]s note|editorial expression of concern|expression of concern|"
    r"erratum|corrigendum|publisher['’]s note|author correction|"
    r"publisher correction)(?:\s*[:—–]|\s+(?:on|to|of|for)\b|$)", re.I,
)
_REPLY = re.compile(
    r"^(?:reply\s+(?:to\b|:)|[\w’'.-]+ reply$|(?:[\w’'.-]+[, ]+){1,12}(?:et al\. |and [\w’'.-]+ )reply$)",
    re.I,
)
_ENDPOINT = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"


def _normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def _section(publisher, values):
    if publisher != "science":
        return None
    names = {_normalized(value).replace("-", " ").rstrip(".") for value in values}
    if names.intersection({"research article", "research report", "clinical trial"}):
        return None
    return min(_SCIENCE_SECTIONS.intersection(names), default=None)


def _title_reason(publisher, title):
    text = _normalized(title)
    notice = _NOTICE.match(text)
    if notice:
        return "标题 · " + notice.group(1)
    if re.match(r"^correction\s*:", text):
        return "标题 · correction"
    if publisher == "aps" and _REPLY.match(text):
        return "标题 · 作者答复"
    if publisher == "science":
        if text == "in science journals":
            return "Research Highlights · In Science Journals"
        if text == "in other journals":
            return "Research Highlights · In Other Journals"
        if text == "new products":
            return "标题 · New Products"
        for section in ("scienceinsider", "policy forum", "letter to the editor"):
            if text.startswith(section + ":"):
                return "标题 · " + section
    for word in CFG.NON_RESEARCH_KEYWORDS:
        term = _normalized(word)
        if term in {"response to", "comment on"}:
            if re.match(r"^" + term + r"\s*[:‘“\"']", text):
                return "标题 · " + term
        elif term and text.startswith(term) and (not term[-1].isalnum() or
                                                  not text[len(term):len(term) + 1].isalnum()):
            return "标题 · " + term
    return None


def _crossref_notice(work, doi):
    """Check notices pointing to an earlier work, never updates targeting this DOI."""
    if not isinstance(work, dict) or (work.get("DOI") or "").casefold() != doi.casefold():
        return None
    for update in work.get("update-to") or []:
        if not isinstance(update, dict):
            continue
        kind = _normalized(update.get("type"))
        target = (update.get("DOI") or "").casefold()
        if target and target != doi.casefold() and kind in {
            "retraction", "correction", "expression_of_concern", "withdrawal",
        }:
            return "Crossref · " + kind
    return None


def _lookup(dois):
    query = " OR ".join(f'DOI:"{doi}"' for doi in dois)
    reply = requests.get(
        _ENDPOINT, params={"query": query, "format": "json", "resultType": "core",
                           "pageSize": 100}, timeout=12,
    )
    reply.raise_for_status()
    found = {}
    for item in reply.json()["resultList"]["result"]:
        doi = (item.get("doi") or "").casefold()
        if doi not in dois:
            continue
        values = (item.get("pubTypeList") or {}).get("pubType") or []
        if isinstance(values, list):
            found.setdefault(doi, set()).update(v for v in values if isinstance(v, str))
    return found


def _classify(db, *, lookup=None, failures_only=False, apply=False):
    """Classify unscreened records. Missing or ambiguous evidence keeps the paper."""
    condition = """publisher_page_fetched_status IN ('pending', 'failed')
        AND article_filter IS NULL"""
    if failures_only:
        condition += """ AND (publisher_page_fetched_status = 'failed'
            OR publisher_page_failure_kind IS NOT NULL OR trim(coalesce(publisher_page_fetched_error,'')) <> '')"""
    else:
        condition += " AND relevance_screen_status = 'pending'"
    rows = db.conn.execute(
        f"""SELECT id, doi, title, publisher, abstract, article_type, article_checked
            FROM papers WHERE {condition} ORDER BY id DESC"""
    ).fetchall()
    actions = {}
    pending = {}
    now = time.time()
    for row in rows:
        reason = _title_reason(row["publisher"], row["title"])
        doi = row["doi"].casefold()
        if reason:
            actions[row["id"]] = (reason, row["article_type"], now)
        elif (row["publisher"] == "science" and not (row["abstract"] or "").strip()
              and _normalized(row["article_type"]) not in {"rss · research article", "rss · research-article"}
              and (row["article_checked"] or 0) < now - 7 * 86400
              and re.fullmatch(r"10\.1126/[a-z0-9._-]+", doi)):
            pending[doi] = row["id"]
    if CFG.SCIENCE_TYPE_LOOKUP:
        # Bound requests even if an index outage leaves a backlog.
        for offset in range(0, min(len(pending), 100), 25):
            chunk = list(pending)[offset:offset + 25]
            try:
                found = (lookup or _lookup)(chunk)
            except (requests.RequestException, ValueError, KeyError,
                    TypeError, AttributeError) as error:
                logger.warning("Europe PMC publication types unavailable: %s", type(error).__name__)
                break
            for doi in chunk:
                labels = sorted(found.get(doi, []))
                section = _section("science", labels)
                reason = "Europe PMC · " + section.title() if section else None
                evidence = "Europe PMC · " + (" / ".join(labels) or "未收录")
                actions[pending[doi]] = (reason, evidence, now)
    if apply and actions:
        with db.conn:
            db.conn.executemany(
                """UPDATE papers SET article_filter=?, article_type=?, article_checked=?
                   WHERE id=? AND article_filter IS NULL
                   AND publisher_page_fetched_status IN ('pending','failed')""",
                [(*values, key) for key, values in actions.items()],
            )
    return {row["doi"]: actions[row["id"]][0] for row in rows
            if row["id"] in actions and actions[row["id"]][0]}


def _screen_rss(db, paper, publisher):
    label = getattr(paper, "article_type", None)
    if not CFG.PREFETCH_NON_RESEARCH or publisher != "science":
        return
    label = label.strip() if isinstance(label, str) else ""
    section = _section(publisher, [label])
    reason = ("RSS · " + section.title() if section else
              _title_reason(publisher, getattr(paper, "title", "")))
    if not label and not reason:
        return
    db.conn.execute(
        """UPDATE papers SET article_type=coalesce(?, article_type), article_filter=coalesce(?, article_filter)
           WHERE doi=? COLLATE NOCASE AND article_filter IS NULL
           AND relevance_screen_status='pending'""",
        ("RSS · " + label[:120] if label else None, reason, paper.doi),
    )
    db.conn.commit()
