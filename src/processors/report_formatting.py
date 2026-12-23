"""Text, URL and heading transformations for Markdown and HTML reports."""

import re


def _fix_latex_backslashes_for_display(text: str) -> str:
    """
    将双反斜杠 \\\\ 替换为单反斜杠 \\，恢复 LaTeX 命令用于显示。

    为什么需要这个函数：
    DeepSeek API 的 JSON Output 模式下，LaTeX 命令中的反斜杠（如 \\omega, \\frac）会被 JSON 序列化
    转义为双反斜杠（\\omega, \\frac）。这是因为 JSON 规范要求字符串中的反斜杠用 \\ 表示。
    在生成可读报告时，需要将这些双反斜杠还原为正常的 LaTeX 语法。

    警告：此转换是单向（lossy）的——还原后的文本无法再安全地通过 JSON 序列化往返。
    仅用于最终报告渲染显示场景。

    示例：
    - 输入: "电子能量 \\\\(E = \\\\gamma m c^2\\\\)"  →  输出: "电子能量 \\(E = \\gamma m c^2\\)"
    - 输入: "\\\\(\\\\omega\\\\) 表示激光频率"  →  输出: "\\(\\omega\\) 表示激光频率"
    """
    return text.replace('\\\\', '\\')


def _convert_literal_newlines(text: str) -> str:
    r"""将字面量 ``\n``（反斜杠+n 两个字符）转换为真实换行符。

    背景：LLM 在 JSON Output 模式下偶尔会把换行符写成转义序列 ``\\n``，
    经 ``json.loads`` 解码后变成字面量 ``\n``（反斜杠+n 两个字符）而非真实换行。
    后续按 ``'\n'`` 切行或按行首 ``^#`` 匹配标题的逻辑会因此失效——整段文本
    仍是一行，内部的 ``##`` 标题不在行首，无法被 ``_adjust_headings`` 识别。

    安全约束：只转换反斜杠后紧跟 ``n`` 且 ``n`` 后不跟字母的序列，以避免破坏
    LaTeX 命令（如 ``\nabla``、``\neq``、``\nu``、``\newline`` 等）。

    Parameters
    ----------
    text : str
        可能含有字面量 ``\n`` 的文本。

    Returns
    -------
    str
        字面量 ``\n`` 已转换为真实换行符的文本。
    """
    return re.sub(r'\\n(?![a-zA-Z])', '\n', text)


def _process_text_for_markdown(text: str) -> str:
    """
    处理普通字段用于 Markdown 输出：

    1. 修复 LaTeX 反斜杠（_fix_latex_backslashes）
    2. 将字面量 ``\\n`` 转换为真实换行符（_convert_literal_newlines）
    3. 将 \\n 转换为 Markdown 强制换行：
       Markdown 中，行尾的两个空格后跟换行符表示强制换行（hard line break，类似 <br>）。
       这样 LLM 输出的多行文本在 Markdown 渲染后仍能保持原有的段落和分行结构。

    示例：
    - 输入: "第一行\\n第二行\\n第三行"  →  输出: "第一行  \\n第二行  \\n第三行"
    （注意：每行末尾增加了两个空格，配合换行符形成 Markdown hard break）
    """
    text = _fix_latex_backslashes_for_display(text)
    text = _convert_literal_newlines(text)
    lines = text.split('\n')
    return '  \n'.join(lines)


def _has_displayable_summary_text(value: object) -> bool:
    """Return whether a summary value is useful for human report output."""
    if not isinstance(value, str):
        return bool(value)
    return value.strip() not in {"", "未提供", "暂无", "无"}


def _adjust_headings(markdown_text: str, base_level: int = 4) -> str:
    """
    调整 Markdown 文本中的 ATX 标题（# 开头）级别，使最高级标题从 base_level 开始。

    【算法说明——标题重定级（Heading Re-leveling）】

    问题背景：
    LLM 在生成 main_results_and_physics 字段时，可能使用 # 一级标题组织内容。
    但在报告整体结构中，论文标题本身已用 ## 二级标题，论文内部子标题应在此基础上进一步缩进。
    例如：
      ## 论文标题（2 级）
      ### 研究动机（3 级）
      ### 主要结果（3 级）
          # 结果1           ← 这里的 # 是 LLM 输出的，级别太高，会破坏文档层次
          # 结果2           ← 同上

    期望效果：
      ## 论文标题（2 级）
      ### 研究动机（3 级）
      ### 主要结果（3 级）
          #### 结果1       ← 自动降为 4 级标题
          #### 结果2       ← 同上

    算法步骤：
    1. 正则匹配所有 ATX 风格标题行（行首 1~6 个 # 后跟空格和内容）。
    2. 如果没有标题 → 返回原文本（无需处理）。
    3. 找到文本中最高级别的标题（即 # 数量最少的那个，min_level）。
    4. 计算偏移量: shift = base_level - min_level。
       - 如果 shift > 0：标题需要"下移"（增加 # 数量），例如 min_level=1, base_level=4 → 所有标题加 3 个 #。
       - 如果 shift <= 0：文本中已有标题级别已经 >= base_level，无需调整。
    5. 对每个标题应用偏移，同时保证不超过 Markdown 的 6 级标题上限。

    示例：
    - 输入文本: "# 结果\\n## 细节"    base_level=4
    - 检测到 min_level=1，shift=3
    - 输出: "#### 结果\\n##### 细节"

    边界情况：
    - 偏移后标题超过 6 级 → 截断为 6 级（Markdown 规范最多 6 级）。
    - 文本中没有标题 → 原样返回。
    - 文本中最低级别已经是 3，base_level=4 → shift=1，仅下移 1 级。

    Parameters
    ----------
    markdown_text : str
        包含 Markdown 标题的文本（通常来自 LLM 输出的 main_results_and_physics 字段）。
    base_level : int
        期望的最高标题级别（即文本中最高标题应调整到的级别），默认为 4。

    Returns
    -------
    str
        标题级别调整后的 Markdown 文本。
    """
    # 匹配行首的 # 序列（ATX 风格标题）
    # 正则说明：(#{1,6}) 捕获 1~6 个 #，(.*) 捕获标题内容
    heading_pattern = re.compile(r'^(#{1,6})\s+(.*)', re.MULTILINE)
    matches = heading_pattern.findall(markdown_text)
    if not matches:
        return markdown_text  # 无标题，无需调整

    # 找到当前文本中最高的标题级别（# 最少的个数）
    levels = [len(h[0]) for h in matches]
    min_level = min(levels)
    shift = base_level - min_level

    # 如果已经比 base_level 深，或偏移为负，则不调整（避免标题变浅）
    # 例如：文本中最低标题已是 4 级，base_level=3 → shift=-1，不应将标题提升级别
    if shift <= 0:
        return markdown_text

    def replacer(match):
        """Shift one matched Markdown heading without exceeding level six."""
        hashes = match.group(1)   # 匹配到的 # 序列
        content = match.group(2)  # 标题文本内容
        new_hashes = '#' * (len(hashes) + shift)
        # 保证不超过 6 级（Markdown 规范上限）
        if len(new_hashes) > 6:
            new_hashes = '#' * 6
        return f'{new_hashes} {content}'

    # 使用 re.sub 替换所有匹配到的标题行
    return heading_pattern.sub(replacer, markdown_text)


def _process_results_markdown(text: str, base_heading_level: int = 4) -> str:
    """
    处理 LLM 生成的总结字段用于 Markdown 输出（通用处理）。

    处理步骤（按顺序）：
    1. _fix_latex_backslashes_for_display: 修复 LLM JSON 输出中的双反斜杠
    2. _convert_literal_newlines: 将字面量 ``\\n`` 转换为真实换行符
    3. _adjust_headings: 调整内部标题层级，使其适配报告的主体结构
    4. 将 \\n 转换为 Markdown 强制换行（行尾两个空格 + 换行符）

    为什么所有 LLM 总结字段都需要标题重定级？
    - LLM 可能在任意总结字段（motivation_and_goal、key_setup_and_method、
      main_results_and_physics、take_home_message）中使用 # 或 ## 等高级标题组织内容。
    - 但在报告整体结构中，论文标题本身已用 ## 二级标题，论文内部子标题用 ### 三级标题，
      任何 LLM 输出的标题都应在此基础上进一步缩进（默认 #### 四级起）。
    - 若不统一重定级，LLM 在 key_setup_and_method 等字段中输出的 ## 标题会与论文顶级
      标题同级，破坏文档层次并导致 TOC 错误收录这些子标题（见 20260608 报告缺陷）。
    - 通过 _adjust_headings 重新定位标题级别，确保内部标题不会破坏文档的整体层次结构。

    Parameters
    ----------
    text : str
        LLM 总结字段的原始文本（来自 LLM JSON 输出）
    base_heading_level : int
        内部标题的起始级别，默认为 4（对应 #### 标题）

    Returns
    -------
    str
        处理后的 Markdown 文本
    """
    text = _fix_latex_backslashes_for_display(text)
    text = _convert_literal_newlines(text)
    text = _adjust_headings(text, base_level=base_heading_level)
    lines = text.split('\n')
    text = '  \n'.join(lines)
    return text


def _process_text_for_html(text: str) -> str:
    """
    处理文本用于 HTML 输出：

    处理步骤：
    1. _fix_latex_backslashes: 修复双反斜杠
    2. html.escape: 转义 HTML 特殊字符（<, >, &, " 等），防止 XSS 和渲染错误
    3. 将 \\n 替换为 <br>\\n，在 HTML 中实现换行

    注意：HTML 模式下不进行标题重定级。HTML 使用 h1~h6 标签，
    如果 LLM 输出中包含 Markdown 标题，将不会被转换为 HTML 标题标签。
    如需 HTML 格式的标题层次，建议使用 Markdown → HTML 转换器（如 markdown 库）。
    """
    import html
    text = _fix_latex_backslashes_for_display(text)
    text = html.escape(text)     # HTML 实体转义，防止注入
    text = text.replace('\n', '<br>\n')
    return text


def _html_escape(text: str) -> str:
    """Escape HTML special characters for safe insertion into HTML output.

    用于短文本字段（journal, authors, doi, date, relevance_category 等），
    这些字段不需要 LaTeX 修复或换行转换，只需转义 HTML 特殊字符。

    Parameters
    ----------
    text : str
        待转义的文本。

    Returns
    -------
    str
        HTML 特殊字符已转义的文本。
    """
    if not text:
        return ""
    return (text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace('"', "&quot;"))


def _safe_url(url: str) -> str:
    """Validate URL scheme to prevent XSS via javascript: or data: URIs.

    只允许 http://, https:// 和 mailto: 三种 scheme，
    其他 scheme（javascript:, data:, vbscript: 等）返回空字符串。

    Parameters
    ----------
    url : str
        待验证的 URL。

    Returns
    -------
    str
        验证通过的原 URL，或空字符串（拒绝）。
    """
    if not url:
        return ""
    url = url.strip()
    if url.startswith(("http://", "https://", "mailto:")):
        return url
    return ""


def _authors_str(authors: list[str]) -> str:
    """
    将作者列表转换为逗号分隔的字符串。

    示例：
    - ["张三", "李四", "王五"] → "张三, 李四, 王五"
    - [] → ""
    """
    return ', '.join(authors)
