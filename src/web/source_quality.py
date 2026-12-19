"""Read-only access statistics and E2 history, grouped by Shanghai calendar day."""

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

_STAGES = {"page_fetch": "文章页", "lazy_page_fetch": "补链接",
           "pdf_download": "PDF 下载", "launch": "启动", "prewarm": "预热"}
_ACTIONS = {"manual": "人工补传", "reuse": "复用文件", "deferred": "延期",
            "parsed": "MinerU 解析", "failed": "处理失败", "skipped": "跳过",
            "identity": "文件核对"}
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _ratio(count, total):
    return f"{count}/{total} · {count / total:.0%}" if total else "—"


def _report(conn, days, doi, now=None):
    now = now or datetime.now(_SHANGHAI)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    previous = start - timedelta(days=days)
    # Compare equal elapsed intervals, excluding the remainder of the last day.
    previous_end = now - timedelta(days=days)
    groups = defaultdict(Counter)
    publishers = defaultdict(Counter)
    history = []
    recovery = defaultdict(lambda: defaultdict(set))
    waiting = {}
    elapsed = defaultdict(list)
    failures = Counter()
    operations = Counter()
    selected = " AND doi=? COLLATE NOCASE" if doi else ""
    params = [previous.isoformat(), now.isoformat()] + ([doi] if doi else [])
    for row in conn.execute(
        """SELECT attempted_at, phase, publisher, doi, operation, backend, outcome,
                  failure_kind, duration_ms, proxy_route, response_json, backend_version, delay_range
           FROM browser_backend_events WHERE attempted_at BETWEEN ? AND ?
           AND phase IN ('C','E2')""" + selected, params,
    ):
        when = datetime.fromisoformat(row["attempted_at"]).replace(tzinfo=_SHANGHAI)
        stage = row["operation"]
        if stage not in _STAGES or previous_end < when < start:
            continue
        try:
            evidence = json.loads(row["response_json"] or "{}")
        except ValueError:
            evidence = {}
        if not isinstance(evidence, dict):
            evidence = {}
        publisher = row["publisher"] or "未知"
        outcome = row["outcome"]
        reason = row["failure_kind"] or ""
        transport = str(evidence.get("transport") or "未记录")
        if evidence.get("pdf_request_sent") is False:
            transport = "未发 PDF 请求"
        backend = row["backend"]
        version = row["backend_version"] or ""
        if row["proxy_route"] == "open_http":
            transport = "open_http"
        route = row["proxy_route"] or "—"
        key = (publisher, row["phase"], _STAGES[stage], backend, version, route, transport,
               row["delay_range"] or "—")
        if stage in ("page_fetch", "lazy_page_fetch", "pdf_download"):
            summary = publishers[publisher, row["phase"], _STAGES[stage]]
            prefix = "prior_" if when < start else ""
            summary[prefix + outcome] += 1
            summary[prefix + "block"] += int(reason == "bot_block")
        counts = groups[key]
        if when < start:
            counts["prior_" + outcome] += 1
            continue
        counts[outcome] += 1
        counts["block"] += int(reason == "bot_block")
        if outcome == "failed":
            failures[reason or "未知"] += 1
        if stage in ("page_fetch", "lazy_page_fetch", "pdf_download"):
            operations[outcome] += 1
        if row["duration_ms"] is not None:
            counts["ms"] += row["duration_ms"]
            counts["timed"] += 1
        if doi:
            detail = " · ".join(filter(None, [outcome, reason, route, backend, transport,
                                               str(evidence.get("http_status") or "")]))
            history.append((when, row["phase"] + " " + _STAGES[stage], detail))
    trends = []
    for key, counts in sorted(publishers.items()):
        total = counts["success"] + counts["failed"]
        prior = counts["prior_success"] + counts["prior_failed"]
        trends.append((*key, _ratio(counts["success"], total),
                       _ratio(counts["prior_success"], prior),
                       _ratio(counts["block"], total), _ratio(counts["prior_block"], prior)))
    rows = []
    for key, counts in sorted(groups.items()):
        total = counts["success"] + counts["failed"]
        prior = counts["prior_success"] + counts["prior_failed"]
        if not total and not counts["skipped"] and not prior:
            continue
        rows.append((*key, _ratio(counts["success"], total),
                     _ratio(counts["prior_success"], prior),
                     _ratio(counts["block"], total), counts["skipped"],
                     f'{counts["ms"] / counts["timed"] / 1000:.1f}s' if counts["timed"] else "—"))
    params[0] = start.isoformat()
    for row in conn.execute(
        """SELECT occurred_at, publisher, doi, action, detail FROM e2_events
           WHERE occurred_at BETWEEN ? AND ?""" + selected + " ORDER BY occurred_at,id", params,
    ):
        publisher = row["publisher"] or "未知"
        paper = row["doi"]
        action = row["action"]
        when = datetime.fromisoformat(row["occurred_at"])
        if action != "identity":
            recovery[publisher]["all"].add(paper)
            recovery[publisher][action].add(paper)
        if action in ("deferred", "failed"):
            waiting.setdefault(paper, when)
        if action == "parsed" and paper in waiting:
            elapsed[publisher].append((when - waiting.pop(paper)).total_seconds() / 3600)
        if doi:
            history.append((when, _ACTIONS.get(action, action), row["detail"] or ""))
    summaries = []
    for publisher, records in sorted(recovery.items()):
        size = len(records["all"])
        summaries.append((publisher, size, _ratio(len(records["deferred"]), size),
                          _ratio(len(records["manual"]), size), len(records["parsed"]),
                          f"{median(elapsed[publisher]):.1f} h" if elapsed[publisher] else "—"))
    history.sort(key=lambda entry: entry[0], reverse=True)
    return dict(trends=trends, rows=rows, history=history, summaries=summaries, days=days, doi=doi,
                start=start.date(), failures=failures.most_common(), operations=operations)
