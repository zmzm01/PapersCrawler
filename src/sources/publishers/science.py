"""Science article metadata parser."""

from urllib.parse import urljoin

from parsel import Selector

from article_evidence import _page_dois, _section_labels
from common import Paper

from .base import BasePublisherScraper
from .errors import NonResearchPageError, PageParseError


class ScienceScraper(BasePublisherScraper):
    """Science 系列期刊爬虫。

    支持 Science 主刊及其子刊。

    元数据提取策略：
        - 主要依赖 <meta> 标签中的 dc.* 系列元数据。
        - 摘要通过 XPath 定位 section#abstract 下 role="paragraph" 的 div 元素。
        - 页面类型通过 dc.Type 过滤，仅处理 "research-article"。

    与 Nature 的差异：
        - Science 的元数据主要存放在 dc.* 标签中，而非 JSON-LD。
        - 作者字段使用 dc.Creator（多值，而非 JSON-LD 的 author 数组）。
        - PDF 下载链接通过 href 包含 "download=true" 的 a 标签定位。
    """

    def article_citation_doi(self):
        """Return a unique Science DOI from article metadata or the canonical URL."""
        observed = _page_dois(Selector(text=self.html or ""))
        return next(iter(observed)) if len(observed) == 1 else ""

    def parse_page(self):
        """解析 Science 论文页面。

        元数据提取来源：
            - title:     <meta name="dc.Title"> 的 content 属性
            - journal:   <meta name="citation_journal_title"> 的 content 属性
            - authors:   <meta name="dc.Creator"> 的 content 属性（多值）
            - date:      <meta name="dc.Date"> 的 content 属性
            - doi:       <meta name="dc.Identifier" scheme="doi"> 的 content 属性
            - pdf_url:   通过 a[href*="download=true"] 的 href 获取，
                         拼接 "https://www.science.org" 前缀
            - abstract:  通过 XPath 定位 section#abstract 下
                         div[role="paragraph"] 的全部文本内容

        边界处理：
            - 若 dc.Type 不是 "research-article"，抛出 NonResearchPageError
            - 若 dc.Type 为空，说明页面结构可能已变化，抛出 PageParseError

        Returns:
            Paper: 包含提取元数据的 Paper 实例。

        Raises:
            NonResearchPageError: 页面不是研究论文。
            PageParseError:     无法获取 dc.Type，页面结构可能已变化。
        """
        sel = Selector(text=self.html)

        observed = _page_dois(sel)
        if len(observed) > 1:
            raise PageParseError("Conflicting Science article DOIs")
        # Some Science sections also carry a generic journal-article label.
        from pipeline.article_types import _section
        section = _section("science", _section_labels(sel))
        if section:
            raise NonResearchPageError("Science section: " + section)
        # ─── 页面类型过滤 ───
        # 已知问题（见 docs/tasks.md「已知问题」）：三级启发式过滤
        # （altmetric_type / dc.Type / og:type）无白名单，可能误杀个别
        # 带 altmetric_type 或不带 dc.Type 的真研究论文。暂按当前行为保留，
        # 后续再评估是否需要收紧。
        # 一级：altmetric_type 检测（覆盖 CrossRef 发现的非研究文章，如 news/blog）
        # 这类页面通常没有 dc.Type meta，但仍可被识别为非研究文章
        altmetric_type = sel.css(
            'meta[name="altmetric_type"]::attr(content)'
        ).get()
        if altmetric_type is not None:
            raise NonResearchPageError(
                f"Science page has altmetric_type='{altmetric_type}', "
                "not a research article"
            )

        # 二级：dc.Type 检测（覆盖 RSS 来源的标准页面）
        dctype = sel.css('meta[name="dc.Type"]::attr(content)').get() or ""
        if dctype == "":
            # 三级：og:type 兜底 — 当 dc.Type 缺失但 og:type 存在时，
            # 说明页面正常加载（有 meta），只是不属于有 dc.Type 注释的
            # 研究论文（如 Careers / Working Life / News 等），视为非研究文章。
            og_type = sel.css(
                'meta[property="og:type"]::attr(content)'
            ).get() or ""
            if og_type:
                raise NonResearchPageError(
                    f"Science page has og:type='{og_type}' but no dc.Type, "
                    "not a research article"
                )
            raise PageParseError(
                "No dc.Type or og:type in Science page, "
                "maybe the page structure has changed."
            )
        if dctype != "research-article":
            raise NonResearchPageError("This Science page is not research-article.")

        # ─── 从 <meta> 标签提取元数据 ───
        title = self._extract_meta(sel, "dc.Title")
        journal = self._extract_meta(sel, "citation_journal_title")
        authors = self._extract_meta_all(sel, "dc.Creator")  # Science 用 dc.Creator 存作者
        date = self._extract_meta(sel, "dc.Date")
        doi = next(iter(observed), "")

        # ─── 获取 PDF 下载链接 ───
        # PDF 链接格式如 "/doi/pdf/10.1126/science.adx9954?download=true"
        pdf_url_part = sel.css('a[href*="download=true"]::attr(href)').get()
        if pdf_url_part:
            # 用 urljoin 拼接，兼容相对/绝对两种 href 形式
            pdf_url = urljoin("https://www.science.org/", pdf_url_part)
        else:
            pdf_url = None

        # ─── 从正文区域提取摘要 ───
        # section#abstract 下可能有多个 div[role="paragraph"]，用 //text()
        # 收集所有段落的全部后代文本节点再拼接。
        # 注意：XPath 的 string() 作用于节点集时只返回第一个节点的文本，
        # 会导致多段摘要丢失，因此这里不能用 string()。
        abstract = self._clean_abstract_text(
            " ".join(
                sel.xpath(
                    '//*[@id="abstract" or @role="doc-abstract"]'
                    '//*[self::p or @role="paragraph"]//text()'
                ).getall()
            )
        )

        if not abstract:
            abstract = self._clean_abstract_text(
                self._extract_meta(sel, "citation_abstract")
                or self._extract_meta(sel, "dc.Description")
                or self._extract_meta(sel, "dc.description") or ""
            )

        return Paper(
            doi=doi,
            date=date,
            journal=journal,
            title=title,
            abstract=abstract,
            authors=authors,
            pdf_url=pdf_url,
        )
