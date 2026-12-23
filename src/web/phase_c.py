"""Queue, offline article preview and single-paper recovery for Phase C."""

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlencode, urlsplit

from fastapi import HTTPException

from article_evidence import _record
from common import clean_extracted_text
from db.database import DatabaseClient
from db.sql import ACCEPTED_RECHECK_SQL, PUBLICATION_CHECK_SQL
from pipeline.base import SCRAPER_MAP
from pipeline.phase_e2 import PUBLISHER_DOMAINS

_LIMIT = 20
_LOCK = threading.Lock()
_QUEUE = f"""
SELECT p.id, p.doi, p.title, p.journal, p.publisher, p.abstract, p.pdf_url,
       p.article_filter, p.article_type, p.accepted_until, p.aps_vor_url,
       p.id IN (SELECT id FROM papers WHERE {ACCEPTED_RECHECK_SQL}) AS was_accepted,
       p.id IN (SELECT id FROM papers WHERE {PUBLICATION_CHECK_SQL}) AS publication_check,
       (SELECT html_sha256 FROM article_reviews r WHERE r.doi=p.doi
        AND html_sha256 IS NOT NULL ORDER BY id DESC LIMIT 1) AS sample_hash,
       (SELECT reason FROM article_reviews r WHERE r.doi=p.doi AND action='suggest'
        ORDER BY id DESC LIMIT 1) AS suggestion,
       p.page_url, p.publisher_page_fetched_status AS status,
       p.publisher_page_failure_kind AS kind, p.publisher_page_fetched_date AS attempted,
       p.publisher_page_retry_count AS retries, p.publisher_page_retry_after AS retry_after,
       p.publisher_page_fetched_error AS error, coalesce(l.retry_at, 0) AS publisher_until
FROM papers p LEFT JOIN publisher_rate_limits l ON l.publisher = p.publisher
WHERE (publication_check OR coalesce(p.article_filter, 'keep') <> 'keep' OR p.publisher_page_fetched_status = 'failed' OR
       (p.publisher_page_fetched_status = 'pending' AND
        (coalesce(p.publisher_page_failure_kind, '') <> '' OR
         trim(coalesce(p.publisher_page_fetched_error, '')) <> '')))
"""
_REASONS = {
    "bot_block": "站点验证", "proxy_connection": "代理连接失败",
    "navigation_timeout": "页面导航超时", "navigation_failed": "导航失败",
    "auth_required": "需要登录或访问受限", "parse_error": "文章字段未就绪",
    "access_budget": "超出访问时限", "launch_error": "浏览器启动失败",
    "rate_limited": "来源限流",
}


def _entry(row):
    paper = dict(row)
    paper["version"] = hashlib.sha256(json.dumps(paper).encode()).hexdigest()
    until = paper["publisher_until"]
    if paper["retry_after"]:
        until = max(until, datetime.fromisoformat(paper["retry_after"]).timestamp())
    paper["accepted"] = paper["article_filter"] == "accepted"
    paper["recheck"] = datetime.fromtimestamp(paper["accepted_until"]).strftime(
        "%Y-%m-%d %H:%M") if paper["accepted_until"] is not None else ""
    paper["until"] = until
    paper["release"] = datetime.fromtimestamp(until).strftime("%m-%d %H:%M:%S")
    paper["reason"] = _REASONS.get(paper["kind"], paper["kind"] or "抓取失败")
    if paper["publication_check"] and not paper["kind"]:
        paper["reason"] = "到期复查" if paper["was_accepted"] else "待核实出版状态"
    paper["doi_url"] = "https://doi.org/" + quote(paper["doi"], safe="/")
    return paper


def _queue_context(db, search, publisher, state, page, enabled, safe_url):
    rows = db.conn.execute(_QUEUE + " ORDER BY attempted DESC, p.id DESC").fetchall()
    publishers = sorted({row["publisher"] for row in rows if row["publisher"]})
    now = time.time()
    results = []
    for row in rows:
        if publisher and publisher != row["publisher"]:
            continue
        if search.casefold() not in f"{row['title'] or ''} {row['doi']}".casefold():
            continue
        paper = _entry(row)
        paper["page_url"] = safe_url(paper["page_url"])
        paper["supported"] = bool(
            paper["page_url"] and paper["publisher"] in enabled
            and paper["publisher"] in SCRAPER_MAP
        )
        paper["cooling"] = paper["until"] > now
        paper["due"] = paper["accepted_until"] is not None and paper["accepted_until"] <= now
        paper["archived"] = paper["article_filter"] not in (None, "keep")
        paper["uncertain"] = (paper["publication_check"] and not paper["was_accepted"]) or (
            not paper["archived"] and not paper["article_filter"]
            and paper["publisher"] == "science"
            and "research article" not in (paper["article_type"] or "").lower().replace("-", " ")
        )
        results.append(paper)

    active = [paper for paper in results if not paper["archived"]]
    groups = {
        "": ("待处理", active),
        "review": ("待判定", [paper for paper in active if paper["uncertain"]]),
        "recheck": ("到期复查", [paper for paper in active
                                if paper["publication_check"] and paper["was_accepted"]]),
        "ready": ("可重试", [p for p in active if p["supported"] and not p["cooling"]]),
        "cooling": ("冷却中", [paper for paper in active if paper["cooling"]]),
        "accepted": ("待正式发表", [paper for paper in results if paper["accepted"]]),
        "excluded": ("已排除", [paper for paper in results if paper["archived"] and not paper["accepted"]]),
    }
    state = state if state in groups else ""
    results = groups[state][1]
    pages = max(1, (len(results) + _LIMIT - 1) // _LIMIT)
    page = min(max(1, page), pages)

    def link(number, selected=state):
        return "/phase-c?" + urlencode(dict(
            search=search, publisher=publisher, state=selected, page=number,
        ))

    return dict(
        papers=results[(page - 1) * _LIMIT:page * _LIMIT], search=search,
        publisher=publisher, publishers=publishers, state=state, total=len(active),
        tabs=[(key, label, len(items), link(1, key)) for key, (label, items) in groups.items()],
        matched=len(results), page=page, pages=pages, reasons=_REASONS_BY_ACTION,
        previous=link(page - 1) if page > 1 else "", next=link(page + 1) if page < pages else "",
    )


def _pdf_url(value, publisher):
    if not value:
        return ""
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if (url.scheme == "https" and url.port in (None, 443) and url.username is None
                and not url.fragment and not any(char.isspace() for char in value)
                and len(value) <= 2048 and "\\" not in value
                and any(host == domain or host.endswith("." + domain)
                        for domain in PUBLISHER_DOMAINS.get(publisher, ()))):
            return value
    except ValueError:
        pass
    raise HTTPException(422, "请使用该出版社域名下的 HTTPS PDF 地址。")


def _preview(paper, body):
    scraper_class = SCRAPER_MAP.get(paper["publisher"], (None,))[0]
    if not scraper_class:
        raise HTTPException(422, "该出版社没有可用解析器，请手动填写。")
    try:
        with TemporaryDirectory() as folder:
            scraper = scraper_class(folder)
            scraper.html = body.decode("utf-8-sig")
            scraper.page_url = paper["page_url"]
            parsed = scraper.parse_page()
    except Exception as error:
        raise HTTPException(422, "无法解析，请保存完整文章页为 UTF-8 HTML，或手动填写。") from error
    observed = unquote((parsed.doi or "").strip()).casefold()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        observed = observed.removeprefix(prefix).strip()
    if not observed or observed != paper["doi"].casefold():
        raise HTTPException(422, "未找到匹配的 DOI，请核对文章。")
    try:
        pdf_url = _pdf_url(parsed.pdf_url or "", paper["publisher"])
    except HTTPException:
        pdf_url = ""
    if not (parsed.abstract or pdf_url):
        raise HTTPException(422, "文章中没有可提取的摘要或 PDF 链接。")
    return {"abstract": parsed.abstract or "", "pdf_url": pdf_url}


def _save(db, paper, body):
    try:
        fields = json.loads(body)
        abstract = fields.get("abstract", "").strip()
        pdf_url = fields.get("pdf_url", "").strip()
    except (ValueError, AttributeError) as error:
        raise HTTPException(422, "补录内容格式无效。") from error
    if len(abstract) > 50000:
        raise HTTPException(422, "摘要不能超过 50000 个字符。")
    abstract = clean_extracted_text(abstract) or ""
    pdf_url = _pdf_url(pdf_url, paper["publisher"])
    if not abstract and not pdf_url:
        raise HTTPException(422, "请填写摘要或 PDF 地址。")
    if fields.get("html"):
        try:
            _record(db.conn, paper, "sample", "人工补录页面", html=fields["html"])
        except ValueError as error:
            raise HTTPException(422, f"{error} 可取消勾选留存后仅保存字段。") from error
    if pdf_url:
        db.conn.execute("UPDATE papers SET pdf_url = ? WHERE id = ?", (pdf_url, paper["id"]))
    if abstract:
        db.conn.execute(
            "UPDATE papers SET abstract = ?, abstract_source = 'manual' WHERE id = ?",
            (abstract, paper["id"]),
        )
    needs_publication = not pdf_url and bool(db.conn.execute(
        f"SELECT {PUBLICATION_CHECK_SQL} FROM papers WHERE id=?", (paper["id"],),
    ).fetchone()[0])
    complete = bool(abstract or (paper["abstract"] or "").strip()) and not needs_publication
    if complete:
        db.conn.execute(
            """UPDATE papers SET publisher_page_fetched_status = 'success',
               publisher_page_fetched_date = ?, publisher_page_fetched_error = NULL,
               publisher_page_failure_kind = NULL, publisher_page_retry_count = 0,
               publisher_page_retry_after = NULL WHERE id = ?""",
            (str(datetime.now()), paper["id"]),
        )
    version = ""
    if not complete:
        row = db.conn.execute(_QUEUE + " AND p.id = ?", (paper["id"],)).fetchone()
        version = _entry(row)["version"]
    db.conn.commit()
    return {"complete": complete, "version": version, "needs_publication": needs_publication}


def _retry(path, paper):
    if paper["until"] > time.time():
        raise HTTPException(409, "仍在冷却中，可离线补录。")
    command = [sys.executable, str(Path(__file__).resolve().parents[2] / "tools/retry_phase_c.py"),
               "--run", "--", paper["doi"]]
    if not os.environ.get("DISPLAY") and shutil.which("xvfb-run"):
        command[:0] = ["xvfb-run", "-a"]
    result = subprocess.run(
        command, env={**os.environ, "PAPERSCRAWLER_RETRY_DB": str(Path(path).resolve())},
        check=False,
    )
    if result.returncode:
        with DatabaseClient(path) as db:
            if db.conn.execute(
                "SELECT 1 FROM papers WHERE id=? AND article_filter='accepted'", (paper["id"],),
            ).fetchone():
                return {"complete": True, "accepted": True}
        raise HTTPException(409, "未完成抓取，请刷新查看冷却状态及抓取记录。")
    return {"complete": True}


_REASONS_BY_ACTION = {
    "exclude": ("Careers · Working Life", "Policy Forum", "Introduction to Special Issue",
                "Letter", "Editorial",
                "ScienceInsider / News", "Perspective", "Research Highlights", "书评", "Reply / Comment",
                "更正或撤稿声明", "其他非研究内容"),
    "keep": ("研究论文", "研究短文", "其他研究内容"),
    "accepted": ("Accepted Paper",),
    "restore": ("已正式发表", "误判为非研究", "需要重新核对"),
    "sample": ("补充页面样本", "DOI 无法解析", "摘要无法解析", "页面结构异常"),
}


def _decision(db, paper, action, body):
    try:
        fields = json.loads(body)
        reason = fields.get("reason", "").strip()
        note = fields.get("note", "").strip()
        html = fields.get("html", "")
        if reason not in _REASONS_BY_ACTION[action]:
            raise ValueError("请选择判定原因。")
        if reason.startswith("其他") and not note:
            raise ValueError("选择其他类型时请填写具体依据。")
        if len(note) > 2000:
            raise ValueError("备注最多 2000 字。")
        if action == "sample" and not html:
            raise ValueError("请先选择 HTML 文件。")
        _record(db.conn, paper, action, reason, note, html,
                confirm=fields.get("confirm") is True)
    except (AttributeError, ValueError, TypeError, RecursionError) as error:
        message = str(error) if type(error) is ValueError else "请提交有效的判定原因和页面样本。"
        raise HTTPException(422, message) from error
    if action != "sample":
        decision = {"exclude": "人工 · " + reason, "accepted": "accepted"}.get(action, "keep")
        until = time.time() + 7 * 86400 if action == "accepted" else None
        db.conn.execute(
            """UPDATE papers SET article_filter=?, accepted_until=?,
               aps_vor_checked_at=NULL, aps_vor_url=NULL WHERE id=?""",
            (decision, until, paper["id"]),
        )
    db.conn.commit()
    return {"complete": True}


def _history(db, search, action, page):
    conditions = []
    params = []
    if search:
        conditions.append("instr(lower(doi || ' ' || coalesce(title,'') || ' ' || reason"
                          " || ' ' || coalesce(note,'') || ' ' || sections), lower(?)) > 0")
        params.append(search)
    if action:
        conditions.append("action=?")
        params.append(action)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    total, samples = db.conn.execute(
        "SELECT COUNT(*), COUNT(html_sha256) FROM article_reviews" + where, params,
    ).fetchone()
    pages = max(1, (total + _LIMIT - 1) // _LIMIT)
    page = min(max(1, page), pages)
    rows = db.conn.execute(
        "SELECT * FROM article_reviews" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, _LIMIT, (page - 1) * _LIMIT),
    )
    records = [dict(dict(row), recorded=datetime.fromtimestamp(row["created_at"]).strftime(
        "%Y-%m-%d %H:%M"), labels=json.loads(row["sections"])) for row in rows]

    def link(number):
        return "/phase-c/reviews?" + urlencode(dict(search=search, action=action, page=number))

    return dict(records=records, total=total, samples=samples, search=search, action=action,
                page=page, pages=pages, previous=link(page - 1) if page > 1 else "",
                next=link(page + 1) if page < pages else "")


def _process(path, paper_id, action, version, body):
    if not _LOCK.acquire(blocking=False):
        raise HTTPException(409, "另一个处理任务正在运行，请稍后重试。")
    try:
        with DatabaseClient(path) as db:
            if action == "save" or action in _REASONS_BY_ACTION:
                db.conn.execute("BEGIN IMMEDIATE")
            row = db.conn.execute(_QUEUE + " AND p.id = ?", (paper_id,)).fetchone()
            if not row or _entry(row)["version"] != version:
                raise HTTPException(409, "记录已更新，请刷新页面。")
            paper = _entry(row)
            archived = paper["article_filter"] not in (None, "keep")
            if action != "sample" and archived != (action == "restore"):
                raise HTTPException(409, "论文状态已变化，请刷新。")
            if action in _REASONS_BY_ACTION:
                if action == "keep" and paper["article_filter"] == "keep":
                    raise HTTPException(409, "已保留该论文。")
                return _decision(db, paper, action, body)
            if action == "replay":
                sample = db.conn.execute(
                    "SELECT html_gzip FROM article_review_html WHERE sha256=?",
                    (paper["sample_hash"],),
                ).fetchone()
                if not sample:
                    raise HTTPException(404, "未找到本篇文章的 HTML 样本。")
                try:
                    html = gzip.decompress(sample[0])
                except (OSError, EOFError) as error:
                    raise HTTPException(422, "HTML 样本已损坏。") from error
                if hashlib.sha256(html).hexdigest() != paper["sample_hash"]:
                    raise HTTPException(422, "HTML 样本校验失败。")
                return _preview(paper, html)
            if action == "preview":
                return _preview(paper, body)
            if action == "save":
                return _save(db, paper, body)
        return _retry(path, paper)
    finally:
        _LOCK.release()
