"""Shared browser lifecycle, access budgets and metadata helpers."""

import shutil
import time
from contextlib import contextmanager
from pathlib import Path

from parsel import Selector

from browser_backend import launch_browser_backend
from common import clean_extracted_text
from config import CFG
from sources.response_evidence import response_evidence

from . import logger
from .diagnostics import _observe_main_response
from .errors import (
    AccessBudgetExceeded,
    PublisherBotBlock,
    SourceAccessDenied,
    SourceRateLimited,
    check_source_response,
)
from .pages import ArticlePageMixin
from .pdf import PdfDownloadMixin


class BasePublisherScraper(ArticlePageMixin, PdfDownloadMixin):
    """出版商爬虫基类。

    封装了反检测浏览器启动、页面抓取、HTML 保存、
    PDF 下载和浏览器关闭等通用逻辑。子类只需实现 parse_page() 方法即可。

    设计理念：同一个浏览器实例可复用于多个出版商的页面抓取，
    通过持久化 user_data_dir 保留登录态和 Cookie，避免重复登录。

    Attributes:
        user_data_dir (Path): Chromium 持久化数据目录，用于缓存 session/Cookie。
        context:             浏览器上下文。
        page:                浏览器 Page 对象。
        html:                当前页面的 HTML 源码字符串。

    HTTP Fallback 机制：
        部分出版商（如 Nature）的浏览器访问会触发 Fastly Client Challenge 拦截，
        但纯 HTTP 请求（requests / curl_cffi）可正常获取页面。
        子类可通过以下类属性配置回退策略：

        http_fallback_mode (str | None):
            None     — 不使用 HTTP 回退（默认）
            "requests" — 使用 requests 库
            "curl_cffi" — 使用 curl_cffi（TLS 指纹伪造）
        http_fallback_strategy (str):
            "primary"  — 优先尝试 HTTP，失败后降级到浏览器
            "fallback" — 先用浏览器，检测到拦截页面后自动回退 HTTP
    """

    # ── HTTP Fallback 配置（子类可覆盖） ──
    http_fallback_mode: str | None = None
    http_fallback_strategy: str = "fallback"

    # ── Phase C 跳过配置 ──
    # 默认情况下，Phase C 会检查论文是否已有有效 CrossRef 摘要；有摘要时
    # 直接跳过浏览器访问，减少反爬消耗并加速 Pipeline。全局行为由
    # ``source_access.skip_if_crossref_abstract`` 控制，特殊 Publisher 可将此类
    # 属性覆盖为 False，声明页面仍是其唯一可靠元数据来源。
    skip_phase_c_if_crossref_abstract: bool = True

    # Stable publisher PDF endpoints can be downloaded even when the article
    # landing page is blocked. Other publishers retain page-first discovery.

    # ── PDF 下载时是否从文章页提取同域 PDF 链接 ──
    # 仅 APS 需要：其 citation_pdf_url 是 link.aps.org 跨域重定向链接，
    # 需改写为同域 journals.aps.org 直链后才能用 requests 下载。
    # 其他 publisher 关闭，避免误选文章页中的配图下载链接（如 Optica）。
    extract_on_page_pdf_link: bool = False

    # ── Phase C 预热导航 ──
    # 非空时，Phase C 开始抓取该 publisher 前先访问一次域名根路径，
    # 以触发 Cookie 同意（如 AIP 的 Osano consent）并建立会话 Cookie，
    # 避免该 publisher 组内第一篇论文因冷启动拿到"同意壳"空页面而失败。
    # 仅需要的 publisher 覆盖（如 AIP），其他保持 None 以省去预热开销。
    prewarm_url: str | None = None

    def __init__(self, user_data_dir):
        """初始化基础爬虫。

        Args:
            user_data_dir: Chromium 持久化数据目录路径（字符串或 Path）。

        Raises:
            FileNotFoundError: 如果 user_data_dir 目录不存在。
        """
        user_data_dir = Path(user_data_dir)
        if not user_data_dir.is_dir():
            raise FileNotFoundError(f"dir {user_data_dir} does not exist.")

        self.user_data_dir = user_data_dir
        self.context = None
        self.page = None
        self.browser_session = None
        self.browser_backend = None
        # Keep the latest HTML available even when navigation fails before
        # ``fetch_page`` can capture page.content().
        self.html = ""
        self.last_download_diagnostics = {}
        self.last_page_diagnostics = {}
        self.last_prewarm_diagnostics = {}
        self.source_request_count = 0

    def start_browser(self, proxy=None, backend=None):
        """启动用于 Publisher 访问的持久化浏览器。

        通过统一后端适配层创建持久化上下文，自动处理浏览器指纹伪装。

        Args:
            proxy: 可选代理配置字典，格式如 {"server": "http://127.0.0.1:10808"}，
                   用于需要特定区域 IP 的出版商（如 Optica 可能需要美国 IP）。
        """
        selected_backend = backend or getattr(
            CFG, "BROWSER_PRIMARY_BACKEND", "camoufox",
        )
        self.explicit_proxy = proxy
        launch_options = getattr(self, "browser_launch_options", None)
        extra_options = {"launch_options": launch_options} if launch_options else {}
        self.browser_session = launch_browser_backend(
            selected_backend,
            user_data_dir=str(self.user_data_dir),
            headless=False,
            proxy=proxy,
            humanize=True,
            **extra_options,
        )
        self.browser_backend = self.browser_session.backend
        self.context = self.browser_session.context
        self.page = self.context.new_page()

    @contextmanager
    def _access_budget(self, seconds, operation):
        """为嵌套页面操作设置共享截止时间并在退出时恢复。"""
        previous = getattr(self, "_operation_deadline", None)
        previous_limit = getattr(self, "_operation_time_limit", None)
        deadlines = [time.monotonic() + seconds]
        for deadline in (previous, getattr(self, "_paper_deadline", None)):
            if deadline is not None:
                deadlines.append(deadline)
        self._operation_deadline = min(deadlines)
        self._operation_time_limit = (operation, seconds)
        try:
            yield
        finally:
            self._operation_deadline = previous
            self._operation_time_limit = previous_limit

    def _remaining_timeout(self, milliseconds):
        """将单次等待裁剪至剩余预算，不向 Playwright 传入零超时。"""
        deadline = getattr(self, "_operation_deadline", None)
        if deadline is None:
            return milliseconds
        remaining = int((deadline - time.monotonic()) * 1000)
        if remaining <= 0:
            raise AccessBudgetExceeded(*self._operation_time_limit)
        return min(milliseconds, remaining)

    def _navigation_timeout(self):
        """返回受导航上限和共享预算共同约束的超时毫秒数。"""
        return self._remaining_timeout(
            CFG.PUBLISHER_NAVIGATION_TIMEOUT_SECONDS * 1000,
        )

    def _wait_with_budget(self, milliseconds):
        """在剩余预算内等待，预算不足时停止后续访问。"""
        allowed = self._remaining_timeout(milliseconds)
        self.page.wait_for_timeout(allowed)
        if allowed < milliseconds:
            raise AccessBudgetExceeded(*self._operation_time_limit)

    def prewarm(self):
        """在辅助预热预算内建立出版社会话。

        Returns
        -------
        bool
            是否成功完成预热。
        """
        with self._access_budget(
            CFG.PUBLISHER_PREWARM_BUDGET_SECONDS, "Publisher session prewarm",
        ):
            return self._prewarm()

    def _prewarm(self):
        """预热导航到出版社域名根路径，建立 Cookie 同意等会话状态。

        冷启动浏览器后首次访问某些出版社（如 AIP 的 Osano consent）可能
        只返回"同意壳"空页面（无 body、无 citation meta），导致该组第一篇
        论文解析失败。预热访问一次域名根路径可触发并完成同意流程，使后续
        论文抓取正常。

        仅当类属性 ``prewarm_url`` 非空时执行（未配置则 no-op）。
        失败仅记录 warning，不阻断主流程。

        Returns:
            bool: 预热是否成功（未配置时返回 True）。
        """
        self.last_prewarm_diagnostics = {}
        if not self.prewarm_url:
            return True
        try:
            logger.info("Prewarming %s → %s", type(self).__name__, self.prewarm_url)
            self.source_request_count += 1
            with _observe_main_response(self.page, self.last_prewarm_diagnostics.update):
                response = self.page.goto(
                    self.prewarm_url, wait_until="domcontentloaded",
                    timeout=self._navigation_timeout(),
                )
            self.last_prewarm_diagnostics.update(response_evidence(response))
            check_source_response(response)
            self._wait_with_budget(15000)
            self.html = self.page.content()
            if self._is_cf_challenge_page(self.html, self.page.title()):
                raise PublisherBotBlock("Bot block: publisher verification page")
            logger.info("Prewarm done for %s", type(self).__name__)
            return True
        except (SourceRateLimited, SourceAccessDenied, PublisherBotBlock):
            raise
        except Exception as exc:
            logger.warning(
                "Publisher session prewarm failed for %s (time limit: %s s): %s",
                type(self).__name__, CFG.PUBLISHER_PREWARM_BUDGET_SECONDS, exc,
            )
            return False

    # ──────────────────────────────────────────────────────────
    # HTTP Fallback 机制
    # ──────────────────────────────────────────────────────────

    def article_citation_doi(self):
        """Read the article DOI advertised by the current HTML, if any."""
        return self._extract_meta(Selector(text=self.html or ""), "citation_doi")

    @staticmethod
    def _extract_meta(sel, name: str) -> str:
        """从 ``<meta name="...">`` 标签提取 content 属性值。

        Args:
            sel:  parsel Selector。
            name: meta 标签的 name 属性值。

        Returns:
            str: content 内容；标签缺失时返回空字符串。
        """
        return clean_extracted_text(
            sel.css(f'meta[name="{name}"]::attr(content)').get()
        ) or ""

    @staticmethod
    def _extract_meta_all(sel, name: str) -> list:
        """从 ``<meta name="...">`` 标签提取全部 content 属性值。

        用于多值字段（如 citation_author 的多个作者）。

        Args:
            sel:  parsel Selector。
            name: meta 标签的 name 属性值。

        Returns:
            list[str]: 全部 content 值。
        """
        return [clean_extracted_text(value) or ""
                for value in sel.css(f'meta[name="{name}"]::attr(content)').getall()]

    @staticmethod
    def _extract_attr(sel, css_selector: str) -> str:
        """从自定义 CSS 选择器提取单个属性值。

        用于带附加属性过滤的 meta 提取（如 Science 的
        ``meta[name="dc.Identifier"][scheme="doi"]``）。

        Args:
            sel:          parsel Selector。
            css_selector: 完整 CSS 选择器（含 ``::attr(...)``）。

        Returns:
            str: 提取值；缺失时返回空字符串。
        """
        return clean_extracted_text(sel.css(css_selector).get()) or ""

    @staticmethod
    def _extract_canonical_url(sel) -> str:
        """从 ``<link rel="canonical">`` 提取标准 URL。

        Args:
            sel: parsel Selector。

        Returns:
            str: canonical URL；缺失时返回空字符串。
        """
        return sel.css('link[rel="canonical"]::attr(href)').get() or ""

    @staticmethod
    def _join_texts(parts) -> str:
        """拼接多个文本片段为单个字符串。

        去除每个片段的首尾空白、过滤空片段后，用单个空格连接。

        Args:
            parts: 文本片段列表。

        Returns:
            str: 拼接后的文本。
        """
        return " ".join(p.strip() for p in parts if p.strip())

    @staticmethod
    def _clean_abstract_text(text: str) -> str:
        """清理摘要文本：压缩多个空白字符为单个空格。

        Args:
            text: 原始摘要文本。

        Returns:
            str: 清理后的摘要文本；空文本返回空字符串。
        """
        return clean_extracted_text(text) or ""

    def parse_page(self):
        """解析页面 HTML，提取论文元数据。

        这是一个抽象方法，每个子类必须重写以适配不同出版商的页面结构。

        Returns:
            Paper: 包含提取的元数据的 Paper 实例。

        Raises:
            NotImplementedError: 基类未实现，子类必须重写。
        """
        raise NotImplementedError("parse_page method is defined by each child class.")

    def _has_accepted_paper_badge(self):
        return False

    def close(self):
        """关闭浏览器上下文并清理持久化 profile 数据。

        释放浏览器相关资源（进程、网络连接等），
        同时清理持久化 Session 数据目录，避免 data/session_cached/
        目录无限膨胀（单个 publisher 的 Chromium profile 可达数百 MB）。

        后端 session 负责按各自约定关闭 context、管理器和浏览器进程。
        """
        try:
            if self.browser_session:
                self.browser_session.close()
            elif hasattr(self, 'context') and self.context:
                self.context.close()
        except Exception:
            pass
        finally:
            self.browser_session = None
            self.context = None
            self.page = None
        if (not getattr(self, "preserve_profile", False)
                and self.user_data_dir and self.user_data_dir.exists()):
            shutil.rmtree(self.user_data_dir, ignore_errors=True)
