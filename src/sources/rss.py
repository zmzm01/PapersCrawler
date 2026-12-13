"""
rss.py - RSS 数据源处理模块
================================
本模块负责从期刊的 RSS Feed 中获取最新的论文列表信息。
它是整个爬虫管线的上游入口之一：通过定期抓取各期刊配置的 RSS 地址，
解析出每篇新上线论文的 DOI、标题等信息，供下游的 Crossref 模块进一步
补充元数据（摘要、作者、出版日期等）。

核心功能：
1. RSS RSSProcessor 类封装了 HTTP 请求、Feed 解析、DOI 提取等逻辑
2. 所有需要使用的文件路径均通过方法参数传入，无全局依赖
3. 使用可复用的 requests.Session 管理连接，提升性能
"""
import warnings

import requests
import feedparser
from pathlib import Path
from dateutil import parser

from common import Paper, clean_extracted_text

# dateutil.parser.parse() 无法识别 "EST" 等时区缩写时会发出 UnknownTimezoneWarning。
# 由于 RSS 日期只用于生成 YYYY-MM-DD（时区信息在 strftime 时被丢弃），
# 直接静默忽略此警告即可。未来版本若升级为异常，可改用 tzinfos 映射。
warnings.filterwarnings("ignore", category=parser.UnknownTimezoneWarning)


class RSSProcessor:
    """
    RSS 文章初筛处理器
    ===================
    职责：从 RSS Feed URL 获取原始 XML，解析提取论文的基本信息（DOI、标题、链接、日期），
    为后续创建 Paper 对象提供初始数据。

    设计要点：
    - 使用 requests.Session 复用 HTTP 连接，减少握手开销
    - 在构造函数中统一设置请求头，避免每次请求重复设置
    - 所有文件 I/O 路径通过方法参数传入，无全局状态依赖
    """

    def __init__(self):
        """初始化 RSS 处理器，创建持久化的 HTTP Session 并预设请求头。"""
        # 创建复用的 Session，并预设所有请求都需要的请求头
        # Session 会自动管理连接池和 Cookie，避免频繁 TCP 握手
        self.session = requests.Session()
        # RSS 不应意外继承桌面/本地代理；需要代理的来源必须显式配置。
        self.session.trust_env = False
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 "
                "(X11; Linux x86_64) "
                "AppleWebKit/537.36 "
                "(KHTML, like Gecko) "
                "Chrome/136.0 Safari/537.36"
            ),
            # Accept 头指定优先接受 RSS/XML 类型，部分期刊服务器会据此判断是否返回 Feed
            "Accept": (
                "application/rss+xml,"
                "application/xml,"
                "text/xml;q=0.9,"
                "*/*;q=0.8"
            ),
            "Accept-Language": "en-US,en;q=0.9",
            "Connection": "keep-alive",
        })

    def close(self) -> None:
        """关闭 HTTP Session，释放连接池资源。"""
        if self.session is not None:
            self.session.close()
            self.session = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def fetch_rss(self, url: str, max_retries: int = 3) -> str:
        """
        通过复用 Session 获取指定 RSS Feed 的原始文本内容。

        Args:
            url (str): RSS Feed 的请求 URL
            max_retries (int): 最大重试次数，默认 3

        Returns:
            str: 服务端返回的 RSS XML 文本（未经解析的原始字符串）

        Raises:
            requests.RequestException: 当所有重试均失败时抛出
        """
        import time
        last_error = None
        for attempt in range(max_retries):
            try:
                response = self.session.get(url, timeout=30)
                response.raise_for_status()
                return response.text
            except requests.RequestException as e:
                last_error = e
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
        raise last_error

    def save_raw_rss(self, xml_text: str, save_path: str):
        """
        将 RSS Feed 的原始 XML 文本保存到本地文件，便于后续排查问题或离线重放。

        Args:
            xml_text (str): RSS Feed 的原始文本内容
            save_path (str): 本地保存路径（含文件名）
        """
        Path(save_path).write_text(xml_text, encoding="utf-8")

    def parse_rss(self, xml_text: str, journal_config: dict) -> list:
        """
        解析 RSS Feed XML 文本，提取其中每条论文条目的关键信息。

        解析流程：
        1. 使用 feedparser 将 XML 解析为字典结构
        2. 遍历每个 entry（每条 entry 对应一篇论文）
        3. 从 entry 中提取 DOI、标题、链接、日期
        4. 返回 Paper 数据类列表

        Args:
            xml_text (str): RSS Feed 的原始 XML 文本
            journal_config (dict): 与 RSS Feed 对应的期刊配置字典（从数据源 YAML 文件中解析得到），
                                   可用于后续扩展（如按期刊设置不同的 DOI 提取策略）

        Returns:
            list[Paper]: Paper 对象列表，每个对象包含：
                .doi               论文 DOI（可能为 None）
                .title             论文标题
                .url               论文页面链接
                .date              发布日期（YYYY-MM-DD 格式或 None）
        """
        feed = feedparser.parse(xml_text)
        papers = []
        for entry in feed.entries:
            doi = self.extract_doi(entry)

            # 不同的出版社使用不同的日期字段名，按优先级依次尝试
            # published: 部分期刊用这个通用字段
            # prism_publicationdate: PRISM 标准字段（常见于 Nature、Science 等）
            # updated: RSS 规范中的最后更新时间
            dt = entry.get("published") or entry.get("prism_publicationdate") or entry.get("updated")
            if dt:
                # dateutil.parser 能自动识别多种日期格式（ISO、美式、欧式等）
                dt = parser.parse(dt)
                # 统一转换为 YYYY-MM-DD 格式，便于后续数据库存储和比较
                dt = dt.strftime('%Y-%m-%d')

            paper = Paper(
                doi=doi,
                title=clean_extracted_text(entry.get("title", "")) or "",
                url=clean_extracted_text(entry.get("link", "")) or "",
                date=dt,
                article_type=entry.get("dc_type"),
            )
            papers.append(paper)
        return papers

    def extract_doi(self, entry) -> str | None:
        """
        从单条 RSS entry 中提取论文的 DOI 标识符。

        背景：不同出版社在 RSS Feed 中存放 DOI 的字段位置不同，需要逐一尝试：
        1. dc_identifier 字段 → 值为 "doi:10.xxx/yyy" 格式，需要解析冒号后面的部分
        2. prism_doi 字段 → 直接存储纯 DOI 字符串
        3. 都没有 → 返回 None

        Args:
            entry: feedparser 解析后的一条 entry 对象（支持字典式访问）

        Returns:
            str | None: 提取到的 DOI 字符串，或 None 表示未找到
        """
        # 策略1：通过 dc_identifier 字段提取
        # dc_identifier 的值格式通常为 "doi:10.1234/example"，需要去掉 "doi:" 前缀
        if "dc_identifier" in entry:
            value = entry["dc_identifier"]
            if "doi:" in value.lower():
                # 以第一个冒号分割，取后半部分作为纯 DOI
                # 使用 split(":", 1) 防止 DOI 本身包含冒号导致切分错误
                return value.split(":", 1)[1].strip()

        # 策略2：通过 prism_doi 字段提取（PRISM 元数据标准）
        # prism_doi 直接存储纯 DOI，无需额外处理
        if "prism_doi" in entry:
            return entry["prism_doi"]

        # 未找到任何 DOI 信息
        return None


if __name__ == "__main__":
    pass
