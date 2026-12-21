"""IOP article metadata parser."""

from parsel import Selector

from common import Paper

from .base import BasePublisherScraper
from .errors import PageParseError


class IOPScraper(BasePublisherScraper):
    """IOP (Institute of Physics) 期刊爬虫。

    支持 IOP Science 平台上的期刊，如 Journal of Physics 系列、
    Plasma Physics and Controlled Fusion 等。

    元数据提取策略：
        - 主要依赖 <meta> 标签中的 citation_* 系列元数据。
        - 摘要通过 XPath 定位 div.article-abstract 下
          div.article-text（含 class 匹配）区域提取。
    """

    # IOP 对部分文章有 TLS 指纹检测（wget 无法获取），
    # 浏览器失败时用 curl_cffi（带 TLS 指纹伪造）回退。
    http_fallback_mode = "curl_cffi"
    http_fallback_strategy = "fallback"

    def parse_page(self):
        """解析 IOP 论文页面。

        元数据提取来源：
            - title:     <meta name="citation_title"> 的 content 属性
            - url:       <link rel="canonical"> 的 href 属性
            - journal:   <meta name="citation_journal_title"> 的 content 属性
            - authors:   <meta name="citation_author"> 的 content 属性（多值）
            - date:      <meta name="citation_online_date"> 的 content 属性
            - pdf_url:   <meta name="citation_pdf_url"> 的 content 属性
            - doi:       <meta name="citation_doi"> 的 content 属性
            - abstract:  通过 XPath 定位 div.article-abstract 下
                         div[contains(@class, "article-text")] 的全部文本内容

        技术细节：
            - 摘要区域 class 名可能包含多个值（如 "article-text clearfix"），
              因此使用 contains(@class, "article-text") 进行模糊匹配。
             - 提取后使用正则 re.sub(r"\\s+", " ", ...) 清理多余的空白字符。

        Returns
        -------
        Paper
            包含提取元数据的 Paper 实例。

        Raises
        ------
        PageParseError
            页面是验证码或反爬验证页。
        """
        sel = Selector(text=self.html)

        page_title = sel.css("title").xpath("string()").get() or ""
        if self._is_bot_page(self.html, page_title):
            raise PageParseError(
                f"Bot block: IOP returned a verification page "
                f"(title={page_title[:80]})"
            )

        # ─── 从 <meta> 标签提取元数据 ───
        title = self._extract_meta(sel, "citation_title")
        canonical_url = self._extract_canonical_url(sel)
        journal = self._extract_meta(sel, "citation_journal_title")
        authors = self._extract_meta_all(sel, "citation_author")
        date = self._extract_meta(sel, "citation_online_date")

        pdf_url = self._extract_meta(sel, "citation_pdf_url")

        doi = self._extract_meta(sel, "citation_doi")

        # ─── 从正文区域提取摘要 ───
        # 通过 XPath 定位：class 为 article-abstract 的 div 下，
        # 带有 article-text class（可能含多个 class）的 div 元素，
        # 使用 string() 获取其全部文本内容。
        # contains(@class, "article-text") 做模糊匹配。
        abstract = self._clean_abstract_text(
            sel.xpath(
                'string(//div[@class="article-abstract"]//div[contains(@class, "article-text")])'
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
