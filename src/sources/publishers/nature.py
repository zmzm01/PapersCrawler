"""Nature article metadata parser."""

import json
from urllib.parse import urljoin

from parsel import Selector

from common import Paper

from .base import BasePublisherScraper
from .errors import NonResearchPageError, PageParseError


class NatureScraper(BasePublisherScraper):
    """Nature 系列期刊爬虫。

     支持 Nature、Nature Physics、Nature Photonics 等 Nature 旗下期刊。

    边界情况处理：
        - 页面类型过滤：通过 <meta name="dc.type"> 检查是否为 OriginalPaper。
          若不是（如 News、Podcast、Highlight），则抛出 NonResearchPageError 异常，
          由调用方跳过该页面。
        - 摘要来源优先级：优先使用正文 #Abs1-content 中的摘要文本，
          JSON-LD 中的 description 可能混杂非摘要内容（如期刊宣传语），
          仅作为备用。
        - PDF URL：通过 data-test="download-pdf" 属性定位下载链接，
          获取的是相对路径（如 /articles/s41567-026-03184-9.pdf），
          需要拼接 "https://www.nature.com" 前缀。
    """

    # Nature 的 Fastly Client Challenge 会拦截所有自动化浏览器，
    # 但纯 HTTP 请求（wget/requests）可以正常获取。优先走 HTTP。
    http_fallback_mode = "requests"
    http_fallback_strategy = "primary"

    def parse_page(self):
        """解析 Nature 论文页面。

        元数据提取来源：
            - doi:       优先 citation_doi，备用 dc.identifier 和 dc.Identifier
            - title:     JSON-LD (application/ld+json) 中 mainEntity.headline
            - date:      JSON-LD 中 mainEntity.datePublished
            - journal:   优先 <meta name="citation_journal_title">，
                         备用 <meta name="dc.Publisher">
            - authors:   JSON-LD 中 mainEntity.author[].name 列表
            - abstract:  优先从 #Abs1-content 区域文本提取（比 JSON-LD 更干净），
                         备用 JSON-LD 的 mainEntity.description
            - pdf_url:   通过 <a data-test="download-pdf"> 的 href 属性获取，
                         拼接 "https://www.nature.com" 前缀
            - url:       <link rel="canonical"> 的 href 属性
            - keywords:  JSON-LD 中 mainEntity.keywords（预留）

        边界处理：
            - 若 dc.type 不是 "OriginalPaper"，抛出 NonResearchPageError
            - 若 dc.type 为空，说明页面结构可能已变化，抛出 PageParseError
            - JSON-LD 解析失败时各字段使用空默认值，不影响流程

        Returns:
            Paper: 包含提取元数据的 Paper 实例。

        Raises:
            NonResearchPageError: 页面不是学术论文（如 News/Podcast）。
            PageParseError:     无法获取 dc.type，页面结构可能已变化。
        """
        sel = Selector(text=self.html)

        # ─── 页面类型过滤：通过 dc.type 排除非论文页面 ───
        # Nature 页面的 dc.type 值：
        #   "OriginalPaper" → 正常研究论文，需要解析
        #   "News" / "Podcast" / "Highlight" / ... → 非论文，抛异常跳过
        dctype = sel.css('meta[name="dc.type"]::attr(content)').get() or ""
        if dctype == "":
            raise PageParseError(
                "No dc.type in Nature page, maybe the page structure has changed."
            )
        if dctype != "OriginalPaper":
            raise NonResearchPageError("This Nature page is not OriginalPaper.")

        # ─── 获取 PDF 下载链接 ───
        # Nature 的 PDF 链接格式为相对路径：/articles/s41567-026-03184-9.pdf
        # 通过 data-test="download-pdf" 属性的 a 标签定位
        pdf_url_part = sel.css('a[data-test="download-pdf"]::attr(href)').get() or ""
        if pdf_url_part:
            # 用 urljoin 拼接，兼容相对/绝对两种 href 形式
            pdf_url = urljoin("https://www.nature.com/", pdf_url_part)
        else:
            pdf_url = None

        # 初始化默认值（防止 JSON-LD 或 meta 标签缺失时出错）
        title = ""
        date = ""
        journal = ""
        abstract = ""
        authors = []

        # ─── 从 <meta> 标签提取 DOI 和 URL ───
        doi = (
            self._extract_meta(sel, "citation_doi")
            or self._extract_meta(sel, "dc.identifier")
            or self._extract_meta(sel, "dc.Identifier")
        )
        if doi.lower().startswith("doi:"):
            doi = doi[4:].strip()
        # 从 canonical link 获取标准 URL
        url = self._extract_canonical_url(sel)

        # ─── 从 JSON-LD 结构化数据中提取元数据 ───
        # Nature 页面在 <script type="application/ld+json"> 中提供了丰富的
        # 结构化元数据，包含 headline(标题)、description(描述)、keywords、
        # author(作者)、datePublished(日期) 等信息。
        # 注意：JSON-LD 中的 description 有时会混入期刊宣传语而非纯摘要，
        #       因此优先使用正文区域的摘要文本，JSON-LD 数据作为备用。
        json_ld_text = sel.css('script[type="application/ld+json"]::text').get()
        if json_ld_text:
            # JSON-LD 结构在不同页面间有差异，需防御式解析：
            # 根节点可能是 dict 或 list；mainEntity 可能是 dict 或 list；
            # author 可能是单个 dict 或 dict 列表；datePublished 可能为 null。
            try:
                raw = json.loads(json_ld_text)
                data = raw.get("mainEntity") if isinstance(raw, dict) else None
                if isinstance(data, list):
                    data = data[0] if data else None
                if not isinstance(data, dict):
                    data = None
            except (json.JSONDecodeError, AttributeError, KeyError):
                data = None
            if isinstance(data, dict):
                title = data.get("headline", "")
                # abstract_jsonld = data.get("description", "")  # 备用摘要（当前未使用，保留供后续参考）
                # keywords = data.get("keywords", [])  # 备用关键词（当前未使用，保留供后续参考）
                raw_authors = data.get("author") or []
                if isinstance(raw_authors, dict):
                    raw_authors = [raw_authors]
                authors = [
                    a.get("name", "")
                    for a in raw_authors
                    if isinstance(a, dict) and a.get("name")
                ]
                date = data.get("datePublished") or ""
                # 标准化日期格式: "2026-05-19T00:00:00Z" → "2026-05-19"
                if "T" in date:
                    date = date.split("T")[0]

        # ─── 从 <meta> 标签提取期刊名称 ───
        # 优先使用 citation_journal_title（标准引用格式）
        journal = self._extract_meta(sel, "citation_journal_title")
        # 备用方案：使用 dc.Publisher（如 "Nature Publishing Group"）
        if not journal:
            journal = self._extract_meta(sel, "dc.Publisher")

        # ─── 从正文区域提取摘要（优先于 JSON-LD） ───
        # #Abs1-content 是 Nature 文章页面的摘要正文区域，
        # 其文本比 JSON-LD 中的 description 更纯净，后者可能混入非摘要内容。
        abstract_article = self._join_texts(
            sel.css("#Abs1-content *::text").getall()
        )
        if abstract_article:
            abstract = abstract_article

        # Nature 正文在 HTML 中直接包含 MathJAX 的原始 LaTeX 源码，
        # 可以直接从页面中提取全文内容，页面结构清晰易解析。

        return Paper(doi=doi, title=title, date=date, journal=journal,
                     abstract=abstract, authors=authors, pdf_url=pdf_url, url=url)
