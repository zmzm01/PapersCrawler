"""Offline publication evidence. Never evaluate JavaScript or render stored HTML."""

import gzip
import hashlib
import json
import re
import time
from urllib.parse import unquote, urlsplit

from parsel import Selector


def _aps_data(selector):
    for script in selector.css("script::text").getall():
        for start in re.finditer(r"(?:Object\.assign\(\s*window\.apsPageData\s*,|window\.apsPageData\s*=)\s*", script):
            try:
                data, _ = json.JSONDecoder().raw_decode(script[start.end():])
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("pageType"):
                return data
    return {}


def _aps_doi(selector):
    content = _aps_data(selector).get("content")
    return str(content.get("id") or "") if isinstance(content, dict) else ""


_NEWS_HEADER = ".news-article__hero__top-meta"
_JOURNAL_HEADER = "header .meta-panel__type"


def _science_article(selector, title):
    """Check for an identifiable article before treating shared scripts as a block."""
    if title.strip().casefold().startswith(("just a moment", "请稍候", "access denied",
                                           "attention required", "checking your browser")):
        return False
    if not selector.css("h1") or not selector.css(f"{_NEWS_HEADER}, {_JOURNAL_HEADER}"):
        return False
    dois = _page_dois(selector)
    return len(dois) == 1 and next(iter(dois)).startswith("10.1126/")


def _section_labels(selector):
    names = {"citation_section", "article:section", "dc.type", "citation_article_type",
             "article:section_name", "citation_article_section", "section"}
    labels = [meta.attrib.get("content", "") for meta in selector.css("meta[content]")
              if (meta.attrib.get("name") or meta.attrib.get("property") or "").lower() in names]
    for node in selector.css(f"{_JOURNAL_HEADER} > span, header .meta-panel__overline > span, "
                             f"{_NEWS_HEADER} li a"):
        labels.append(node.xpath("normalize-space(.)").get(""))
    for node in selector.css("article .kicker, .article-header__kicker, .article__category, .article-type"):
        labels.append(node.xpath("string(.)").get(""))
    return list(dict.fromkeys(" ".join(label.split()) for label in labels if 0 < len(label) <= 150))[:12]


def _inspect_html(html, doi):
    if html == "":
        return [], "none"
    if not isinstance(html, str) or len(html.encode()) > 10 * 1024 * 1024:
        raise ValueError("HTML 超过 10 MiB 或格式无效。")
    if not re.search(r"<(?:html|head|body|title|meta|article)\b", html, re.I):
        raise ValueError("请选择保存的文章 HTML 文件。")
    selector = Selector(text=html)
    title = selector.css("title").xpath("string(.)").get("").strip().lower()
    if title.startswith(("just a moment", "checking your browser", "access denied", "请稍候")):
        raise ValueError("这是访问验证页，请在文章页面加载完成后重新保存。")
    observed = _page_dois(selector)
    if observed and observed != {doi.casefold()}:
        raise ValueError("页面 DOI 与目标论文不符，请核对文件。")
    labels = _section_labels(selector)
    if _aps_data(selector).get("pageType") == "accepted_paper":
        labels.append("accepted_paper")
    return labels, "matched" if observed else "unverified"


def _page_dois(selector):
    values = [_aps_doi(selector)]
    for meta in selector.css("meta[name][content]"):
        if meta.attrib["name"].lower() in {"citation_doi", "dc.identifier", "prism.doi", "dc.doi"}:
            values.append(meta.attrib["content"])
    for link in selector.css('link[rel="canonical"]::attr(href)').getall():
        values.append(urlsplit(link).path)
    # Careers stories have a distinct web DOI. Only the print ePDF identifies
    # the journal item. Never collect arbitrary reference links or related cards.
    if selector.css(_NEWS_HEADER):
        for link in selector.css('a[href*="/doi/epdf/"]'):
            if not link.xpath("../span[contains(., 'version of this story appeared in Science')]"):
                continue
            values.append(urlsplit(link.attrib["href"]).path)
    elif selector.css(_JOURNAL_HEADER):
        values.extend(selector.css('meta[name="publication_doi"]::attr(content)').getall())
    observed = set()
    for value in values:
        match = re.search(r"\b10\.\d{4,9}/\S+", unquote(value).strip())
        if match:
            observed.add(match.group().casefold().rstrip("/"))
    return observed


def _record(conn, paper, action, reason, note="", html="", source="manual", confirm=False):
    labels, verification = _inspect_html(html, paper["doi"])
    if verification == "unverified" and not confirm:
        raise ValueError("未识别到 DOI。请确认文件对应本篇论文后勾选「已核对」再提交。")
    digest = None
    if html:
        raw = html.encode()
        digest = hashlib.sha256(raw).hexdigest()
        conn.execute(
            "INSERT OR IGNORE INTO article_review_html(sha256, html_gzip) VALUES (?, ?)",
            (digest, gzip.compress(raw, compresslevel=5)),
        )
    conn.execute(
        """INSERT INTO article_reviews
           (doi, publisher, journal, title, action, reason, note, source, previous_filter,
            html_sha256, verification, sections, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (paper["doi"], paper["publisher"], paper["journal"], paper["title"], action,
         reason, note, source, paper["article_filter"], digest, verification,
         json.dumps(labels, ensure_ascii=False), time.time()),
    )
