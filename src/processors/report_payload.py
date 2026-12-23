"""Build formatted template data from paper records and structured summaries."""

import re

from processors.report_formatting import (
    _authors_str,
    _has_displayable_summary_text,
    _html_escape,
    _process_results_markdown,
    _process_text_for_html,
    _process_text_for_markdown,
    _safe_url,
)
from processors.summary_schema import (
    normalize_summary, summary_for_report, summary_section_labels,
)


# ======================================================================
# 子领域标签映射
# ======================================================================

# 子领域 key → 中文短标签的固定映射。
#
# 早期实现基于 description 子串匹配（如 "控制"/"AI"/"束流" 等）生成标签，
# 但 description 文本会同时包含多个方向的关键词（例如 plasma_physics 的描述
# 中含有"控制"二字），导致贪婪子串匹配把 plasma_physics 误判为
# "加速器控制与AI"。改为直接按 key 查表，避免歧义。
# 新增子领域时在此处补充一行即可。
_SUBDOMAIN_LABEL_MAP: dict[str, str] = {
    "acceleration": "加速与后加速",
    "plasma_physics": "等离子体物理与诊断",
    "beam_applications": "束流诊断与辐照",
    "advanced_technology": "束流传输与等离子体光学",
    "laser_wakefield_acceleration": "尾场加速",
}


def _build_subdomain_labels(scope_definition: dict) -> dict[str, str]:
    """从 scope_definition 生成子领域中文短标签。

    通过固定的 ``_SUBDOMAIN_LABEL_MAP`` 按 subdomain key 查表得到中文短标签，
    用于在报告元数据中显示。未在映射表中的 key 回退为 key 本身。

    Parameters
    ----------
    scope_definition : dict
        子领域定义字典（来自 ``configs/keywords.yaml`` 的 ``scope_definition``）。

    Returns
    -------
    dict
        ``{subdomain_key: short_label}`` 映射。
    """
    labels = {}
    for key, section in scope_definition.items():
        labels[key] = (
            section.get("display_name")
            or _SUBDOMAIN_LABEL_MAP.get(key, key)
        )
    return labels


def _trim_clause_boundary_punctuation(text: str) -> str:
    """Remove punctuation that would duplicate a following field separator."""
    return re.sub(r"[\s。；;：:,，.!！？?]+$", "", text)


def _structured_section_markdown(value, section_name: str) -> str:
    """Render a canonical summary section without nested Markdown headings."""
    section = normalize_summary({section_name: value})[section_name]
    labels = summary_section_labels(section_name)
    if section_name == "main_results_and_physics":
        lines = []
        for index, item in enumerate(section, start=1):
            displayable_details = [
                (key, label)
                for key, label in (
                    ("finding", "发现"),
                    ("evidence", "证据"),
                    ("physical_interpretation", "物理内涵"),
                )
                if _has_displayable_summary_text(item.get(key))
            ]
            if not displayable_details:
                continue
            title = item.get("title", "")
            title_text = (
                _process_text_for_markdown(title)
                if _has_displayable_summary_text(title)
                else f"结果 {index}"
            )
            lines.append(
                f"- **结果 {index}：{title_text}**"
            )
            for key, label in displayable_details:
                lines.append(
                    f"  - **{label}**: "
                    f"{_process_text_for_markdown(item[key])}"
                )
        return "\n".join(lines)

    if section_name == "limitations":
        lines = []
        for index, item in enumerate(section, start=1):
            limitation = item["limitation"]
            if not _has_displayable_summary_text(limitation):
                continue
            limitation_text = _process_text_for_markdown(limitation)
            impact = item.get("impact", "")
            if _has_displayable_summary_text(impact):
                limitation_text = _trim_clause_boundary_punctuation(
                    limitation_text
                )
            line = (
                f"- **局限 {index}**: "
                f"{limitation_text}"
            )
            if _has_displayable_summary_text(impact):
                line += f"；影响：{_process_text_for_markdown(impact)}"
            lines.append(line)
        return "\n".join(lines)

    return "\n".join(
        f"- **{label}**: {_process_text_for_markdown(section[key])}"
        for key, label in labels.items()
        if _has_displayable_summary_text(section.get(key))
    )


def _structured_section_html(value, section_name: str) -> str:
    """Render a canonical summary section as safe nested HTML lists."""
    section = normalize_summary({section_name: value})[section_name]
    labels = summary_section_labels(section_name)
    if section_name == "main_results_and_physics":
        items = []
        for index, item in enumerate(section, start=1):
            displayable_details = [
                (key, label)
                for key, label in (
                    ("finding", "发现"),
                    ("evidence", "证据"),
                    ("physical_interpretation", "物理内涵"),
                )
                if _has_displayable_summary_text(item.get(key))
            ]
            if not displayable_details:
                continue
            details = "".join(
                f"<li><strong>{label}:</strong> "
                f"{_process_text_for_html(item[key])}</li>"
                for key, label in displayable_details
            )
            title = item.get("title", "")
            title_text = (
                _process_text_for_html(title)
                if _has_displayable_summary_text(title)
                else f"结果 {index}"
            )
            items.append(
                f"<li><strong>结果 {index}：{title_text}</strong>"
                f"<ul>{details}</ul></li>"
            )
        return "<ul>" + "".join(items) + "</ul>" if items else ""

    if section_name == "limitations":
        items = []
        for index, item in enumerate(section, start=1):
            limitation = item["limitation"]
            if not _has_displayable_summary_text(limitation):
                continue
            limitation_text = _process_text_for_html(limitation)
            impact = item.get("impact", "")
            if _has_displayable_summary_text(impact):
                limitation_text = _trim_clause_boundary_punctuation(
                    limitation_text
                )
            text = (
                f"<strong>局限 {index}：</strong>"
                f"{limitation_text}"
            )
            if _has_displayable_summary_text(impact):
                text += (
                    f"；影响：{_process_text_for_html(impact)}"
                )
            items.append(f"<li>{text}</li>")
        return "<ul>" + "".join(items) + "</ul>" if items else ""

    items = "".join(
        f"<li><strong>{label}:</strong> "
        f"{_process_text_for_html(section[key])}</li>"
        for key, label in labels.items()
        if _has_displayable_summary_text(section.get(key))
    )
    return f"<ul>{items}</ul>" if items else ""


def _summary_payload(paper, render_text, render_section, render_detail_text=None):
    """Format the available summary for a report template."""
    summary = summary_for_report(paper)
    one_sentence = summary.get("one_sentence", "")
    render_detail_text = render_detail_text or render_text
    content = {
        "one_sentence": (
            render_text(one_sentence)
            if _has_displayable_summary_text(one_sentence) else ""
        ),
        **{
            section: render_section(summary[section], section)
            for section in (
                "motivation_and_goal", "key_setup_and_method",
                "main_results_and_physics", "limitations", "take_home_message",
            )
            if section in summary
        },
        "highlights": [
            {"title": render_text(item["title"]), "text": render_text(item["text"])}
            for item in summary.get("highlights", [])
        ],
        "detail_sections": [
            {"title": render_text(item["title"]), "text": render_detail_text(item["text"])}
            for item in summary.get("detail_sections", [])
        ],
    }
    content["has_full_summary"] = any(content.values())
    return content


def _make_paper_payload_md(paper: dict, scope_definition: dict | None = None,
                           heading_base: int = 4) -> dict:
    """为 Markdown 模板准备干净的论文字典。

    文本处理：
    - 普通字段（abstract, one_sentence）走 ``_process_text_for_markdown``。
    - LLM 总结字段（motivation, method, results, take_home, reason）
      走 ``_process_results_markdown(text, heading_base)``，
      完成 LaTeX 修复 + 字面量换行 + 内部标题重定级。

    子领域 key → 中文短标签的映射：
    - 优先使用 ``scope_definition``（来自 ``keywords.yaml``）。
    - 缺失时回退到 ``paper.get('_subdomain_labels', {})``（兼容旧调用方）。

    Parameters
    ----------
    paper : Dict
        原始论文字典。
    scope_definition : dict, optional
        子领域定义字典（``keywords.yaml`` 的 ``scope_definition`` 字段）。
    heading_base : int
        main_results_and_physics 等字段内部标题的起始级别（默认 4）。

    Returns
    -------
    Dict
        模板可直接使用的字段字典（见 templates/report/markdown/paper.md.j2）。
    """
    relevance_reason = paper.get('relevance_reason', '')

    if scope_definition is not None:
        labels = _build_subdomain_labels(scope_definition)
    else:
        labels = paper.get('_subdomain_labels', {})
    matched_subdomains_labels = [
        labels.get(k, k) for k in paper.get('matched_subdomains', [])
    ]

    return {
        'title': paper.get('title', '无标题'),
        'authors': _authors_str(paper.get('authors', [])),
        'date': paper.get('date', '') or '',
        'doi': paper.get('doi', ''),
        'journal': paper.get('journal', ''),
        'publisher': paper.get('publisher', ''),
        'relevance_category': paper.get('relevance_category', ''),
        'relevance_reason': (
            _process_results_markdown(relevance_reason, heading_base)
            if relevance_reason else ""
        ),
        'relevance_basis': {
            'fulltext': '正文终审',
            'abstract_fallback': '仅标题和摘要（正文不可用）',
            'abstract_clear_reject': '标题和摘要',
        }.get(paper.get('relevance_basis', ''), paper.get('relevance_basis', '')),
        'matched_subdomains_labels': matched_subdomains_labels,
        'page_url': paper.get('page_url', ''),
        'pdf_url': paper.get('pdf_url', ''),
        'abstract': _process_text_for_markdown(paper.get('abstract', '')),
        **_summary_payload(
            paper, _process_text_for_markdown, _structured_section_markdown,
            lambda text: _process_results_markdown(text, heading_base),
        ),
    }


def _make_paper_payload_html(paper: dict, scope_definition: dict | None = None) -> dict:
    """为 HTML 模板准备干净的论文字典。

    文本处理：所有用户可控字段走 ``_process_text_for_html``（LaTeX 修复 +
    HTML 转义 + \\n→<br>）。标题不重定级（HTML 模式不使用 Markdown 标题语法）。

    子领域标签映射逻辑同 ``_make_paper_payload_md``。

    Parameters
    ----------
    paper : Dict
        原始论文字典。
    scope_definition : dict, optional
        子领域定义字典。

    Returns
    -------
    Dict
        模板可直接使用的字段字典（见 templates/report/html/paper.html.j2）。
    """
    if scope_definition is not None:
        labels = _build_subdomain_labels(scope_definition)
    else:
        labels = paper.get('_subdomain_labels', {})
    matched_subdomains_labels = [
        labels.get(k, k) for k in paper.get('matched_subdomains', [])
    ]

    return {
        'title': _process_text_for_html(paper.get('title', '无标题')),
        'authors': _html_escape(_authors_str(paper.get('authors', []))),
        'date': _html_escape(paper.get('date', '') or ''),
        'doi': _html_escape(paper.get('doi', '')),
        'journal': _html_escape(paper.get('journal', '')),
        'publisher': _html_escape(paper.get('publisher', '')),
        'relevance_category': _html_escape(paper.get('relevance_category', '')),
        'relevance_reason': _process_text_for_html(
            paper.get('relevance_reason', '')),
        'relevance_basis': _html_escape({
            'fulltext': '正文终审',
            'abstract_fallback': '仅标题和摘要（正文不可用）',
            'abstract_clear_reject': '标题和摘要',
        }.get(paper.get('relevance_basis', ''), paper.get('relevance_basis', ''))),
        'matched_subdomains_labels': [
            _html_escape(label) for label in matched_subdomains_labels
        ],
        'page_url': _safe_url(paper.get('page_url', '')),
        'pdf_url': _safe_url(paper.get('pdf_url', '')),
        'abstract': _process_text_for_html(paper.get('abstract', '')),
        **_summary_payload(
            paper, _process_text_for_html, _structured_section_html,
        ),
    }
