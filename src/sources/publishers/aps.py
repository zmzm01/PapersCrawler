"""APS article metadata parser."""

from parsel import Selector

from article_evidence import _aps_data, _aps_doi
from common import Paper

from .base import BasePublisherScraper
from .errors import AcceptedPaperError


def _has_aps_accepted_badge(selector):
    if _aps_data(selector).get("pageType") == "accepted_paper":
        return True
    badges = selector.css("li.article-feature-tag")
    return any(
        " ".join(badge.xpath("string(.)").get(default="").split()).casefold()
        == "accepted paper"
        for badge in badges
    )


class APSScraper(BasePublisherScraper):
    """APS (American Physical Society) 期刊爬虫。

    支持 Physical Review Letters、Physical Review A/B/C/D/E/X 等 APS 系列期刊。

    元数据提取策略：主要依赖 HTML <meta> 标签中的 citation_* 系列元数据，
    摘要通过 CSS 选择器从 #abstract-section-content 区域提取。

    摘要提取会保留段落中的后代文本节点；这对 APS 以 MathJax/MathML 子节点
    表示的公式以及 ``<em>`` 等行内语义节点尤其重要。
    """

    # APS 的 citation_pdf_url 是 link.aps.org 跨域重定向链接，下载 PDF 前
    # 需从文章页提取同域 journals.aps.org 直链（见基类 extract_on_page_pdf_link）。
    extract_on_page_pdf_link: bool = True

    def article_citation_doi(self):
        """Return the citation DOI or the APS embedded manuscript identifier."""
        return super().article_citation_doi() or _aps_doi(Selector(text=self.html or ""))

    def _has_accepted_paper_badge(self):
        return bool(self.html) and _has_aps_accepted_badge(Selector(text=self.html))

    def parse_page(self):
        """解析 APS 论文页面。

        元数据提取来源：
            - title:     <meta name="citation_title"> 的 content 属性
            - date:      <meta name="citation_date"> 的 content 属性
            - doi:       <meta name="citation_doi"> 的 content 属性
            - journal:   <meta name="citation_journal_title"> 的 content 属性
            - authors:   <meta name="citation_author"> 的 content 属性（多值）
            - pdf_url:   <meta name="citation_pdf_url"> 的 content 属性
                         （注意：该链接会产生重定向，且可能需要认证才能下载）
            - abstract:  从 #abstract-section-content 内所有 <p> 标签文本提取

        Returns:
            Paper: 包含提取元数据的 Paper 实例。

        Raises:
            AcceptedPaperError: 当页面是 APS 预发布 Accepter Paper（页面结构不
                                同，不提供 PDF，无正文）时抛出，上游将标记 skipped。
        """
        sel = Selector(text=self.html)

        # Accepted Paper 检测（页面结构与正式论文不同，不专门适配）
        # 特征 1: URL 路径含 /accepted/
        page_url = getattr(self, 'page_url', '') or ''
        if '/accepted/' in page_url:
            raise AcceptedPaperError(
                "AcceptedPaper: page structure differs (Accepted Paper, no full text available)"
            )
        # 特征 2: HTML 含 Accepted Paper 特征标签
        if _has_aps_accepted_badge(sel):
            raise AcceptedPaperError(
                "AcceptedPaper: page structure differs (Accepted Paper, no full text available)"
            )

        # ─── 从 <meta> 标签提取元数据 ───
        title = self._extract_meta(sel, "citation_title")
        date = self._extract_meta(sel, "citation_date")
        doi = self._extract_meta(sel, "citation_doi")
        journal = self._extract_meta(sel, "citation_journal_title")
        authors = self._extract_meta_all(sel, "citation_author")
        # 注意：citation_pdf_url 链接会产生重定向，且下载 PDF 通常需要认证
        pdf_url = self._extract_meta(sel, "citation_pdf_url")

        # ─── 从正文区域提取摘要 ───
        # CSS 选择器：#abstract-section-content 是 APS 页面的摘要容器，
        # 内部可能包含多个 <p> 标签（理论上物理期刊摘要单段，但做兼容处理）
        abstract = self._join_texts(
            sel.xpath(
                '//*[@id="abstract-section-content"]//p//text()'
                '[not(ancestor::mjx-assistive-mml)]'
            ).getall()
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
