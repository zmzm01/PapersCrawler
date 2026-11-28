"""
测试: 报告生成 (paper_report_generator.py)

覆盖范围:
  - Markdown 报告生成 (单篇、多篇、目录)
  - HTML 报告生成 (片段、完整文档)
  - LaTeX 反斜杠修复
  - Markdown 内部标题层级调整
  - 作者列表格式化
  - 空字段容错
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from processors.paper_report_generator import (
    generate_report,
    generate_html,
    _build_subdomain_labels,
    _fix_latex_backslashes_for_display,
    _adjust_headings,
    _process_results_markdown,
    _authors_str,
    _relevance_legend_md,
    _relevance_legend_html,
    _sort_papers,
)
from processors.report_snapshot import build_report_papers


# ---- 测试数据 ----

_SCOPE_DEFINITION = {
    "acceleration": {
        "description": "本方向研究高功率激光与固体/气体靶相互作用驱动离子加速。",
        "topics": ["TNSA", "RPA"],
    },
    "plasma_physics": {
        "description": "本方向研究超强激光与等离子体相互作用的基础物理。",
        "topics": ["Self-focusing", "Plasma channel"],
    },
}


def _sample_paper(**overrides):
    """返回一个完整的示例论文字典，支持字段覆盖。"""
    paper = {
        "title": "用超快光谱探测二维材料中的激子凝聚",
        "authors": ["张三", "李四", "王五"],
        "date": "2025-04-15",
        "doi": "10.1234/example.2025.001",
        "page_url": "https://journal.example.com/article/001",
        "pdf_url": "https://journal.example.com/article/001/pdf",
        "abstract": "本文利用时间分辨角分辨光电子能谱研究了单层WSe₂中的激子凝聚现象。",
        "one_sentence": "本文采用 trARPES 研究了单层 WSe₂ 中激子凝聚的动力学过程。",
        "motivation_and_goal": "激子凝聚是否在室温下存在仍存争议。",
        "key_setup_and_method": "使用 800nm 泵浦、极紫外探测的 trARPES 系统。",
        "main_results_and_physics": "## 凝聚形成时间\n泵浦后 180~220 fs 建立。\n\n## 动量分布窄化\nFWHM 缩小。",
        "take_home_message": "首次用超快 trARPES 直接观测到激子凝聚的时间动力学。",
        "matched_subdomains": [],
        "journal": "Nature Physics",
        "publisher": "Nature",
        "discovery_source": "rss",
    }
    paper.update(overrides)
    return paper


# ---- LaTeX 辅助函数 ----

def test_fix_latex_backslashes():
    """双反斜杠应转为单反斜杠。"""
    text = "\\\\omega = 2\\\\pi f"
    fixed = _fix_latex_backslashes_for_display(text)
    assert fixed == "\\omega = 2\\pi f"


def test_fix_latex_no_backslashes():
    """无反斜杠的文本应保持不变。"""
    text = "No special chars"
    assert _fix_latex_backslashes_for_display(text) == text


# ---- 标题调整 ----

def test_adjust_headings_base_level_4():
    """内部 # 标题应调整为 ####。"""
    md = "# Results\n## Detail\nText"
    result = _adjust_headings(md, base_level=4)
    assert "#### Results" in result
    assert "##### Detail" in result


def test_adjust_headings_no_headings():
    """无标题文本原样返回。"""
    text = "Plain text without any headings"
    assert _adjust_headings(text, 4) == text


def test_adjust_headings_already_deeper():
    """已经是深层级标题不需要调整。"""
    text = "##### Very deep"
    result = _adjust_headings(text, base_level=4)
    assert result == text  # 不需要动


# ---- 结果处理 ----

def test_process_results_markdown():
    """验证 main_results 字段的完整处理流程。"""
    text = "## Result 1\nKey finding with $E=mc^2$"
    processed = _process_results_markdown(text, base_heading_level=4)
    # 应有换行处理
    assert "Result 1" in processed
    # 公式反斜杠应修复
    assert "E=mc^2" in processed


def test_process_results_markdown_literal_newline():
    r"""验证字面量 \n（反斜杠+n）被转换为真实换行，内部标题能被重定级。

    复现 20260713 报告第 1 篇论文 main_results_and_physics 字段的缺陷：
    LLM 在 JSON 中输出 \\n（双反斜杠+n），json.loads 解码后变成字面量 \n
    （反斜杠+n 两个字符），而非真实换行。导致整段文本仍是一行，内部的
    ## 标题不在行首，_adjust_headings 的 ^#{1,6} 正则无法匹配。
    """
    # 字面量 \n（反斜杠+n 两个字符），不是真实换行
    text = "## 主要结果\\n## 细节"
    processed = _process_results_markdown(text, base_heading_level=4)
    # 字面量 \n 应被转换为真实换行，标题应被重定级到 ####
    assert "#### 主要结果" in processed
    assert "#### 细节" in processed
    # 不应残留字面量 \n
    assert "\\n" not in processed


def test_convert_literal_newlines_preserves_latex():
    r"""验证 \n 后跟字母时不被转换，保护 LaTeX 命令如 \nabla、\neq、\nu。"""
    from processors.paper_report_generator import _convert_literal_newlines
    # \nabla \neq \nu 应原样保留（\n 后跟字母）
    assert _convert_literal_newlines(r"\nabla \neq \nu") == r"\nabla \neq \nu"
    # \n 后跟字母 b 不应转换
    assert _convert_literal_newlines("a\\nb") == "a\\nb"
    # \n 后跟空格/标点/行尾应转换为真实换行
    assert _convert_literal_newlines("a\\n b") == "a\n b"
    assert _convert_literal_newlines("a\\n") == "a\n"
    assert _convert_literal_newlines("a\\n, b") == "a\n, b"


# ---- 作者格式化 ----

def test_authors_str():
    """作者列表正确格式化。"""
    assert _authors_str(["Alice", "Bob"]) == "Alice, Bob"
    assert _authors_str([]) == ""
    assert _authors_str(["Single"]) == "Single"


# ---- Markdown 报告 ----

def test_generate_markdown_single_paper():
    """生成单篇 Markdown 报告。"""
    paper = _sample_paper()
    md = generate_report(paper, format="markdown")

    assert "超快光谱" in md
    assert "张三" in md
    assert "2025-04-15" in md
    assert "10.1234/example.2025.001" in md
    assert "### 研究动机与目标" in md
    assert "### 关键方法与设置" in md
    assert "### 主要结果与物理内涵" in md
    assert "### 要点总结" in md


def test_generate_markdown_multiple_papers():
    """生成多篇 Markdown 报告。"""
    papers = [_sample_paper(), _sample_paper()]
    papers[1]["title"] = "第二篇论文"
    md = generate_report(papers, format="markdown", toc=True)

    assert "# 文献报告" in md
    assert "## 目录" in md
    assert "超快光谱" in md
    assert "第二篇论文" in md


def test_markdown_header_blocks_and_title_are_separated():
    """速览、标题和篇末辅助区均有独立的 Markdown 段落。"""
    papers = [
        _sample_paper(title="Core paper", relevance_category="A"),
        _sample_paper(title="Watch paper", relevance_category="B",
                      doi="10.1234/watch"),
    ]

    md = generate_report(papers, format="markdown", toc=True)

    assert "\n\n> **相关性等级说明**" in md
    assert "a>" not in md
    assert "\n\n**扩展推荐（B，1 篇）**\n\n" in md
    assert md.startswith("# 文献报告\n\n**本期速览**")


def test_generate_markdown_empty_fields():
    """空字段不应导致错误。"""
    paper = {
        "title": "Test",
        "authors": [],
        "date": "",
        "doi": "",
        "page_url": "",
        "pdf_url": "",
        "one_sentence": "",
        "motivation_and_goal": "",
        "key_setup_and_method": "",
        "main_results_and_physics": "",
        "take_home_message": "",
    }
    md = generate_report(paper, format="markdown")
    assert "Test" in md
    # 空日期在报告中显示为空或空格，不是 "未知"


# ---- HTML 报告 ----

def test_generate_html_single_paper():
    """生成单篇 HTML 报告。"""
    paper = _sample_paper()
    html = generate_report(paper, format="html")

    assert "<!DOCTYPE html>" in html
    assert "超快光谱" in html
    assert "张三" in html


def test_generate_html_fragment():
    """生成 HTML 片段（非完整文档）。"""
    paper = _sample_paper()
    html = generate_html([paper], full_document=False)

    assert "<!DOCTYPE html>" not in html
    assert "<section>" in html
    assert "超快光谱" in html


# ---- 子领域标签映射 ----

_SCOPE_DEF_FOR_LABELS = {
    "acceleration": {
        "description": "本方向研究高功率激光与固体/气体靶相互作用驱动离子和质子加速。",
    },
    "plasma_physics": {
        "description": "本方向研究超强激光与等离子体相互作用的基础物理与诊断技术。",
    },
    "beam_applications": {
        "description": "本方向关注激光加速束流的诊断、探测和应用。",
    },
    "advanced_technology": {
        "description": "本方向研究高梯度束流传输与操控技术、等离子体光学元件以及AI。",
    },
}


def test_build_subdomain_labels_known():
    """已知子领域应返回正确的中文短标签。"""
    labels = _build_subdomain_labels(_SCOPE_DEF_FOR_LABELS)
    assert labels.get("acceleration") == "加速与后加速"
    assert labels.get("plasma_physics") == "等离子体物理与诊断"
    assert labels.get("beam_applications") == "束流诊断与辐照"
    assert labels.get("advanced_technology") == "束流传输与等离子体光学"


def test_build_subdomain_labels_empty():
    """空 scope_definition 返回空字典。"""
    assert _build_subdomain_labels({}) == {}


def test_build_subdomain_labels_fallback_key():
    """无法识别的描述应返回原始 key 作为标签。"""
    labels = _build_subdomain_labels({"custom": {"description": "一些自定义研究内容"}})
    assert labels.get("custom") == "custom"


# ---- 元数据新顺序 + 字段删除（2026-07-25）----

def test_report_displays_dynamic_subdomain_metadata():
    """报告使用配置生成的中文标签恢复显示相关方向。"""
    papers = [
        _sample_paper(matched_subdomains=["acceleration", "plasma_physics"],
                      title="Paper A"),
    ]
    md = generate_report(papers, format="markdown", toc=True,
                         scope_definition=_SCOPE_DEF_FOR_LABELS)
    assert "**相关方向**" in md
    assert "加速与后加速" in md
    assert "等离子体物理与诊断" in md


def test_report_abstract_fallback_omits_empty_technical_sections():
    """摘要降级论文不得伪装成已有完整技术总结。"""
    paper = _sample_paper(
        relevance_category="B",
        relevance_basis="abstract_fallback",
        has_full_summary=False,
        matched_subdomains=["acceleration"],
    )
    md = generate_report(
        [paper], format="markdown", scope_definition=_SCOPE_DEF_FOR_LABELS,
    )
    assert "仅标题和摘要（正文不可用）" in md
    assert "**原文摘要**:" in md
    assert "### 研究动机与目标" not in md
    assert "### 主要结果与物理内涵" not in md


def test_decision_summary_does_not_add_paper_heading():
    """决策摘要不得增加会被 WebUI 误计为论文的二级标题。"""
    md = generate_report(
        [_sample_paper(relevance_category="A")], format="markdown",
    )
    assert "**本期速览**" in md
    assert "## 本期速览" not in md


def test_adjacent_observation_overview_includes_available_summary():
    """C 类速览展示一句话结论，篇末保留判断理由。"""
    reason = "该论文属于邻近领域，但与核心方向距离较远。"
    paper = _sample_paper(
        title="Adjacent observation",
        relevance_category="C",
        relevance_basis="fulltext",
        relevance_reason=reason,
    )

    markdown = generate_report([paper], format="markdown")
    markdown_header = markdown.split("## Adjacent observation", 1)[0]
    assert reason not in markdown_header
    assert markdown.count(reason) == 1
    assert "**Adjacent observation** · " in markdown_header
    assert paper["one_sentence"] in markdown_header

    html = generate_report([paper], format="html", full_html=False)
    html_header = html.split("<h2>Adjacent observation</h2>", 1)[0]
    assert reason not in html_header
    assert html.count(reason) == 1
    assert "<strong>Adjacent observation</strong> · " in html_header
    assert paper["one_sentence"] in html_header


def test_report_no_publisher_no_pdf_in_metadata():
    """删除「出版社」与「PDF」字段（2026-07-25 调整后只剩 期刊）。"""
    md = generate_report([_sample_paper()], format="markdown", toc=False)
    assert "**出版社**" not in md
    assert "**PDF**" not in md
    html = generate_report([_sample_paper()], format="html", full_html=True)
    assert "<strong>出版社:</strong>" not in html
    assert "<strong>PDF:</strong>" not in html


def test_report_metadata_new_order():
    """Bibliographic metadata precedes the summary; relevance follows it."""
    paper = _sample_paper(relevance_category="A", relevance_reason="直接相关")
    report = generate_report([paper], format="markdown").split(
        f'## {paper["title"]}', 1,
    )[1]
    markers = ["期刊", "作者", "日期", "DOI", "页面", "一句话"]
    positions = [report.index(f"**{label}**:") for label in markers]
    positions += [report.index("详细解读"), report.index("原文摘要")]
    positions += [report.index("**相关性等级**:"), report.index("**判断理由**:")]
    assert positions == sorted(positions)


def test_report_html_metadata_new_order():
    """The standalone HTML uses the same sequence and closed relevance details."""
    paper = _sample_paper(relevance_category="A", relevance_reason="直接相关")
    report = generate_report([paper], format="html", full_html=False).split(
        f'<h2>{paper["title"]}</h2>', 1,
    )[1]
    markers = ["期刊", "作者", "日期", "DOI", "页面", "一句话"]
    positions = [report.index(f"<strong>{label}:</strong>") for label in markers]
    positions += [report.index("详细解读"), report.index("原文摘要")]
    positions += [report.index('class="paper-relevance"'), report.index("判断理由")]
    assert positions == sorted(positions)
    assert '<details class="paper-relevance">' in report


def test_adaptive_report_renders_highlights_details_and_fallback_in_order():
    """New C summaries, failed C fallback and legacy content can share a report."""
    papers = [
        _sample_paper(title="旧版 A", relevance_category="A"),
        _sample_paper(title="新版 C", relevance_category="C", doi="10.12/new",
                      relevance_reason="辅助判断", summary={
                          "schema_version": 4,
                          "one_sentence": "新增核心发现",
                          "highlights": [{"title": "测量证据", "text": r"对照为 \(x^2\)"}],
                          "detail_sections": [{"title": "误差来源", "text": "统计模型"}],
                      }),
        _sample_paper(title="摘要 C", relevance_category="C", doi="10.12/abstract",
                      has_full_summary=False, abstract="Publisher abstract",
                      one_sentence="过期总结"),
        _sample_paper(title="空摘要 C", relevance_category="C", doi="10.12/empty",
                      has_full_summary=False, abstract=""),
    ]
    for output_format in ("markdown", "html"):
        report = generate_report(papers, format=output_format)
        paper_start = "## 新版 C" if output_format == "markdown" else "<h2>新版 C</h2>"
        article = report.split(paper_start, 1)[1]
        markers = ["新增核心发现", "测量证据", "详细解读", "误差来源", "辅助判断"]
        assert [article.index(marker) for marker in markers] == sorted(
            article.index(marker) for marker in markers
        )
        assert r"\(x^2\)" in article
        assert "Publisher abstract" in report and "暂无可用摘要" in report
        assert "过期总结" not in report
        assert "研究动机与目标" in report


def test_report_hides_internal_summary_metadata_and_flattens_limitations():
    """Human reports omit type/basis labels and keep limitations single-level."""
    paper = _sample_paper(
        key_setup_and_method={
            "study_type": "mixed",
            "method": "实验与模拟相结合",
            "setup_and_parameters": "参数见正文",
            "analysis_or_model": "贝叶斯反演",
            "key_equations": "未提供",
        },
        limitations=[{
            "key": "scope",
            "limitation": "样本范围有限",
            "impact": "外推性受到限制",
            "basis": "explicit",
        }],
    )

    markdown = generate_report([paper], format="markdown", toc=False)
    html = generate_report([paper], format="html", full_html=False)

    assert "**研究类型**" not in markdown
    assert "**依据**" not in markdown
    assert "- **影响**" not in markdown
    assert "；影响：外推性受到限制" in markdown
    assert "研究类型" not in html
    assert "依据:" not in html
    assert "<ul><li><strong>影响" not in html


def test_report_normalizes_punctuation_between_limitation_and_impact():
    """A sentence-ending limitation does not duplicate the impact separator."""
    paper = _sample_paper(
        limitations=[{
            "key": "scope",
            "limitation": "样本范围有限。",
            "impact": "外推性受到限制。",
            "basis": "explicit",
        }],
    )

    markdown = generate_report([paper], format="markdown", toc=False)
    html = generate_report([paper], format="html", full_html=False)

    assert "样本范围有限；影响：外推性受到限制。" in markdown
    assert "样本范围有限；影响：外推性受到限制。" in html
    assert "。；影响" not in markdown
    assert "。；影响" not in html


def test_report_omits_placeholder_fields_and_empty_sections():
    """Human reports show only summary fields that contain real content."""
    paper = _sample_paper(
        one_sentence="未提供",
        motivation_and_goal={
            "background": "未提供",
            "research_gap": "暂无",
            "objective": "验证诊断方法",
        },
        key_setup_and_method={
            "study_type": "experiment",
            "method": "未提供",
            "setup_and_parameters": "无",
            "analysis_or_model": "未提供",
            "key_equations": "未提供",
        },
        main_results_and_physics=[{
            "key": "result_1",
            "title": "测量结果",
            "finding": "获得稳定信号",
            "evidence": "未提供",
            "physical_interpretation": "暂无",
        }],
        limitations=[],
        take_home_message={
            "contribution": "未提供",
            "implication": "无",
        },
    )

    markdown = generate_report([paper], format="markdown", toc=False)
    html = generate_report([paper], format="html", full_html=False)

    for report in (markdown, html):
        assert "未提供" not in report
        assert "暂无" not in report
    assert "**本文目标**: 验证诊断方法" in markdown
    assert "### 关键方法与设置" not in markdown
    assert "### 局限性" not in markdown
    assert "### 要点总结" not in markdown
    assert "<h3>关键方法与设置</h3>" not in html


def test_report_later_sections_unchanged():
    """H3 子节（研究动机/方法/结果/要点）顺序与文本保持不变。"""
    md = generate_report([_sample_paper()], format="markdown", toc=False)
    sections = ["### 研究动机与目标", "### 关键方法与设置",
                "### 主要结果与物理内涵", "### 要点总结"]
    indices = [md.find(s) for s in sections]
    assert all(i > 0 for i in indices), f"子节缺失: {dict(zip(sections, indices, strict=True))}"
    assert indices == sorted(indices), f"子节顺序错乱: {dict(zip(sections, indices, strict=True))}"


# ---- 排序（2026-07-25 起：相关性等级 A 先 → 同级日期倒序）----

def test_sort_papers_by_relevance_then_date_desc():
    """_sort_papers 应把 A 排在 B 前；同级内日期倒序（最新在前）。"""
    papers = [
        _sample_paper(title="B-old", relevance_category="B", date="2025-01-01"),
        _sample_paper(title="A-new", relevance_category="A", date="2025-06-15"),
        _sample_paper(title="A-old", relevance_category="A", date="2025-03-10"),
        _sample_paper(title="B-new", relevance_category="B", date="2025-12-01"),
    ]
    _sort_papers(papers)
    titles = [p["title"] for p in papers]
    # A 组（2 篇）应在 B 组（2 篇）之前；A 内日期倒序；B 内日期倒序
    assert titles == ["A-new", "A-old", "B-new", "B-old"], f"实际顺序: {titles}"


def test_sort_papers_unknown_category_goes_last():
    """未知 category（如空字符串或 'X'）排到末尾，不影响其他论文。"""
    papers = [
        _sample_paper(title="X", relevance_category="X", date="2025-06-15"),
        _sample_paper(title="A", relevance_category="A", date="2025-01-01"),
        _sample_paper(title="empty", relevance_category="", date="2025-12-01"),
    ]
    _sort_papers(papers)
    titles = [p["title"] for p in papers]
    # A 应在前，未知排后；空字符串视为未知
    assert titles[0] == "A", f"A 应在首位，实际 {titles}"
    # 未知组内维持 date 倒序
    assert titles[1] in ("X", "empty") and titles[2] in ("X", "empty"), titles


def test_sort_papers_empty_date_goes_last_in_category():
    """同 category 内空日期排到该 category 末尾。"""
    papers = [
        _sample_paper(title="A-no-date", relevance_category="A", date=""),
        _sample_paper(title="A-old", relevance_category="A", date="2025-01-01"),
        _sample_paper(title="A-new", relevance_category="A", date="2025-06-15"),
    ]
    _sort_papers(papers)
    titles = [p["title"] for p in papers]
    assert titles == ["A-new", "A-old", "A-no-date"], f"实际: {titles}"


def test_report_uses_relevance_first_sort():
    """端到端：传入乱序 papers，generate_report 内部排序后再渲染。"""
    papers = [
        _sample_paper(title="B-paper", relevance_category="B", date="2025-12-01"),
        _sample_paper(title="A-paper", relevance_category="A", date="2025-06-15"),
    ]
    md = generate_report(papers, format="markdown", toc=False)
    a_idx = md.find("## A-paper")
    b_idx = md.find("## B-paper")
    assert a_idx < b_idx, f"A 论文应在 B 前：A={a_idx} B={b_idx}"


def test_report_snapshot_uses_manual_relevance_override():
    """Report snapshots expose the effective category and human rationale."""
    paper = {
        "llm_summary_result": "{}",
        "authors_json": "[]",
        "llm_relevance_subfields": "[]",
        "title": "Manually promoted paper",
        "paperdate_crossref": "2026-08-30",
        "paperdate_page": "",
        "paperdate_rss": "",
        "doi": "10.1234/manual",
        "journal": "Journal",
        "publisher": "Publisher",
        "llm_relevance_category": "C",
        "effective_relevance_category": "A",
        "manual_relevance_decision": "A",
        "manual_relevance_notes": "正文明确属于核心方向",
        "llm_relevance_reason": "LLM 原始理由",
        "llm_relevance_basis": "fulltext",
        "page_url": "",
        "pdf_url": "",
        "abstract": "",
        "llm_summary_status": "success",
    }

    snapshot = build_report_papers([paper])[0]
    assert snapshot["relevance_category"] == "A"
    assert snapshot["relevance_reason"] == "正文明确属于核心方向"


def test_report_snapshot_recovers_formula_gap_from_fulltext(tmp_path, monkeypatch):
    """Formula-damaged publisher abstracts fall back to MinerU Abstract text."""
    from processors import report_snapshot

    output_dir = tmp_path / "mineru_output" / "paper"
    output_dir.mkdir(parents=True)
    (output_dir / "full.md").write_text(
        "# Title\n\n# Abstract\nIntensity is above $10^{18}\\,\\mathrm{W/cm^2}$.\n\n"
        "# Introduction\nBody.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(report_snapshot, "DATA_DIR", tmp_path)
    paper = {
        "llm_summary_result": "{}", "authors_json": "[]",
        "llm_relevance_subfields": "[]", "title": "Formula paper",
        "paperdate_crossref": "2026-09-10", "paperdate_page": "",
        "paperdate_rss": "", "doi": "10.1234/formula", "journal": "Journal",
        "publisher": "Publisher", "llm_relevance_category": "A",
        "effective_relevance_category": "A", "manual_relevance_decision": "",
        "manual_relevance_notes": "", "llm_relevance_reason": "Relevant",
        "llm_relevance_basis": "fulltext", "page_url": "", "pdf_url": "",
        "abstract": "Intensity is above approximately .",
        "llm_summary_status": "success", "mineru_output_dir": "mineru_output/paper",
    }

    snapshot = build_report_papers([paper])[0]

    assert snapshot["abstract"] == r"Intensity is above \(10^{18}\,\mathrm{W/cm^2}\)."


def test_report_snapshot_recovers_unheaded_fulltext_abstract(tmp_path, monkeypatch):
    """APS-like PDFs may put the abstract before the first numbered heading."""
    from processors import report_snapshot

    output_dir = tmp_path / "mineru_output" / "paper"
    output_dir.mkdir(parents=True)
    (output_dir / "full.md").write_text(
        "# Paper title\n\nAuthors\n\nLaser intensity is above $10^{18}$ and changes the result.\n\n"
        "## I. INTRODUCTION\nBody.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(report_snapshot, "DATA_DIR", tmp_path)
    paper = {
        "llm_summary_result": "{}", "authors_json": "[]",
        "llm_relevance_subfields": "[]", "title": "Formula paper",
        "paperdate_crossref": "2026-09-10", "paperdate_page": "",
        "paperdate_rss": "", "doi": "10.1234/formula", "journal": "Journal",
        "publisher": "Publisher", "llm_relevance_category": "A",
        "effective_relevance_category": "A", "manual_relevance_decision": "",
        "manual_relevance_notes": "", "llm_relevance_reason": "Relevant",
        "llm_relevance_basis": "fulltext", "page_url": "", "pdf_url": "",
        "abstract": "Laser intensity is above . and changes the result.",
        "llm_summary_status": "success", "mineru_output_dir": "mineru_output/paper",
    }

    assert build_report_papers([paper])[0]["abstract"] == (
        r"Laser intensity is above \(10^{18}\) and changes the result."
    )


# ---- 相关性元信息 ----

def test_report_shows_relevance_category_and_reason():
    """传入 relevance_category / relevance_reason 时，元信息行应同时出现。"""
    papers = [
        _sample_paper(
            relevance_category="A",
            relevance_reason="本文研究 LWFA 电子注入机制，与本组方向核心相关。",
        ),
    ]
    md = generate_report(papers, format="markdown", toc=True)
    assert "**相关性等级**: A" in md
    assert "**判断理由**: 本文研究 LWFA 电子注入机制" in md
    # LLM 文本中可能的 LaTeX 应被保留为反斜杠形式（_fix_latex_backslashes）
    papers_latex = [
        _sample_paper(
            relevance_category="B",
            relevance_reason="使用 \\nabla B 约束输运，与束流诊断间接相关。",
        ),
    ]
    md_latex = generate_report(papers_latex, format="markdown", toc=True)
    assert "**相关性等级**: B" in md_latex
    assert "\\nabla B" in md_latex  # 反斜杠未被错误吞掉


def test_report_missing_relevance_fields_omits_lines():
    """未提供 relevance_category / relevance_reason 时论文块不应出现对应元信息行。

    注意：报告头部图例也包含「相关性等级」一词（作为术语），因此本断言针对论文
    块内 meta info 的冒号格式 `**相关性等级**:` / `**判断理由**:`。
    """
    md = generate_report([_sample_paper()], format="markdown", toc=True)
    # 论文块 meta info（冒号格式）不应出现
    assert "**相关性等级**:" not in md
    assert "**判断理由**:" not in md
    # 报告头部图例（说明术语）仍应存在
    assert "**相关性等级说明**" in md


def test_html_shows_relevance_category_and_reason():
    """HTML 报告也应同时渲染 相关性等级 / 判断理由。"""
    papers = [
        _sample_paper(
            relevance_category="A",
            relevance_reason="& <b>核心</b>相关 <script>alert(1)</script>",
        ),
    ]
    html = generate_html(papers, full_document=False)
    assert "<strong>相关性等级:</strong> A" in html
    assert "<strong>判断理由:</strong>" in html
    # XSS 防护：reason 中的 HTML 标签必须被转义
    assert "&lt;b&gt;核心&lt;/b&gt;" in html
    assert "<script>alert(1)</script>" not in html


# ---- 报告头部图例 ----

def test_relevance_legend_md_contains_all_levels():
    """Markdown 图例应包含 A/B/C/D 四级完整定义（2026-07-25 起不再标注来源）。"""
    md = _relevance_legend_md()
    for level, short, _ in [
        ("A", "直接相关", ""),
        ("B", "间接相关", ""),
        ("C", "同领域但距离远", ""),
        ("D", "不相关", ""),
    ]:
        assert f"> - **{level}**（{short}）" in md, f"missing level {level}"
    # 必须以 > blockquote 形式呈现
    assert md.startswith("> ")
    # 2026-07-25 起不再标注来源路径
    assert "relevance.yaml" not in md
    assert "Phase E LLM Prompt" not in md


def test_relevance_legend_html_contains_all_levels():
    """HTML 图例应包含 A/B/C/D 四级完整定义（2026-07-25 起不再标注来源）。"""
    html = _relevance_legend_html()
    assert "<blockquote" in html
    for level, short, _ in [
        ("A", "直接相关", ""),
        ("B", "间接相关", ""),
        ("C", "同领域但距离远", ""),
        ("D", "不相关", ""),
    ]:
        assert f"<strong>{level}</strong>（{short}）" in html
    assert "relevance.yaml" not in html
    assert "Phase E LLM Prompt" not in html


# ---- 报告排序说明（2026-07-25 起，最顶端）----

def test_report_sort_note_follows_papers_in_markdown():
    """篇末的排序说明位于分类图例之前。"""
    md = generate_report([_sample_paper()], format="markdown", toc=False)
    sort_idx = md.find("> **报告排序**")
    legend_idx = md.find("> **相关性等级说明**")
    disclaimers_idx = md.find("> **其他说明**")
    paper_idx = md.find("## ")
    assert 0 <= paper_idx < sort_idx < legend_idx < disclaimers_idx, \
        f"顺序错乱: 排序={sort_idx} 图例={legend_idx} 说明={disclaimers_idx} 首篇={paper_idx}"


def test_report_disclaimers_explain_adjacent_observation_policy():
    """The supplementary notes describe adjacent observations and fallback."""
    for output_format in ("markdown", "html"):
        report = generate_report([_sample_paper()], format=output_format)
        assert "C 类作为邻近观察" in report
        assert "全文总结缺失时展示原文摘要" in report
        assert "筛选 prompt 调整" in report
        assert "RSS 历史回溯" in report


def test_report_sort_note_follows_papers_in_html():
    """HTML 报告在篇末折叠显示排序、分类图例和说明。"""
    html = generate_report([_sample_paper()], format="html", full_html=True)
    # 用 blockquote 标签的完整 class 属性匹配，避免与 CSS 规则中的
    # ``blockquote.sort-note { ... }`` 子串混淆。
    sort_idx = html.find('<blockquote class="sort-note">')
    legend_idx = html.find('<blockquote class="relevance-legend">')
    disclaimers_idx = html.find('<blockquote class="disclaimers">')
    section_idx = html.find("<section>")
    assert 0 <= section_idx < sort_idx < legend_idx < disclaimers_idx, \
        f"HTML 顺序错乱: 排序={sort_idx} 图例={legend_idx} 说明={disclaimers_idx} 首篇={section_idx}"


def test_markdown_report_includes_legend_at_end():
    """相关性等级图例位于论文之后。"""
    papers = [_sample_paper(title="Paper A"), _sample_paper(title="Paper B", doi="10.1234/b")]
    md = generate_report(papers, format="markdown", toc=True)
    legend_idx = md.find("> **相关性等级说明**")
    title_idx = md.find("# 文献报告")
    paper_idx = md.find("## Paper A")
    assert 0 <= title_idx < paper_idx < legend_idx, \
        "legend must follow the report title and papers"


def test_markdown_single_paper_report_includes_legend():
    """单篇 Markdown 报告也包含图例。"""
    md = generate_report(_sample_paper(title="Solo"), format="markdown", toc=False)
    assert "> **相关性等级说明**" in md
    assert "直接研究课题组核心方向" in md


def test_html_report_includes_legend_at_end():
    """HTML 报告在论文之后展示图例。"""
    papers = [_sample_paper(title="Paper A"), _sample_paper(title="Paper B", doi="10.1234/b")]
    html = generate_report(papers, format="html", full_html=True)
    legend_idx = html.find("相关性等级说明")
    section_idx = html.find("<section>")
    assert 0 <= section_idx < legend_idx, "legend must follow the paper sections"
    # blockquote 标签存在
    assert 'class="relevance-legend"' in html


def test_html_legend_fragment_includes_legend():
    """非完整 HTML 片段（full_document=False）也应包含图例。"""
    html = generate_html([_sample_paper()], full_document=False)
    assert "<blockquote" in html
    assert "相关性等级说明" in html


# ---- 异常 ----

def test_generate_report_invalid_format():
    """不支持的格式应抛出 ValueError。"""
    import pytest
    with pytest.raises(ValueError):
        generate_report([_sample_paper()], format="docx")


# ---- 模板外置 ----

def test_template_files_exist():
    """12 个外置模板文件必须全部存在（Markdown/HTML 各 5 个 + style.css + explained.html）。"""
    from config import REPORT_TEMPLATE_DIR
    expected = [
        "markdown/legend.md.j2",
        "markdown/paper.md.j2",
        "markdown/document.md.j2",
        "markdown/sort_note.md.j2",
        "markdown/disclaimers.md.j2",
        "html/legend.html.j2",
        "html/paper.html.j2",
        "html/document.html.j2",
        "html/sort_note.html.j2",
        "html/disclaimers.html.j2",
        "html/explained.html.j2",
        "html/style.css",
    ]
    for rel in expected:
        path = REPORT_TEMPLATE_DIR / rel
        assert path.exists(), f"missing template file: {rel}"
        assert path.stat().st_size > 0, f"empty template file: {rel}"


def test_template_env_loads_all_templates():
    """Jinja2 Environment 加载器应能成功加载全部 .j2 模板。"""
    from processors.paper_report_generator import _get_template_env
    env = _get_template_env()
    for name in [
        "markdown/legend.md.j2",
        "markdown/paper.md.j2",
        "markdown/document.md.j2",
        "markdown/sort_note.md.j2",
        "markdown/disclaimers.md.j2",
        "html/legend.html.j2",
        "html/paper.html.j2",
        "html/document.html.j2",
        "html/sort_note.html.j2",
        "html/disclaimers.html.j2",
        "html/explained.html.j2",
    ]:
        tpl = env.get_template(name)
        assert tpl is not None


def test_template_legend_contains_all_levels():
    """legend 模板应包含 A/B/C/D 四级完整定义（2026-07-25 起不再标注来源）。"""
    from processors.paper_report_generator import _get_template_env
    env = _get_template_env()
    tpl = env.get_template("markdown/legend.md.j2")
    rendered = tpl.module.legend()
    for level, short in [
        ("A", "直接相关"),
        ("B", "间接相关"),
        ("C", "同领域但距离远"),
        ("D", "不相关"),
    ]:
        assert f"**{level}**（{short}）" in rendered
    # 2026-07-25 起不再标注来源路径
    assert "relevance.yaml" not in rendered
    assert "Phase E LLM Prompt" not in rendered


def test_html_style_css_loaded_into_document():
    """HTML 完整文档的 <style> 块应包含 style.css 内的 body 选择器（证明 CSS 真的被加载）。"""
    from processors.paper_report_generator import _load_style_css
    css = _load_style_css()
    assert "body" in css
    assert "blockquote" in css  # 含图例样式
    # 实际嵌入到完整 HTML 后 <style> 标签内
    html = generate_report([_sample_paper()], format="html", full_html=True)
    assert "<style>" in html
    assert "blockquote.relevance-legend" in html
