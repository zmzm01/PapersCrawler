"""Cambridge article metadata parser."""

import re

from parsel import Selector

from common import Paper

from . import logger
from .base import BasePublisherScraper


class CambridgeScraper(BasePublisherScraper):
    """Cambridge University Press（剑桥大学出版社）期刊爬虫。

    元数据提取策略：
        - 主要依赖 <meta> 标签中的 citation_* 系列元数据。
        - 剑桥出版社的特有优势：摘要直接写入 <meta name="citation_abstract">
          标签中，无需从正文 HTML 区域提取，提取简单且不易出错。
        - 关键词通过 citation_keywords 获取，以分号分隔。
    """

    # 已知缺陷：部分 Cambridge 文章的 citation_abstract 标签内容并非摘要文本，
    # 而是指向首页 PDF 图片的 URL（如 //static.cambridge.org/content/id/.../
    # firstPage-pdf-xxx.jpg）。下列正则用于识别这类"伪摘要"。
    # 仅当"整段摘要就是一个指向图片/PDF 的 URL"时才判定为伪摘要（^...$ 锚定），
    # 避免误杀以 ".pdf" / "fig.png" 等扩展名结尾的正常摘要正文。
    _ABSTRACT_URL_PATTERN = re.compile(
        r"^\s*(?:(?:https?:)?//\S+\.(?:jpe?g|png|gif|webp|pdf|tiff?|bmp)(?:\?\S*)?)\s*$",
        re.IGNORECASE,
    )

    @classmethod
    def _validate_cambridge_abstract(cls, abstract: str) -> str:
        """校验 Cambridge citation_abstract 内容是否为真实摘要文本。

        部分剑桥文章的 ``citation_abstract`` meta 标签实际存放的是首页 PDF 图片
        链接（如 ``//static.cambridge.org/content/id/.../firstPage-pdf-xxx.jpg``），
        而非摘要文本。直接采用会导致报告里出现一串 URL。

        判定规则：仅当整段内容就是一个指向图片/PDF 的 URL（以 ``//`` 或
        ``http(s)://`` 开头且以常见图片/PDF 扩展名结尾）时，视为无效链接，
        返回空字符串；否则原样返回。

        Parameters
        ----------
        abstract : str
            从 ``citation_abstract`` meta 标签提取的原始内容。

        Returns
        -------
        str
            校验后的摘要文本；无效链接返回空字符串。
        """
        if not abstract:
            return ""
        if cls._ABSTRACT_URL_PATTERN.search(abstract):
            logger.warning(
                "Cambridge citation_abstract looks like a URL/image link, "
                "dropping invalid abstract: %r", abstract[:120],
            )
            return ""
        return abstract

    def parse_page(self):
        """解析 Cambridge 论文页面。

        元数据提取来源：
            - title:     <meta name="citation_title"> 的 content 属性
            - url:       <link rel="canonical"> 的 href 属性
            - journal:   <meta name="citation_journal_title"> 的 content 属性
            - authors:   <meta name="citation_author"> 的 content 属性（多值）
            - date:      <meta name="citation_online_date"> 的 content 属性
            - keywords:  <meta name="citation_keywords"> 的 content 属性，
                         分号分隔的字符串，解析为列表。
                         末尾可能出现单独 ; 导致的空字符串，已做过滤处理。
            - pdf_url:   <meta name="citation_pdf_url"> 的 content 属性
            - doi:       <meta name="citation_doi"> 的 content 属性
            - abstract:  <meta name="citation_abstract"> 的 content 属性
                         （剑桥的亮点：摘要直接写在 meta 标签中）

        Returns:
            Paper: 包含提取元数据的 Paper 实例。
        """
        sel = Selector(text=self.html)

        # ─── 从 <meta> 标签提取元数据 ───
        title = self._extract_meta(sel, "citation_title")
        canonical_url = self._extract_canonical_url(sel)
        journal = self._extract_meta(sel, "citation_journal_title")
        authors = self._extract_meta_all(sel, "citation_author")
        date = self._extract_meta(sel, "citation_online_date")

        # 解析关键词（分号分隔的字符串）
        keywords_str = sel.css('meta[name="citation_keywords"]::attr(content)').get()
        if keywords_str:
            # 过滤末尾可能出现的单独分号导致的空字符串
            keywords_str = [
                item.strip() for item in keywords_str.split(";") if item.strip()
            ]

        pdf_url = self._extract_meta(sel, "citation_pdf_url")

        doi = self._extract_meta(sel, "citation_doi")

        # ─── 从 <meta> 标签提取摘要 ───
        # 剑桥大学出版社在 citation_abstract 中直接提供了摘要文本，
        # 无需从复杂的 HTML 正文区域解析，这是其尤为便利的特点。
        #
        # 已知缺陷：部分 Cambridge 文章的 citation_abstract 标签内容并非摘要文本，
        # 而是指向首页 PDF 图片的 URL（如 //static.cambridge.org/content/id/.../
        # firstPage-pdf-xxx.jpg）。若不加校验直接采用，报告里会出现一串链接而非
        # 摘要。此处对提取结果做内容校验：看起来像 URL/图片链接则视为无效，置空
        # abstract，交由后续流程回退到正文解析或留空。
        abstract = self._validate_cambridge_abstract(
            self._extract_meta(sel, "citation_abstract")
        )

        return Paper(
            doi=doi,
            url=canonical_url,
            date=date,
            journal=journal,
            title=title,
            abstract=abstract,
            authors=authors,
            pdf_url=pdf_url,
        )
