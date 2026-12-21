"""Optica article metadata parser."""

from parsel import Selector

from common import Paper

from .base import BasePublisherScraper
from .errors import AcceptedPaperError, PageParseError


class OpticaScraper(BasePublisherScraper):
    """Optica（原 OSA）期刊爬虫。

    支持 Optica、Optics Express、Optics Letters 等 Optica Publishing Group
    旗下的光学领域期刊。

    Optica / Optics Express 是 Open Access 期刊，CrossRef 返回完整 abstract，
    因此 Phase C 会跳过浏览器访问（通过 ``skip_phase_c_if_crossref_abstract``
    类属性控制），仅在有需要时才在 Phase E2 做延迟页面访问补齐 pdf_url。

    元数据提取策略：
        - 主要依赖 <meta> 标签中的 citation_* 系列元数据。
        - 摘要通过 XPath 定位 div#articleBody 下 h2#Abstract 之后
          的第一个兄弟 div 元素，这是 Optica 页面摘要区域的固定 DOM 结构。

    特殊说明：
        - Optica 网站对非美国 IP 较为敏感，可能触发额外的反爬检测。
          建议通过 start_browser 的 proxy 参数配置美国代理，例如：
          proxy={"server": "http://127.0.0.1:10808"}
        - Optica / Optics Express 的反爬策略具有"积累效应"：短时间连续成功
          爬取一定篇数后会触发 CF 拦截，且成功率随连续成功数递减。
          默认的 3-5s 页面间隔偏低，如需高频抓取建议放宽到 10-20s。
        - optica 和 opex 都映射到 publisher: optica，共享同一 browser session
          和连续失败熔断计数器。一个期刊被拦会连带影响另一个。
          如两者都启用，考虑拆分为独立 publisher 标识。

    Attributes:
        skip_phase_c_if_crossref_abstract: True（Phase C 跳过拥有 Crossref 摘要的论文）
    """
    skip_phase_c_if_crossref_abstract = True

    def parse_page(self):
        """解析 Optica 论文页面。

        元数据提取来源：
            - title:     <meta name="citation_title"> 的 content 属性
            - journal:   <meta name="citation_journal_title"> 的 content 属性
            - authors:   <meta name="citation_author"> 的 content 属性（多值）
            - date:      <meta name="citation_online_date"> 的 content 属性
            - pdf_url:   <meta name="citation_pdf_url"> 的 content 属性
            - doi:       <meta name="citation_doi"> 的 content 属性
            - abstract:  通过 XPath 定位 div#articleBody 下
                         h2#Abstract/following-sibling::div[1] 的全部文本内容

        技术细节：
            - 使用 following-sibling::div[1] 精确定位 Abstract 标题之后
              的第一个 div 兄弟元素，这是 Optica 页面中摘要的固定位置。
             - 提取后使用正则 re.sub(r"\\s+", " ", ...) 清理多余的空白字符。

        Raises:
            AcceptedPaperError: 当页面是 Optica Accepted Paper（预发表页面不包含
                                真实摘要和正文，仅有"accepted for publication"提示）。

        Returns:
            Paper: 包含提取元数据的 Paper 实例。
        """
        sel = Selector(text=self.html)

        # Accepted Paper 检测（预发表页面，无真实内容）
        # Optica Accepted Paper 页面在 #articleBody 的 <em> 元素中包含
        # "This paper has been accepted for publication" 文字。
        # 与 APS AcceptedPaperError 行为一致：不专门适配选择器，直接跳过。
        if sel.xpath(
            '//div[@id="articleBody"]//em[contains(text(), "accepted for publication")]'
        ):
            raise AcceptedPaperError(
                "AcceptedPaper: page structure differs (Accepted Paper, no full text available)"
            )

        # ─── 从 <meta> 标签提取元数据 ───
        title = self._extract_meta(sel, "citation_title")
        journal = self._extract_meta(sel, "citation_journal_title")
        authors = self._extract_meta_all(sel, "citation_author")
        date = self._extract_meta(sel, "citation_online_date")

        pdf_url = self._extract_meta(sel, "citation_pdf_url")

        doi = self._extract_meta(sel, "citation_doi")

        # ─── 从正文区域提取摘要 ───
        # 通过 XPath 定位：#articleBody 容器内，id="Abstract" 的 h2 标题后的
        # 第一个 div 兄弟元素（following-sibling::div[1]），即摘要内容区域。
        abstract = self._clean_abstract_text(
            sel.xpath(
                'string(//div[@id="articleBody"]/h2[@id="Abstract"]/following-sibling::div[1])'
            ).get()
            or ""
        )

        # 检测反爬拦截：title 有值但 abstract 为空，
        # #articleBody 缺失说明正文被拦截（非 Cloudflare，不会触发现有 CF 检测）
        if title and not abstract:
            if not sel.xpath('//div[@id="articleBody"]'):
                raise PageParseError(
                    "Optica anti-bot blocked: article body (#articleBody) not found"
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
