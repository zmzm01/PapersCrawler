"""Render single-paper or multi-paper reports with the shared Jinja templates."""

from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from config import REPORT_TEMPLATE_DIR
from processors.report_formatting import (
    _adjust_headings as _adjust_headings,
    _authors_str as _authors_str,
    _convert_literal_newlines as _convert_literal_newlines,
    _fix_latex_backslashes_for_display as _fix_latex_backslashes_for_display,
    _process_results_markdown as _process_results_markdown,
)
from processors.report_payload import (
    _build_subdomain_labels as _build_subdomain_labels,
    _make_paper_payload_html,
    _make_paper_payload_md,
)
from processors.report_presentation import build_report_presentation

_template_env_cache: Environment | None = None


def _get_template_env() -> Environment:
    """懒加载 Jinja2 Environment（FileSystemLoader 指向 ``REPORT_TEMPLATE_DIR``）。

    设计要点：
    - **不开启 autoescape**：HTML 转义已由 ``_process_text_for_html`` 完成，
      避免 Jinja2 二次转义导致 ``&lt;`` 等实体被错误转义。
    - ``keep_trailing_newline=True``：保留模板文件末尾的换行符，避免拼接时缺行。
    - ``trim_blocks=True`` / ``lstrip_blocks=True``：消除 Jinja2 标签行对
      空行的干扰，使模板作者更易控制输出格式。
    - 单次进程内复用同一 Environment 以利用 Jinja2 的模板编译缓存。

    Returns
    -------
    Environment
    配置好的 Jinja2 Environment 实例。
    """
    global _template_env_cache
    if _template_env_cache is not None:
        return _template_env_cache
    loader = FileSystemLoader(str(REPORT_TEMPLATE_DIR))
    _template_env_cache = Environment(
        loader=loader,
        autoescape=False,
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    _template_env_cache.globals["build_report_presentation"] = build_report_presentation
    return _template_env_cache


def _load_style_css() -> str:
    """读取 ``templates/report/html/style.css`` 原始内容。

    用于内联到完整 HTML 文档的 ``<style>`` 块中。设计目标：让样式修改只
    需编辑单个 CSS 文件，不必改 Python 端。

    Returns
    -------
    str
        CSS 文本（utf-8 解码）。
    """
    css_path = Path(REPORT_TEMPLATE_DIR) / "html" / "style.css"
    return css_path.read_text(encoding="utf-8")


# ======================================================================
# 相关性等级说明（薄包装：测试直接调用，内部委托给模板宏）
# ======================================================================


def _relevance_legend_md() -> str:
    """生成报告头部的相关性等级图例（Markdown blockquote 形式）。

    实际从 ``templates/report/markdown/legend.md.j2`` 加载 ``legend()`` 宏渲染。
    保留为模块级公共函数是为了让测试和外部调用方无需感知模板细节。

    Returns
    -------
    str
        以 ``>`` 引用块开头的多行 Markdown 文本，可直接拼接到报告顶端。
    """
    env = _get_template_env()
    template = env.get_template('markdown/legend.md.j2')
    return template.module.legend(build_report_presentation())


def _relevance_legend_html() -> str:
    """生成报告头部的相关性等级图例（HTML blockquote 形式）。

    实际从 ``templates/report/html/legend.html.j2`` 加载 ``legend()`` 宏渲染。
    视觉样式由 ``templates/report/html/style.css`` 中的
    ``blockquote.relevance-legend`` 块控制。

    Returns
    -------
    str
        ``<blockquote>`` 片段，可直接拼接到 HTML 报告 body 顶端。
    """
    env = _get_template_env()
    template = env.get_template('html/legend.html.j2')
    return template.module.legend(build_report_presentation())


# ======================================================================
# 报告排序
# ======================================================================

# 相关性等级 → 排序优先级（A 最先；空值/未知排末尾）。
# 与 Phase E LLM Prompt 的 A/B/C/D 分类对应。
_RELEVANCE_RANK: dict[str, int] = {"A": 0, "B": 1, "C": 2, "D": 3}


def _sort_papers(papers: list[dict]) -> list[dict]:
    """
    按「相关性等级 → 日期倒序」对论文列表排序（就地修改，返回同一列表）。

    排序规则（2026-07-25 起）：
    1. 一级 key：``relevance_category``，A → B → C → D 顺序；
       缺字段或未知值（A/B/C/D 之外）排到末尾，不影响其他论文。
    2. 二级 key：``date`` 字符串倒序（最新在前）；空日期排到该 category 末尾。
       直接对 ISO 日期字符串（YYYY-MM-DD）做字符串倒序等同于时间倒序，
       无需 datetime 解析。

    使用 Python ``list.sort`` 的稳定性：先按 date 倒序排，再按 category
    升序排，二次 sort 不打乱同 category 内的 date 顺序。

    Parameters
    ----------
    papers : list of dict
        论文字典列表（每项需含 ``relevance_category`` 与 ``date`` 字段，
        缺则用空字符串兜底）。

    Returns
    -------
    list of dict
        排序后的同一列表（in-place + return，便于链式调用）。
    """
    # 一级：date 倒序（字符串字典序与时间序一致，前缀越长越新越靠前）
    papers.sort(key=lambda p: p.get("date", "") or "", reverse=True)
    # 二级：relevance_category 升序（rank 越小越靠前，未知 rank=99 排末位）
    papers.sort(key=lambda p: _RELEVANCE_RANK.get(p.get("relevance_category", "") or "", 99))
    return papers


# ======================================================================
# Markdown 生成（通过 Jinja2 模板渲染）
# ======================================================================


def generate_markdown(papers: dict | list[dict], toc: bool = False,
                      results_heading_base: int = 4,
                      scope_definition: dict | None = None,
                      presentation: dict | None = None) -> str:
    """生成 Markdown 格式的报告。

    渲染 ``templates/report/markdown/document.md.j2``，模板负责：
    1. 头部相关性等级图例（始终在最前）。
    2. 多篇论文时的 ``# 文献报告`` 一级标题 + 可选 ``## 目录``。
    3. 循环渲染每篇论文（``markdown/paper.md.j2`` 的 ``paper()`` 宏）。

    Python 端仅做数据预处理：文本处理 + 子领域标签映射。

    Args:
        papers: 单篇论文字典或列表。
        toc: 是否生成目录（仅在 papers 为多篇列表时生效）。
        results_heading_base: main_results_and_physics 内部标题的起始级别（默认 4）。
        scope_definition: dict, optional
            子领域定义字典（来自 keywords.yaml 的 ``scope_definition`` 字段）。
            传入后用于生成子领域中文短标签。

    Returns:
        生成的 Markdown 报告字符串。
    """
    if isinstance(papers, dict):
        papers = [papers]
    # 统一排序：相关性等级 A 先 → 同级日期倒序（详见 _sort_papers 注释）
    _sort_papers(papers)
    payloads = [
        _make_paper_payload_md(p, scope_definition=scope_definition,
                               heading_base=results_heading_base)
        for p in papers
    ]
    env = _get_template_env()
    template = env.get_template('markdown/document.md.j2')
    presentation = presentation or build_report_presentation(scope_definition, papers)
    return template.render(papers=payloads, toc=toc, presentation=presentation)


# ======================================================================
# HTML 生成（通过 Jinja2 模板渲染）
# ======================================================================


def generate_html(papers: dict | list[dict], full_document: bool = True,
                  scope_definition: dict | None = None,
                  presentation: dict | None = None) -> str:
    """生成 HTML 格式的报告。

    渲染 ``templates/report/html/document.html.j2``：
    - ``full_document=True`` 时输出完整 HTML5 文档（含 ``<!DOCTYPE>``、``<head>``、
      内联 ``<style>{{ style_css }}</style>``），CSS 来自
      ``templates/report/html/style.css``。
    - ``full_document=False`` 时仅返回 body 内部内容（适合嵌入到已有页面）。

    Args:
        papers: 单篇论文字典或列表。
        full_document: 是否返回完整 HTML 文档。
                       设为 False 时仅返回 body 内部内容。
        scope_definition: dict, optional
            子领域定义字典。

    Returns:
        生成的 HTML 报告字符串。
    """
    if isinstance(papers, dict):
        papers = [papers]
    # 统一排序：相关性等级 A 先 → 同级日期倒序（详见 _sort_papers 注释）
    _sort_papers(papers)
    payloads = [
        _make_paper_payload_html(p, scope_definition=scope_definition)
        for p in papers
    ]
    style_css = _load_style_css() if full_document else ""
    env = _get_template_env()
    template = env.get_template('html/document.html.j2')
    presentation = presentation or build_report_presentation(scope_definition, papers)
    return template.render(papers=payloads, full_document=full_document,
                           style_css=style_css, presentation=presentation)


# ======================================================================
# 统一报告生成接口
# ======================================================================


def generate_report(papers: dict | list[dict], format: str = 'markdown',
                    toc: bool = False, full_html: bool = True,
                    results_heading_base: int = 4,
                    scope_definition: dict | None = None,
                    presentation: dict | None = None) -> str:
    """统一的报告生成接口。

    根据 ``format`` 参数自动路由到 Markdown 或 HTML 生成函数。

    Args:
        papers: 单篇论文字典或列表。字典需包含 title, authors, one_sentence 等字段。
        format: 输出格式，支持 'markdown', 'md', 'html'。
        toc: 仅 Markdown 格式生效。是否在多篇论文时生成目录。
        full_html: 仅 HTML 格式生效。是否返回完整 HTML 文档（含 CSS 样式和 head 元信息）。
        results_heading_base: 仅 Markdown 格式生效。main_results_and_physics 内部标题的起始级别，默认为 4。
        scope_definition: dict, optional
            子领域定义字典（来自 keywords.yaml 的 ``scope_definition`` 字段）。
            传入后用于生成子领域中文短标签。

    Returns:
        生成的报告字符串。

    Raises:
        ValueError: 当 format 参数不是 'markdown', 'md', 'html' 之一时抛出。
    """
    fmt = format.lower()
    if fmt in ('markdown', 'md'):
        return generate_markdown(
            papers, toc=toc,
            results_heading_base=results_heading_base,
            scope_definition=scope_definition,
            presentation=presentation,
        )
    elif fmt == 'html':
        return generate_html(
            papers, full_document=full_html,
            scope_definition=scope_definition,
            presentation=presentation,
        )
    else:
        raise ValueError(f"不支持的格式: {format}，可选 'markdown' 或 'html'")


# ===== 使用示例 =====
if __name__ == '__main__':
    paper_example = {
        "title": "用超快光谱探测二维材料中的激子凝聚",
        "authors": ["张三", "李四", "王五"],
        "date": "2025-04-15",
        "doi": "10.1234/example.2025.001",
        "page_url": "https://journal.example.com/article/001",
        "pdf_url": "https://journal.example.com/article/001/pdf",
        "journal": "Nature Physics",
        "publisher": "Nature",
        "matched_subdomains": ["acceleration"],
        "relevance_category": "A",
        "relevance_reason": "使用 \\nabla B 约束输运方法。",
        "one_sentence": "本文采用时间分辨角分辨光电子能谱（trARPES），研究了单层WSe₂中激子凝聚的动力学过程，得到了凝聚体形成时间约为 200\\,fs 的核心结论。",
        "motivation_and_goal": "激子凝聚是否在室温下存在仍存争议。\\citet{ref1} 报道了稳态信号，但缺少超快动力学证据。本文目标：直接观测凝聚形成与退相干的时间尺度。",
        "key_setup_and_method": "使用 800\\,nm 泵浦、极紫外探测的 trARPES 系统，时间分辨率 50\\,fs。样品为 hBN 封装的单层 WSe₂，温度 80\\,K。核心公式：\\Delta n(k,t) \\propto |\\psi(k,t)|^2。",
        # 注意：内部包含 Markdown 标题 # 和 ##——在生成报告时会通过 _adjust_headings 自动重定级
        "main_results_and_physics": "# 凝聚形成时间\n泵浦后 180~220\\,fs 建立，指数上升 $\\tau_r = 60\\pm 10$\\,fs。\n\n# 动量分布窄化\nFWHM 从 0.3\\,Å⁻¹ 缩小到 0.1\\,Å⁻¹，符合宏观相干态。\n\n# 退相干机制\n退相干时间约 1.2\\,ps，归因于激子-声子散射。\n\n# 阈值密度\n临界密度 $n_c \\approx 1.2\\times 10^{12}$ cm⁻²，与 BKT 相变一致。",
        "take_home_message": "首次用超快 trARPES 直接观测到激子凝聚的时间动力学，为室温激子器件提供了关键参数。局限在于未能定量分离缺陷对退相干的影响。"
    }
    scope = {
        "acceleration": {"description": "本方向研究高功率激光与靶相互作用驱动离子加速。", "topics": []},
    }

    # 生成 Markdown（自动将 # 标题降为 #### 标题）
    # _adjust_headings 检测到内部 min_level=1, base_level=4 → shift=3 → # → ####
    md = generate_report(paper_example, format='markdown',
                         results_heading_base=4, scope_definition=scope)
    print("=== Markdown (标题自动降级) ===")
    print(md)

    # 也可以改为从 3 级开始
    # _adjust_headings 检测到内部 min_level=1, base_level=3 → shift=2 → # → ###
    md2 = generate_report(paper_example, format='markdown',
                          results_heading_base=3, scope_definition=scope)
    print("\n=== Markdown (标题从 ### 开始) ===")
    print(md2)
