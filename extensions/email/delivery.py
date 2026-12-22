"""Render an existing report or an explicit no-update notice and deliver it."""

import html
import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime

import yaml

from .mail_config import (
    DATA_DIR,
    EMAIL_TEMPLATE_DIR,
    ROOT,
    _read_yaml,
    load_email_config,
)
from .sender import EmailSender

logger = logging.getLogger(__name__)


def _publisher_stats():
    path = DATA_DIR / "papers.db"
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
        rows = database.execute(
            """SELECT publisher, publisher_page_fetched_status, count(*) FROM papers
               WHERE publisher_page_fetched_date >= datetime('now', '-7 days', 'localtime')
               GROUP BY publisher, publisher_page_fetched_status"""
        )
        stats = {}
        for publisher, status, count in rows:
            entry = stats.setdefault(publisher or "unknown", {"failed": 0, "success": 0})
            entry[status] = count
        return stats


def _load_publishers():
    return _read_yaml(ROOT / "configs/publishers.yaml").get("publishers", [])


def _load_keywords():
    return _read_yaml(ROOT / "configs/keywords.yaml")


def _render_email_template(template_name: str, **kwargs) -> str:
    """Load and render an HTML email template.

    Parameters
    ----------
    template_name : str
        Template filename stem (e.g. 'default' → templates/default.html).
    **kwargs
        Variables to substitute via str.format().

    Returns
    -------
    str
        Rendered HTML string. Falls back to plain text if template is missing.
    """
    if not isinstance(template_name, str) or not re.fullmatch(r"[\w-]+", template_name):
        raise ValueError("Invalid email template name")
    path = EMAIL_TEMPLATE_DIR / f"{template_name}.html"
    if not path.exists():
        logger.warning(f"Email template not found: {path}, falling back")
        return kwargs.get("report_title", "")
    try:
        html = path.read_text(encoding="utf-8")
        return html.format(**kwargs)
    except (KeyError, ValueError) as e:
        logger.warning(f"Email template error {e}: {path}")
        return kwargs.get("report_title", "")


def _template_sections() -> dict[str, str]:
    """Build optional email sections from a single snapshot of each configuration."""
    settings = _read_yaml(ROOT / "configs/settings.yaml")
    source = settings.get("source_access") or settings.get("publisher") or {}
    threshold = source.get("max_consecutive_failures", 3) if isinstance(source, dict) else 3
    enabled_pubs = []
    journal_list_html = ""
    keyword_list_html = ""
    publisher_stats_html = ""
    try:
        enabled_pubs = [entry for entry in _load_publishers() if entry.get("enabled", True)]
        # Deduplicate by journal name (publishers.yaml may have multiple
        # entries for the same journal, e.g. PRL with 2 RSS feeds)
        seen_journals = set()
        unique_pubs = []
        for journal in enabled_pubs:
            name = journal.get("name") or journal.get("id", "")
            if name not in seen_journals:
                seen_journals.add(name)
                unique_pubs.append(journal)
        if unique_pubs:
            items = "".join(
                f"<li>{html.escape(journal.get('name') or journal.get('id', ''))} "
                f"({html.escape(journal.get('publisher', ''))})</li>"
                for journal in unique_pubs
            )
            journal_list_html = f"<ul style=\"margin:8px 0 0;padding-left:20px;color:#374151;font-size:14px;line-height:1.8;\">{items}</ul>"
    except (AttributeError, KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as error:
        logger.warning("Email: omitted journal list (%s)", type(error).__name__)
    kw_cfg = {}
    try:
        kw_cfg = _load_keywords()
        all_topics = []
        for sec in (kw_cfg.get("scope_definition") or {}).values():
            for topic in sec.get("topics", []):
                kw = topic.split("—", 1)[0].strip()
                if kw:
                    all_topics.append(kw)
        for entry in kw_cfg.get("keyword_catalog", []):
            all_topics.extend(entry.get("terms", []))
        if all_topics:
            items = "".join(
                f"<span style=\"display:inline-block;padding:2px 8px;margin:2px 4px;background:#eef2ff;color:#4338ca;border-radius:4px;font-size:12px;\">{html.escape(kw)}</span>"
                for kw in all_topics[:30]
            )
            keyword_list_html = f"<div style=\"margin:8px 0 0;line-height:2;\">{items}</div>"
            if len(all_topics) > 30:
                keyword_list_html += f"<p style=\"margin:4px 0 0;color:#9ca3af;font-size:12px;\">… 共 {len(all_topics)} 个关键词</p>"
    except (AttributeError, KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as error:
        logger.warning("Email: omitted keyword list (%s)", type(error).__name__)
    # Full screening text block (for detailed template)
    domain_block_html = ""
    try:
        scope = kw_cfg.get("scope_definition", {})
        if scope:
            block_text = yaml.safe_dump(
                {key: kw_cfg[key] for key in (
                    "scope_definition", "context_gates", "irrelevant_fields", "keyword_catalog"
                ) if kw_cfg.get(key)},
                allow_unicode=True, sort_keys=False,
            )
            block_text = html.escape(block_text, quote=False)
            domain_block_html = (
                f"<div style=\"margin:8px 0 0;padding:12px;background:#f1f5f9;"
                f"border-radius:4px;font-size:12px;line-height:1.6;"
                f"color:#374151;\">"
                f"<pre style=\"margin:0;white-space:pre-wrap;word-break:break-word;"
                f"max-height:400px;overflow-y:auto;font-family:inherit;\">"
                f"{block_text}</pre></div>"
                f"<div style=\"margin:16px 0 0;padding:14px;background:#fef3c7;"
                f"border-left:4px solid #f59e0b;border-radius:4px;\">"
                f"<p style=\"margin:0;color:#92400e;font-size:13px;"
                f"line-height:1.6;\">"
                f"<strong>💡 关于筛选依据</strong>：以上领域定义由 LLM 根据课题组大方向"
                f"和成员提供的关键词理解生成，<strong>可能存在偏差或遗漏</strong>。"
                f"如果您对筛选标准有任何改进建议，"
                f"欢迎直接回复此邮件反馈 🙏</p></div>"
            )
    except (AttributeError, KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as error:
        logger.warning("Email: omitted scope description (%s)", type(error).__name__)
    try:
        enabled_publishers = {
            entry.get("publisher") or entry.get("id") for entry in enabled_pubs
        }
        pub_stats = _publisher_stats()
        if pub_stats:
            rows = ""
            for pub, stats in sorted(pub_stats.items()):
                if enabled_publishers and pub not in enabled_publishers:
                    continue  # skip publishers without any enabled journal
                if stats["failed"] >= threshold:
                    status_display = f"🚫 Blocked ({stats['failed']} failures)"
                    status_color = "#dc2626"
                else:
                    status_display = f"✅ OK ({stats['success']} successes)"
                    status_color = "#16a34a"
                rows += f"""<tr>
<td style="padding:6px 12px;border-bottom:1px solid #f3f4f6;color:#374151;font-size:13px;">{html.escape(pub)}</td>
<td style="padding:6px 12px;border-bottom:1px solid #f3f4f6;color:{status_color};font-size:13px;text-align:center;">{status_display}</td>
</tr>
"""
            publisher_stats_html = f"""<table style=\"width:100%;border-collapse:collapse;margin:8px 0 0;\">
<thead><tr>
<th style=\"padding:8px 12px;border-bottom:2px solid #e5e7eb;color:#6b7280;font-size:12px;text-align:left;text-transform:uppercase;\">Publisher</th>
<th style=\"padding:8px 12px;border-bottom:2px solid #e5e7eb;color:#6b7280;font-size:12px;text-align:center;text-transform:uppercase;\">Status (past 7 days)</th>
</tr></thead>
<tbody>{rows}</tbody></table>"""
    except (AttributeError, KeyError, TypeError, ValueError, sqlite3.Error) as error:
        logger.warning("Email: omitted publisher statistics (%s)", type(error).__name__)

    return {
        "journal_list": journal_list_html,
        "keyword_list": keyword_list_html,
        "domain_block": domain_block_html,
        "publisher_stats": publisher_stats_html,
        "threshold": str(threshold),
    }


def _deliver(report_path, to_addrs, template, *, dry_run=False):
    date_str = datetime.now().astimezone().date().isoformat()
    if report_path is not None:
        subject = f"PapersCrawler Report - {date_str}"
        report_title = f"PapersCrawler 文献追踪报告 — {date_str}"
        attachments = [str(report_path)]
        # 从报告文件中统计论文数量（## 标题即为论文条目）
        report_text = report_path.read_text(encoding="utf-8")
        paper_count = str(report_text.count("**DOI**") or len(re.findall(r"(?m)^## (?!目录)[^#]", report_text)))
        paper_msg = f"共收录 {paper_count} 篇相关论文，详细内容请参见附件报告。"
        attachment_section = """              <table role="presentation" style="width:100%;border-collapse:collapse;margin:24px 0;">
                <tr>
                  <td align="center" style="padding:16px;background-color:#f0fdf4;border-radius:6px;border:1px solid #bbf7d0;">
                    <span style="font-size:13px;color:#16a34a;font-weight:500;">📎 报告文件已随此邮件附上</span>
                  </td>
                </tr>
              </table>"""
    else:
        subject = f"PapersCrawler Report - {date_str} (No Updates)"
        report_title = f"PapersCrawler 文献追踪报告 — {date_str}（无新增）"
        paper_msg = "本期无新增相关论文，无需关注。"
        attachment_section = ""
        attachments = None

    sections = _template_sections() if template == "detailed" else {}
    body = _render_email_template(
        template, report_title=report_title, paper_msg=paper_msg,
        attachment_section=attachment_section, **sections,
    )
    if dry_run:
        print(f"Dry-run: {subject}, {len(to_addrs)} recipient(s), template={template}")
        print(f"Attachment: {report_path or 'none'}")
        return
    config = load_email_config()
    if not config or not to_addrs:
        raise ValueError("SMTP credentials and at least one recipient are required")
    config["to_addrs"] = to_addrs
    EmailSender(**config).send(subject, body, body_type="html", attachments=attachments)
    logger.info("Message sent to %d recipient(s)", len(to_addrs))
