"""AIP article metadata parser."""

from parsel import Selector

from common import Paper

from .base import BasePublisherScraper


class AIPScraper(BasePublisherScraper):
    """AIP (American Institute of Physics) 期刊爬虫。

    支持 Applied Physics Letters、Journal of Applied Physics 等 AIP 旗下期刊。

    元数据提取策略：
        - 主要依赖 <meta> 标签中的 citation_* 系列元数据。
        - 日期字段使用 <meta name="publish_date">（非 citation_date），
          这是 AIP 的特有标签名。
        - 摘要通过 XPath 定位 section.abstract[aria-label="Main abstract"]
          区域提取。
    """

    # 冷启动首次访问 AIP 论文页可能只返回 Osano consent 空壳（无 body），
    # 预热导航到域名根路径先触发并完成同意流程，避免组内第一篇解析失败。
    prewarm_url = "https://pubs.aip.org"

    def parse_page(self):
        """解析 AIP 论文页面。

        元数据提取来源：
            - title:     <meta name="citation_title"> 的 content 属性
            - url:       <link rel="canonical"> 的 href 属性
            - journal:   <meta name="citation_journal_title"> 的 content 属性
            - authors:   <meta name="citation_author"> 的 content 属性（多值）
            - date:      <meta name="publish_date"> 的 content 属性
                         （注意：AIP 使用 publish_date 而非 citation_date）
            - pdf_url:   <meta name="citation_pdf_url"> 的 content 属性
            - doi:       <meta name="citation_doi"> 的 content 属性
            - abstract:  通过 XPath 定位 section.abstract[aria-label="Main abstract"]
                         的全部文本内容

        技术细节：
            - XPath string() 函数会递归获取所有后代文本节点，适合提取
              包含嵌套格式标签（如 <sup>, <sub>, <i>）的摘要文本。
             - 提取后使用正则 re.sub(r"\\s+", " ", ...) 清理多余的空白字符。

        Returns:
            Paper: 包含提取元数据的 Paper 实例。
        """
        sel = Selector(text=self.html)

        # ─── 从 <meta> 标签提取元数据 ───
        title = self._extract_meta(sel, "citation_title")
        canonical_url = self._extract_canonical_url(sel)
        journal = self._extract_meta(sel, "citation_journal_title")
        authors = self._extract_meta_all(sel, "citation_author")
        # AIP 的日期存放在 publish_date 而非 citation_date 标签中
        date = self._extract_meta(sel, "publish_date")

        pdf_url = self._extract_meta(sel, "citation_pdf_url")

        doi = self._extract_meta(sel, "citation_doi")

        # ─── 从正文区域提取摘要 ───
        # 通过 XPath 定位：具有 class="abstract" 且 aria-label="Main abstract"
        # 的 section 元素，使用 string() 获取其全部文本内容。
        # aria-label="Main abstract" 用于区分页面可能存在的其他摘要区域。
        abstract = self._clean_abstract_text(
            sel.xpath(
                'string(//section[@class="abstract"][@aria-label="Main abstract"])'
            ).get()
            or ""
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
