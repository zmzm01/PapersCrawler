"""
Phase H: Email delivery.

Sends today's auto-generated report if it exists,
or a no-update notification if no report was generated.
Uses HTML email template from templates/email/<name>.html.
"""

import html
import logging
import re
from datetime import datetime
from pathlib import Path
from sqlite3 import Error as DatabaseError

from config import (
    CFG,
    EMAIL_TEMPLATE_DIR,
    build_scope_block,
    load_email_config,
    load_email_recipients,
    load_keywords,
    load_publishers,
)
from pipeline.run_history import record_phase_issue
from processors.email_sender import EmailSender

logger = logging.getLogger(__name__)


def _render_email_template(template_name: str, **kwargs) -> str:
    """Load and render an HTML email template.

    Parameters
    ----------
    template_name : str
        Template filename stem (e.g. 'default' → templates/email/default.html).
    **kwargs
        Variables to substitute via str.format().

    Returns
    -------
    str
        Rendered HTML string. Falls back to plain text if template is missing.
    """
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


def _template_sections(db) -> dict[str, str]:
    """Build optional email sections from a single snapshot of each configuration."""
    threshold = CFG.PUBLISHER_MAX_CONSECUTIVE_FAILURES
    enabled_pubs = []
    journal_list_html = ""
    keyword_list_html = ""
    publisher_stats_html = ""
    try:
        enabled_pubs = [entry for entry in load_publishers() if entry.get("enabled", True)]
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
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
        logger.warning("Phase H: omitted journal list (%s)", type(error).__name__)
    kw_cfg = {}
    try:
        kw_cfg = load_keywords()
        all_topics = []
        for sec in (kw_cfg.get("scope_definition") or {}).values():
            for t in sec.get("topics", []):
                kw = t.split("—")[0].strip() if "—" in t else t.strip()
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
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
        logger.warning("Phase H: omitted keyword list (%s)", type(error).__name__)
    # Full screening text block (for detailed template)
    domain_block_html = ""
    try:
        scope = kw_cfg.get("scope_definition", {})
        gates = kw_cfg.get("context_gates", [])
        irr = kw_cfg.get("irrelevant_fields", {})
        catalog = kw_cfg.get("keyword_catalog", [])
        if scope:
            block_text = build_scope_block(
                scope,
                context_gates=gates,
                irrelevant_fields=irr,
                keyword_catalog=catalog,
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
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
        logger.warning("Phase H: omitted scope description (%s)", type(error).__name__)
    try:
        enabled_publishers = {
            entry.get("publisher") or entry.get("id") for entry in enabled_pubs
        }
        pub_stats = db.get_publisher_page_stats(days=7)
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
    except (AttributeError, KeyError, TypeError, ValueError, DatabaseError) as error:
        logger.warning("Phase H: omitted publisher statistics (%s)", type(error).__name__)

    return {
        "journal_list": journal_list_html,
        "keyword_list": keyword_list_html,
        "domain_block": domain_block_html,
        "publisher_stats": publisher_stats_html,
        "threshold": str(threshold),
    }


def phase_h_email(db, auto_dir, report_path=None, to_addrs=None):
    """Send today's auto report or a no-update notification via email.

    Recipients are resolved via ``load_email_recipients()`` (reads
    ``data/email.yaml`` first, falls back to ``.env SMTP_TO_ADDRS``).
    The ``to_addrs`` parameter overrides this when provided (e.g. for
    selective sending — currently unused, kept for API compatibility).

    Parameters
    ----------
    db : DatabaseClient
    auto_dir : Path
        Directory containing auto-generated daily reports.
    report_path : Path, optional
        Specific report file to send. If None, uses today's auto report.
    to_addrs : list of str, optional
        Explicit recipient list (deprecated — kept for signature compat).
        If None, resolves via load_email_recipients().
    """
    logger.info("--- Phase H: Email delivery ---")
    if CFG.SKIP_PHASE_H:
        logger.info("Phase H: SKIP_PHASE_H=True, skipping")
        return

    try:
        email_cfg = load_email_config()
    except Exception as e:
        record_phase_issue(db, "H", "邮件配置解析", e)
        logger.warning(f"Email config parse failed: {e}")
        return
    if not email_cfg:
        record_phase_issue(db, "H", "未配置邮件")
        logger.info("Phase H: no email config, skipping")
        return

    username = email_cfg.get("username", "")
    password = email_cfg.get("password", "")
    if not username or not password or "@" not in username:
        record_phase_issue(db, "H", "未配置凭据")
        logger.info("Phase H: email credentials not configured, skipping")
        return

    # 收件人来源：to_addrs 参数（选择性发送）> email.yaml / .env 回退
    if to_addrs is None:
        to_addrs = load_email_recipients()
    if not to_addrs:
        record_phase_issue(db, "H", "无收件人")
        logger.info("Phase H: no recipients, skipping")
        return
    logger.info(f"Phase H: {len(to_addrs)} recipient(s)")

    sender = EmailSender(
        smtp_host=email_cfg["smtp_host"],
        smtp_port=email_cfg["smtp_port"],
        username=username,
        password=password,
        from_addr=email_cfg["from_addr"],
        to_addrs=to_addrs,
        use_tls=email_cfg.get("use_tls", True),
    )

    today = datetime.now().date()
    date_str = today.isoformat()
    # Determine which report file to send
    if report_path:
        report_path = Path(report_path)
        if not report_path.exists():
            logger.warning(f"Specified report not found: {report_path}")
            return
        logger.info(f"Sending custom report: {report_path.name}")
    else:
        today_str = today.strftime("%Y%m%d")
        report_path = Path(auto_dir) / f"report_{today_str}.md"

    if report_path.exists():
        subject = f"PapersCrawler Report - {date_str}"
        report_title = f"PapersCrawler 文献追踪报告 — {date_str}"
        attachments = [str(report_path)]
        # 从报告文件中统计论文数量（## 标题即为论文条目）
        report_text = report_path.read_text(encoding="utf-8")
        paper_count = str(len(re.findall(r'(?m)^## (?!目录)[^#]', report_text)))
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

    body = _render_email_template(
        CFG.EMAIL_TEMPLATE_NAME,
        report_title=report_title,
        paper_msg=paper_msg,
        attachment_section=attachment_section,
        **_template_sections(db),
    )
    try:
        sender.send(subject, body, body_type="html", attachments=attachments)
    except Exception as error:
        logger.error("Email send failed: %s", error)
        raise
    if attachments:
        logger.info("Report sent: %s", report_path.name)
    else:
        logger.info("No new papers, sent no-update notification")
    logger.info("Phase H done")
