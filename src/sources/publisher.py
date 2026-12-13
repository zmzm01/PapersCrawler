"""
学术出版商论文元数据爬取模块。

本模块通过可配置的反检测浏览器驱动 Playwright，结合 parsel 选择器，从 7 种主流
学术出版商的网页中提取论文元数据（标题、作者、DOI、摘要、期刊、日期、PDF链接等）。

支持的出版商（对应 7 个 Scraper 子类）：
    - APS (Physical Review 系列)        → APSScraper
    - Nature (Nature 系列)              → NatureScraper
    - Science (Science 系列)            → ScienceScraper
    - Cambridge (剑桥大学出版社)        → CambridgeScraper
    - AIP (American Institute of Physics) → AIPScraper
    - IOP (Institute of Physics)        → IOPScraper
    - Optica (OSA/Optica Publishing)    → OpticaScraper

Cloudflare 反爬对抗策略：
    浏览器后端自动处理指纹伪装，无需手动注入反检测 JS。
    页面加载后等待 5 秒（fetch_page 中的 wait_for_timeout），给 Cloudflare
    Challenge 足够时间自动通过。

类继承层次：
    BasePublisherScraper          ← 基类，封装浏览器启动/关闭、页面抓取/保存
        ├── APSScraper           ← APS 期刊解析器
        ├── NatureScraper        ← Nature 期刊解析器（含 News/Podcast 等过滤）
        ├── ScienceScraper       ← Science 期刊解析器（含非 research-article 过滤）
        ├── CambridgeScraper      ← Cambridge 期刊解析器
        ├── AIPScraper           ← AIP 期刊解析器
        ├── IOPScraper           ← IOP 期刊解析器
        └── OpticaScraper        ← Optica 期刊解析器

异常类：
    PageParseError       ← 页面解析通用异常（如 HTML 文件不存在、页面结构变化）
    NonResearchPageError   ← Nature/Science 页面不是论文文章时抛出（如 News/Podcast）

使用流程：
    1. 实例化对应 Scraper，传入浏览器缓存目录。
    2. 调用 start_browser 启动浏览器（可选 proxy）。
    3. 调用 fetch_page 加载目标 URL 或本地 HTML 文件。
    4. 调用 parse_page 提取 Paper 元数据。
    5. 调用 close 关闭浏览器。
"""

import base64
import re
import json
import time
import logging
import shutil
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import requests as py_requests
from parsel import Selector
from browser_backend import launch_browser_backend

from common import Paper, clean_extracted_text
from article_evidence import _aps_data, _aps_doi, _page_dois, _science_article, _section_labels
from config import RAW_PAGE_DIR, CFG
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from sources.response_evidence import response_evidence
from sources.retry import retry_after_seconds


def _diagnostic_url(url):
    if not isinstance(url, str) or not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1],
                       parts.path, "", ""))


def _has_aps_accepted_badge(selector):
    if _aps_data(selector).get("pageType") == "accepted_paper":
        return True
    badges = selector.css("li.article-feature-tag")
    return any(
        " ".join(badge.xpath("string(.)").get(default="").split()).casefold()
        == "accepted paper"
        for badge in badges
    )


@contextmanager
def _observe_main_response(page, update):
    def responded(response):
        try:
            request = response.request
            if request.is_navigation_request() and request.frame == page.main_frame:
                fields = response_evidence(response)
                if fields:
                    update(fields)
        except Exception:
            # A redirect can invalidate the frame before Playwright reports it.
            return

    subscribe = getattr(page, "on", None)
    subscribed = False
    try:
        if callable(subscribe):
            subscribe("response", responded)
            subscribed = True
    except Exception:
        logging.getLogger(__name__).debug("Could not observe source response", exc_info=True)
    try:
        yield
    finally:
        if subscribed:
            try:
                page.remove_listener("response", responded)
            except Exception:
                logging.getLogger(__name__).debug("Could not remove response observer", exc_info=True)


@contextmanager
def _observe_pdf_prewarm(page):
    started = time.monotonic()
    pending = {}
    failures = Counter()
    document = {}

    def group(request):
        return (urlsplit(_diagnostic_url(request.url) or "").hostname or "",
                request.resource_type)

    def requested(request):
        if not request.is_navigation_request():
            pending[request] = group(request)

    def finished(request):
        pending.pop(request, None)

    def failed(request):
        resource = pending.pop(request, None)
        if resource is not None:
            failures[resource] += 1

    def responded(response):
        request = response.request
        try:
            if request.is_navigation_request() and request.frame == page.main_frame:
                document.update(
                    document_http_status=response.status,
                    document_response_ms=round((time.monotonic() - started) * 1000),
                )
        except Exception:
            # Playwright can report a navigation before its frame exists.
            pass

    def snapshot():
        # Copy request counts before querying the browser, which can dispatch
        # further network events while evaluating the ready state.
        result = dict(document)
        for key, counts in (("pending", Counter(pending.values())),
                            ("failed", failures)):
            result[key] = [
                {"host": host, "type": kind, "count": count}
                for (host, kind), count in counts.most_common(10)
            ]
        result["page_url"] = _diagnostic_url(page.url)
        try:
            result["ready_state"] = page.locator(":root").evaluate(
                "() => document.readyState", timeout=250,
            )
        except Exception:
            result["ready_state"] = None
        return result

    handlers = (("request", requested), ("requestfinished", finished),
                ("requestfailed", failed), ("response", responded))
    registered = []
    try:
        for name, handler in handlers:
            page.on(name, handler)
            registered.append((name, handler))
        yield snapshot
    finally:
        for name, handler in registered:
            page.remove_listener(name, handler)


# ──────────────────────────────────────────────────────────
# Paper 数据类：封装一篇论文的所有元数据
# ──────────────────────────────────────────────────────────




# ──────────────────────────────────────────────────────────
# 基础 Scraper 类：封装浏览器生命周期和通用操作
# ──────────────────────────────────────────────────────────

class AccessBudgetExceeded(TimeoutError):
    """页面访问已耗尽共享时间预算。"""

    def __init__(self, operation: str, seconds: int):
        super().__init__(f"{operation} timed out (time limit: {seconds} s)")


class SourceRateLimited(RuntimeError):
    """A publisher responded with HTTP 429 and an optional Retry-After."""

    def __init__(self, retry_after):
        super().__init__("Publisher HTTP 429")
        seconds = retry_after_seconds(retry_after)
        self.seconds = max(1, seconds) if seconds is not None else 3600


class PublisherBotBlock(RuntimeError):
    """A publisher returned a human verification or access block page."""


class SourceAccessDenied(RuntimeError):
    """A source denied access or required a login."""


def _check_rate_limit(response):
    """Propagate an explicit 429 before other network fallbacks run."""
    if response is None:
        return
    status = getattr(response, "status", getattr(response, "status_code", None))
    if status == 429:
        headers = getattr(response, "headers", {}) or {}
        raise SourceRateLimited(headers.get("retry-after") or headers.get("Retry-After"))


def check_source_response(response):
    """Raise a typed error for rate limits, explicit challenges or access denial."""
    _check_rate_limit(response)
    if response is None:
        return
    headers = {
        name.lower(): value
        for name, value in (getattr(response, "headers", {}) or {}).items()
    }
    if headers.get("cf-mitigated", "").strip().lower() == "challenge":
        raise PublisherBotBlock("Publisher returned a challenge response")
    status = getattr(response, "status", getattr(response, "status_code", None))
    if status in (401, 403):
        raise SourceAccessDenied(f"Publisher HTTP {status}")
    url = getattr(response, "url", "")
    if isinstance(url, str):
        path = urlsplit(url).path.rstrip("/").lower()
        if path.endswith(("/login", "/signin", "/sign-in")):
            raise SourceAccessDenied("Publisher login required")


class BasePublisherScraper:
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
        logger = logging.getLogger(__name__)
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

    def _http_proxy_url(self):
        """Return the browser's explicit route as an HTTP client proxy URL."""
        proxy = getattr(self, "explicit_proxy", None)
        if not proxy:
            return None
        server = proxy["server"]
        if not proxy.get("username"):
            return server
        parts = urlsplit(server)
        username = quote(proxy["username"], safe="")
        password = quote(proxy.get("password", ""), safe="")
        return urlunsplit(parts._replace(netloc=f"{username}:{password}@{parts.netloc}"))

    def _http_fetch(self, url: str, timeout_sec: int = 30) -> bool:
        """通过纯 HTTP 请求获取页面 HTML（绕过浏览器 Client Challenge）。

        根据 ``http_fallback_mode`` 选择后端：
        - "requests": 标准 HTTP 请求（适用于 Nature 等无 TLS 指纹检测的站点）
        - "curl_cffi": 带浏览器 TLS 指纹伪造的请求（适用于 IOP 等需要 TLS 指纹的站点）

        Args:
            url:        目标页面 URL。
            timeout_sec: HTTP 请求超时（秒），默认 30。

        Returns:
            bool: 成功获取并设置 self.html 返回 True，失败返回 False。
        """
        logger = logging.getLogger(__name__)
        if self.http_fallback_mode == "requests":
            try:
                session = py_requests.Session()
                # The article's explicit route applies to its HTTP transport as well.
                session.trust_env = False
                proxy_url = self._http_proxy_url()
                if proxy_url:
                    session.proxies.update({"http": proxy_url, "https": proxy_url})
                self.source_request_count += 1
                resp = session.get(
                    url, timeout=timeout_sec, headers={
                        "User-Agent": (
                            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                        ),
                        "Accept": (
                            "text/html,application/xhtml+xml,"
                            "application/xml;q=0.9,*/*;q=0.8"
                        ),
                        "Accept-Language": "en-US,en;q=0.9",
                    },
                )
                return self._accept_http_page_response(resp, url, "requests")
            except (SourceRateLimited, SourceAccessDenied, PublisherBotBlock):
                raise
            except Exception as exc:
                logger.debug("HTTP fallback (requests) failed: %s", exc)
                return False

        elif self.http_fallback_mode == "curl_cffi":
            try:
                from curl_cffi import CurlOpt, requests as curl_req
                proxy_url = self._http_proxy_url()
                with curl_req.Session(
                    trust_env=False,
                    curl_options={CurlOpt.PROXY: proxy_url or "", CurlOpt.NOPROXY: ""},
                ) as session:
                    self.source_request_count += 1
                    resp = session.get(url, impersonate="chrome", timeout=timeout_sec)
                return self._accept_http_page_response(resp, url, "curl_cffi")
            except (SourceRateLimited, SourceAccessDenied, PublisherBotBlock):
                raise
            except ImportError:
                logger.warning("HTTP fallback (curl_cffi) requires 'curl_cffi' package, falling back to browser")
                return False
            except Exception as exc:
                logger.debug("HTTP fallback (curl_cffi) failed: %s", exc)
                return False

        return False

    def _accept_http_page_response(self, response, url, transport):
        """Record HTTP page evidence and reject successful CAPTCHA responses."""
        self.last_page_diagnostics = {
            "transport": transport,
            "response": response_evidence(response),
        }
        _check_rate_limit(response)
        self.html = response.text
        title = Selector(text=self.html).css("title").xpath("string()").get() or ""
        self.page_url = response.url
        blocked = self._is_bot_page(self.html, title)
        self.last_page_diagnostics.update({
            "requested_url": url,
            "final_url": response.url,
            "http_status": response.status_code,
            "content_type": response.headers.get("Content-Type", ""),
            "title": title,
            "failure_kind": "bot_block" if blocked else None,
        })
        if getattr(self, "_page_readiness", None) is not None:
            check_source_response(response)
            if blocked:
                raise PublisherBotBlock("Bot block: publisher verification page")
        response.raise_for_status()
        logger = logging.getLogger(__name__)
        if blocked:
            logger.info(
                "HTTP fallback (%s) rejected bot page: status=%s title=%s "
                "final_url=%s", transport, response.status_code, title[:80],
                response.url.split("?", 1)[0],
            )
            return False
        logger.info("HTTP fallback (%s) OK: %s", transport, url[:80])
        return True

    def _is_bot_page(self, html: str, title: str = "") -> bool:
        """检测页面是否为反爬拦截页（而非正常内容页）。

        Args:
            html:  页面 HTML 源码。
            title: 页面标题（可选，用于标题级别检测）。

        Returns:
            bool: 是拦截页返回 True，否则返回 False。
        """
        selector = Selector(text=html or "")
        if not title and html:
            title = selector.css("title").xpath("string()").get() or ""
        if ("_cf_chl_opt" not in html.lower() and "cf-browser-verification" not in html.lower()
                and _science_article(selector, title)):
            return False
        # Real articles can mention challenges or embed CAPTCHA widgets for
        # login forms. Citation metadata distinguishes them from block pages.
        if (
            selector.css('meta[name="citation_doi"]::attr(content)').get()
            and selector.css('meta[name="citation_title"]::attr(content)').get()
        ):
            return False
        title_lower = title.lower() if title else ""
        html_lower = html.lower() if html else ""
        # 从标题检测
        if any(kw in title_lower for kw in [
            "client challenge", "challenge", "captcha", "blocked",
            "access denied", "attention required", "just a moment",
        ]):
            return True
        # 从 HTML 内容检测
        if any(kw in html_lower for kw in [
            "cf-browser-verification", "challenge-platform",
            "_cf_chl_opt", "g-recaptcha",
        ]):
            return True
        return False

    def _is_cf_challenge_page(self, html: str, title: str = "") -> bool:
        """检测页面是否为 Cloudflare Challenge 拦截页（区别于正常文章页）。

        真实文章页也会内嵌 cf-turnstile / challenge-platform 脚本，因此这里只检查
        挑战页特有的结构标记（cf-chl-widget / _cf_chl_opt / challenge-error-text /
        验证文案），避免误判。用于 fetch_page 的 reload 恢复流程。

        Args:
            html:  页面 HTML 源码。
            title: 页面标题（可选，用于标题级别检测）。

        Returns:
            bool: 是 Cloudflare challenge 页返回 True，否则返回 False。
        """
        title_lower = title.lower() if title else ""
        html_lower = html.lower() if html else ""
        if any(kw in title_lower for kw in [
            "请稍候", "just a moment", "attention required",
        ]):
            return True
        if any(kw in html_lower for kw in [
            "cf-chl-widget", "_cf_chl_opt", "challenge-error-text",
            "正在进行安全验证", "验证成功",
        ]):
            return True
        return False

    # ──────────────────────────────────────────────────────────
    # 通用元数据提取 Helper（各 parse_page 复用）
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

    def fetch_page(self, url=None, html_path=None, timeout=8000):
        """在单篇共享预算内获取页面，兼容本地 HTML 读取。

        Parameters
        ----------
        url : str, optional
            论文页面 URL。
        html_path : str or Path, optional
            本地 HTML 文件。
        timeout : int, optional
            导航完成后的等待毫秒数，会裁剪至剩余预算。
        """
        self.html = ""
        self.last_page_diagnostics = {}
        if url:
            self.page_url = url
        self._navigation_origin_url = (
            getattr(self.page, "url", None) if url else None
        )
        try:
            with self._access_budget(
                getattr(self, "_page_attempt_seconds", CFG.PUBLISHER_PAPER_BUDGET_SECONDS),
                "Publisher article page access",
            ):
                return self._fetch_page(url, html_path, timeout)
        except Exception:
            # Capture only this attempt's page, never a previous paper's HTML.
            if url:
                self.html = self._get_snapshot_html()
            raise

    def _fetch_ready_article(self, readiness, url):
        """Watch the main document from navigation through article readiness."""
        rejected = None
        self.last_page_diagnostics = {"transport": "browser"}

        def note_response(response):
            fields = response_evidence(response)
            if fields:
                if self.last_page_diagnostics.get("response", {}).get("login_redirect"):
                    fields["login_redirect"] = True
                self.last_page_diagnostics["response"] = fields

        def on_response(response):
            nonlocal rejected
            request = response.request
            if not request.is_navigation_request():
                return
            try:
                if request.frame == self.page.main_frame:
                    note_response(response)
                    check_source_response(response)
            except (SourceRateLimited, PublisherBotBlock, SourceAccessDenied) as error:
                rejected = error
            except Exception:
                # Frame information can disappear during a redirect.
                return

        def check_rejected():
            if rejected is not None:
                raise rejected

        self.page.on("response", on_response)
        try:
            for attempt in range(2):
                try:
                    navigation_timeout = self._navigation_timeout()
                    navigation_started = time.monotonic()
                    self.source_request_count += 1
                    response = self.page.goto(
                        url, wait_until="commit", timeout=navigation_timeout,
                    )
                except AccessBudgetExceeded:
                    raise
                except Exception as error:
                    check_rejected()
                    for marker in (
                        "ERR_PROXY_CONNECTION_FAILED", "ERR_TUNNEL_CONNECTION_FAILED",
                        "NS_ERROR_PROXY_CONNECTION_REFUSED", "NS_ERROR_UNKNOWN_PROXY_HOST",
                    ):
                        if marker in str(error):
                            raise ArticleNavigationError(
                                f"Proxy connection failed (stage=navigation code={marker})"
                            ) from error
                    transient = isinstance(error, (TimeoutError, PlaywrightTimeoutError))
                    transient = transient or any(marker in str(error) for marker in (
                        "NS_ERROR_ABORT", "NS_ERROR_NET_RESET", "ERR_CONNECTION_RESET",
                        "ERR_TIMED_OUT", "ERR_ABORTED",
                    ))
                    if attempt or not transient:
                        if isinstance(error, (TimeoutError, PlaywrightTimeoutError)):
                            elapsed = round((time.monotonic() - navigation_started) * 1000)
                            raise ArticleNavigationTimeout(
                                f"Article navigation timed out (stage=navigation "
                                f"attempt={attempt + 1} elapsed_ms={elapsed} "
                                f"timeout_ms={navigation_timeout})"
                            ) from error
                        raise ArticleNavigationError("Article main document did not load") from error
                    continue
                check_rejected()
                note_response(response)
                check_source_response(response)
                status = getattr(response, "status", None)
                if isinstance(status, int) and status >= 400:
                    raise PageParseError(f"Publisher HTTP {status}")
                break

            while True:
                check_rejected()
                try:
                    self._remaining_timeout(1)
                except AccessBudgetExceeded as error:
                    raise PageParseError("Target article fields unavailable after document commit") from error
                try:
                    self.html = self.page.content()
                    self.page_url = self.page.url
                    title = self.page.title()
                except Exception as error:
                    if not any(fragment in str(error).lower() for fragment in (
                        "execution context was destroyed", "page is navigating",
                        "frame was detached", "changing the content",
                    )):
                        raise
                else:
                    check_rejected()
                    if self._is_bot_page(self.html, title):
                        raise PublisherBotBlock("Bot block: publisher verification page")
                    result = readiness()
                    if result is not None:
                        return result
                try:
                    self._wait_with_budget(1000)
                except AccessBudgetExceeded as error:
                    raise PageParseError("Target article fields unavailable after document commit") from error
        finally:
            self.page.remove_listener("response", on_response)

    def _ready_http_page(self, readiness, url):
        """Try the configured HTTP transport without changing the access route."""
        if self._http_fetch(url, timeout_sec=self._remaining_timeout(30000) / 1000):
            return readiness()
        return None

    def _fetch_page(self, url=None, html_path=None, timeout=8000):
        """获取论文页面 HTML 源码。

        支持两种模式：
        1. 在线模式：提供 url，通过浏览器访问并获取页面 HTML。
           若子类配置了 HTTP Fallback（http_fallback_mode），按策略执行：
           - "primary": 先尝试 HTTP 请求，失败后降级到浏览器。
           - "fallback": 先用浏览器，检测到拦截页后自动回退 HTTP。
        2. 离线模式：提供 html_path，从本地已保存的 HTML 文件读取内容。

        在线模式下会先等待 DOM 加载完成（domcontentloaded），
        再额外等待 timeout 毫秒，以确保 Cloudflare Challenge 等 JS 重定向
        或验证流程完成后再获取页面内容。

        Args:
            url:       论文页面 URL（在线模式）。
            html_path: 本地 HTML 文件路径（离线模式）。
            timeout:   URL 加载后额外等待时间（毫秒），默认 8000ms，
                        用于等待 Cloudflare Challenge 自动通过。

        Raises:
            PageParseError: 如果提供了 html_path 但文件不存在。
        """
        readiness = getattr(self, "_page_readiness", None)
        if url and readiness is not None:
            if self.http_fallback_mode and self.http_fallback_strategy == "primary":
                result = self._ready_http_page(readiness, url)
                if result is not None:
                    return result
            return self._fetch_ready_article(readiness, url)
        if url:
            self.page_url = url

            # ── 策略 "primary": 先 HTTP，失败再走浏览器 ──
            if self.http_fallback_mode and self.http_fallback_strategy == "primary":
                if self._http_fetch(
                    url, timeout_sec=self._remaining_timeout(max(timeout, 30000)) / 1000,
                ):
                    if not self._is_bot_page(self.html):
                        if readiness is None:
                            return
                        result = readiness()
                        if result is not None:
                            return result
                    # HTTP 返回的是 bot/拦截页，继续降级走浏览器
                    logging.getLogger(__name__).info(
                        "HTTP primary fetch returned a bot page, "
                        "falling back to browser..."
                    )
                # HTTP 失败或拿到拦截页，降级到浏览器

            # ── 浏览器导航（原有逻辑） ──
            try:
                response = self.page.goto(
                    url, wait_until="domcontentloaded",
                    timeout=self._navigation_timeout(),
                )
            except Exception:
                # Navigation may be interrupted by fast 302 redirect (e.g. APS
                # link.aps.org → journals.aps.org).  Retry with final URL.
                self._wait_with_budget(3000)
                try:
                    retry_url = self.page.url
                    if (
                        retry_url == self._navigation_origin_url
                        or not isinstance(retry_url, str)
                        or not retry_url.startswith(("http://", "https://"))
                    ):
                        retry_url = url
                    response = self.page.goto(
                        retry_url, wait_until="domcontentloaded",
                        timeout=self._navigation_timeout(),
                    )
                except Exception as e2:
                    # 浏览器完全失败 → 尝试 HTTP fallback 兜底
                    if self.http_fallback_mode and self.http_fallback_strategy == "fallback":
                        if self._http_fetch(
                            url, timeout_sec=self._remaining_timeout(max(timeout, 30000)) / 1000,
                        ):
                            if readiness is None:
                                return
                            result = readiness()
                            if result is not None:
                                return result
                    self._save_error_html(url, "goto_retry_failed")
                    raise PageParseError(
                        f"Navigation failed after retry: {e2}"
                    ) from e2
            _check_rate_limit(response)

            # 等待 timeout ms，给 Cloudflare Challenge 足够时间自动通过
            self._wait_with_budget(timeout)
            self.html = self.page.content()

            # ── Cloudflare Challenge reload 恢复 ──
            # challenge 页加载时 cf_clearance cookie 已写入持久化 context，
            # 但页面可能卡在「请稍候…」等验证结果。此时 reload 会用该 cookie
            # 直接放行拿到真实页面。若只重复 goto 同一 URL 会一直卡在 challenge。
            logger = logging.getLogger(__name__)
            reload_remaining = CFG.PUBLISHER_CHALLENGE_MAX_RELOADS
            while reload_remaining > 0 and self._is_cf_challenge_page(
                self.html, self.page.title()
            ):
                logger.info(
                    "Cloudflare challenge page detected, reloading "
                    "(%d remaining, title=%s)...",
                    reload_remaining, self.page.title()[:60],
                )
                try:
                    self.page.reload(
                        wait_until="domcontentloaded",
                        timeout=self._navigation_timeout(),
                    )
                except Exception as e3:
                    logger.warning("Reload failed: %s", e3)
                    break
                # reload 后轮询等待页面放行（而非固定空睡 RELOAD_WAIT_MS）：
                # 每 10s 检查一次 challenge 是否已清除，页面提前放行则提前退出，
                # 最坏等到截止时间（默认 45s）。
                deadline = (
                    time.monotonic()
                    + CFG.PUBLISHER_CHALLENGE_RELOAD_WAIT_MS / 1000
                )
                while time.monotonic() < deadline:
                    self._wait_with_budget(10000)
                    self.html = self.page.content()
                    if not self._is_cf_challenge_page(self.html, self.page.title()):
                        break
                reload_remaining -= 1

            # ── 策略 "fallback": 浏览器拿到拦截页 → 回退 HTTP ──
            if self.http_fallback_mode and self.http_fallback_strategy == "fallback":
                title = self.page.title()
                if self._is_bot_page(self.html, title):
                    logger = logging.getLogger(__name__)
                    logger.info(
                        "Bot page detected (title=%s), trying HTTP fallback...",
                        title[:60],
                    )
                    browser_html = self.html
                    if self._http_fetch(
                        url, timeout_sec=self._remaining_timeout(max(timeout, 30000)) / 1000,
                    ):
                        return
                    # HTTP fallback 也失败，保留浏览器拿到的 HTML
                    self.html = browser_html
                    logger.warning("HTTP fallback also failed, using browser HTML")

        elif html_path:
            html_path = Path(html_path)
            if not html_path.exists():
                raise PageParseError(f"HTML file {html_path} does not exist.")
            with open(html_path, "r", encoding="utf-8") as f:
                self.html = f.read()
        else:
            raise ValueError(
                "fetch_page: url 与 html_path 不能同时为空，必须提供至少一个。"
            )

    def parse_page(self):
        """解析页面 HTML，提取论文元数据。

        这是一个抽象方法，每个子类必须重写以适配不同出版商的页面结构。

        Returns:
            Paper: 包含提取的元数据的 Paper 实例。

        Raises:
            NotImplementedError: 基类未实现，子类必须重写。
        """
        raise NotImplementedError("parse_page method is defined by each child class.")

    def save_page(self, path):
        """保存当前页面的 HTML 内容到本地文件。

        用于调试或离线解析：首次在线抓取后保存 HTML，后续可直接用 fetch_page
        的离线模式加载，避免重复请求。

        Args:
            path: 保存路径（字符串）。
        """
        # 优先使用 self.html（fetch_page 设置的、与 parse_page 解析的同一份），
        # 保证在线/离线模式下保存的内容一致；浏览器存在时兜底读取 page.content()。
        html = self._get_snapshot_html()
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)

    def _get_snapshot_html(self) -> str:
        """Return cached page HTML without reading a closed Playwright page.

        Returns
        -------
        str
            Cached or live page HTML. An empty string is returned when no
            content is available or the page/context has already closed.
        """
        cached_html = getattr(self, "html", "") or ""
        if cached_html:
            return cached_html

        page = getattr(self, "page", None)
        if page is None:
            return ""

        try:
            is_closed = getattr(page, "is_closed", None)
            if callable(is_closed) and is_closed():
                return ""
            origin_url = getattr(self, "_navigation_origin_url", None)
            if (
                origin_url is not None
                and page.url == origin_url
                and page.url != getattr(self, "page_url", None)
            ):
                return ""
            return page.content() or ""
        except Exception as snapshot_err:
            # A navigation error can close the Playwright event loop before
            # Phase C performs its final diagnostic save. Preserve the
            # original navigation exception and treat missing HTML as a
            # diagnostic limitation instead of emitting a secondary warning.
            logging.getLogger(__name__).debug(
                "Page HTML unavailable for error snapshot: %s",
                snapshot_err,
            )
            return ""

    def _save_error_html(self, url_or_doi: str, tag: str = "") -> bool:
        """保存出错时的页面 HTML 快照到 data/raw/page/ 目录。

        用于诊断抓取失败原因（Cloudflare 拦截、页面结构变更、网络超时等）。
        文件命名格式: error_{safe_name}[_{safe_tag}]_{timestamp}.html
        url_or_doi 和 tag 中的特殊字符（/ 等）会被替换为 _ 以确保文件名合法。

        Args:
            url_or_doi: 论文 URL 或 DOI，用于生成文件名标识。
            tag:        错误标签（如 "goto_retry_failed"），追加在文件名中。

        Returns:
            bool: 保存成功返回 True，失败返回 False。
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_name = re.sub(r'[^\w\-]', '_', url_or_doi)[:60]
        safe_tag = re.sub(r'[^\w\-]', '_', tag)[:40] if tag else ""
        tag_part = f"_{safe_tag}" if safe_tag else ""
        filename = f"error_{safe_name}{tag_part}_{timestamp}.html"
        error_dir = RAW_PAGE_DIR / "error"
        error_dir.mkdir(parents=True, exist_ok=True)
        save_path = error_dir / filename
        try:
            html = self._get_snapshot_html()
            if not html:
                logging.getLogger(__name__).debug(
                    "No page HTML available for error snapshot: %s",
                    url_or_doi,
                )
                return False
            save_path.write_text(html, encoding="utf-8")
            logger = logging.getLogger(__name__)
            logger.info(f"Error HTML saved to {save_path}")
            return True
        except Exception as save_err:
            logger = logging.getLogger(__name__)
            logger.warning(f"Failed to save error HTML: {save_err}")
            return False

    @staticmethod
    def _is_pdf_bytes(data: bytes | None) -> bool:
        """判断字节流是否为有效的 PDF 文件头。

        Args:
            data: 待检测的字节流。

        Returns:
            bool: 是 PDF 返回 True。
        """
        return bool(data and data[:5] == b"%PDF-")

    def _cache_html_response(self, body, content_type=""):
        """Cache an HTML response body for a later diagnostic snapshot.

        Parameters
        ----------
        body : bytes or str or None
            Response body returned by a PDF transport attempt.
        content_type : str, optional
            Response content type, used to avoid caching arbitrary binary data.
        """
        if not body or self._is_pdf_bytes(body if isinstance(body, bytes) else None):
            return
        if isinstance(body, str):
            text = body
        else:
            content_type_lower = str(content_type or "").lower()
            body_prefix = body.lstrip()[:100].lower()
            if "html" not in content_type_lower and not body_prefix.startswith(
                (b"<html", b"<!doctype html")
            ):
                return
            text = body.decode("utf-8", errors="replace")
        self.html = text

    def _record_pdf_transport(self, **details):
        preflight = self.last_download_diagnostics.get("preflight")
        for field in ("requested_url", "final_url"):
            if field in details:
                details[field] = _diagnostic_url(details[field])
        self.last_download_diagnostics = details
        if preflight is not None:
            self.last_download_diagnostics["preflight"] = preflight

    def _check_pdf_response(self, response):
        """Stop automated PDF transport fallback on a source access decision."""
        fields = response_evidence(response)
        if fields:
            self.last_download_diagnostics["response"] = fields
        if getattr(self, "_download_deadline", None) is not None:
            check_source_response(response)
        else:
            _check_rate_limit(response)

    def _mark_pdf_request(self):
        self.source_request_count += 1
        preflight = self.last_download_diagnostics.get("preflight")
        if preflight is not None:
            preflight["pdf_request_sent"] = True

    def _http_get_with_cookies(self, pdf_url: str, page_url: str | None,
                               ua: str, timeout_sec: int = 120) -> bytes | None:
        """一级：requests + 浏览器 cookies 直接下载。

        复用浏览器 context 中已写入的反爬 cookie（如 Cloudflare
        cf_clearance），最快且能绕过 CSP/JS 检测。这是绝大多数
        publisher（AIP/APS/Nature/Cambridge/IOP/Science）的主力路径。

        Args:
            pdf_url:  PDF 下载链接。
            page_url: 论文页面 URL，作为 Referer。
            ua:       浏览器 User-Agent。
            timeout_sec: requests 下载超时时间（秒），默认 120。

        Returns:
            bytes: PDF 字节流，失败返回 None。
        """
        logger = logging.getLogger(__name__)
        try:
            cookies = self.context.cookies()
            session = py_requests.Session()
            # Ignore ambient proxies; only an explicit source route (Optica)
            # may override institutional access.
            session.trust_env = False
            for c in cookies:
                # requests 的 cookie 需要 domain 与目标主机匹配才会发送；
                # domain 为空的 cookie 设置后也不会生效，直接跳过。
                if not c.get("domain"):
                    continue
                session.cookies.set(
                    c["name"], c["value"],
                    domain=c["domain"], path=c.get("path") or "/",
                )
            session.headers.update({
                "User-Agent": ua,
                "Referer": page_url or "",
            })
            proxy_url = self._http_proxy_url()
            if proxy_url:
                session.proxies.update({"http": proxy_url, "https": proxy_url})
            self._mark_pdf_request()
            resp = session.get(pdf_url, timeout=timeout_sec)
            self._record_pdf_transport(
                route="requests_proxy" if proxy_url else "requests_direct",
                requested_url=pdf_url, final_url=resp.url,
                http_status=resp.status_code,
                content_type=resp.headers.get("Content-Type", ""),
            )
            self._cache_html_response(
                resp.content, resp.headers.get("Content-Type", ""),
            )
            self._check_pdf_response(resp)
            resp.raise_for_status()
            return resp.content
        except (SourceRateLimited, SourceAccessDenied, PublisherBotBlock):
            raise
        except Exception as err:
            logger.debug(f"HTTP download failed ({err})")
            return None
    def _context_request_get(self, pdf_url: str, page_url: str | None,
                             timeout: int = 60000) -> bytes | None:
        """二级：Playwright APIRequestContext 下载。

        继承浏览器上下文的代理和 cookies，但不用真实页面导航，因此能拿到
        Optica 等仅响应导航请求的服务器的 PDF（Radware 拦截后通过代理放行，
        Chrome 内联渲染 PDF 不会触发 download 事件，需用此路径直接抓取）。

        Args:
            pdf_url:  PDF 下载链接。
            page_url: 论文页面 URL，作为 Referer。
            timeout:  请求超时时间（毫秒），默认 60000。

        Returns:
            bytes: PDF 字节流，失败返回 None。
        """
        logger = logging.getLogger(__name__)
        try:
            headers = {"Referer": page_url or ""}
            self._mark_pdf_request()
            resp = self.context.request.get(
                pdf_url, headers=headers, timeout=timeout,
            )
            self._record_pdf_transport(
                route=(
                    "browser_context_proxy" if getattr(self, "explicit_proxy", None)
                    else "browser_context_direct"
                ),
                requested_url=pdf_url,
                final_url=getattr(resp, "url", pdf_url),
                http_status=getattr(resp, "status", None),
                content_type=(getattr(resp, "headers", {}) or {}).get(
                    "content-type", ""
                ),
            )
            self._check_pdf_response(resp)
            body = resp.body()
            self._cache_html_response(
                body, (getattr(resp, "headers", {}) or {}).get(
                    "content-type", ""
                ),
            )
            return body
        except (SourceRateLimited, SourceAccessDenied, PublisherBotBlock):
            raise
        except Exception as err:
            logger.debug(f"Context request download failed ({err})")
            return None

    def _browser_nav_download(
        self, pdf_url: str, timeout: int = 120000,
    ) -> bytes | None:
        """Read an inline PDF response or an attachment from browser navigation.

        Parameters
        ----------
        pdf_url : str
            Publisher PDF endpoint.
        timeout : int, optional
            Shared navigation and download-event timeout in milliseconds.

        Returns
        -------
        bytes or None
            Verified PDF bytes, or None when navigation/download fails.
        """
        logger = logging.getLogger(__name__)
        self._record_pdf_transport(
            requested_url=pdf_url,
            route=(
                "publisher_browser_proxy" if getattr(self, "explicit_proxy", None)
                else "publisher_browser_direct"
            ),
        )
        downloads = []

        def listener(download):
            """Keep a normal Python callback for Playwright's event wrapper."""
            downloads.append(download)

        deadline = time.monotonic() + timeout / 1000
        if getattr(self, "_download_deadline", None) is not None:
            deadline = min(deadline, self._download_deadline)
        listener_registered = False
        try:
            self.page.on("download", listener)
            listener_registered = True
            response = None
            try:
                navigation_timeout = timeout
                if getattr(self, "_download_deadline", None) is not None:
                    navigation_timeout = self._download_timeout(min(
                        timeout, CFG.PUBLISHER_NAVIGATION_TIMEOUT_SECONDS * 1000,
                    ))
                self._mark_pdf_request()
                evidence = self.last_download_diagnostics.setdefault("response", {})
                with _observe_main_response(self.page, evidence.update):
                    response = self.page.goto(
                        pdf_url, wait_until="domcontentloaded", timeout=navigation_timeout,
                    )
            except Exception as error:
                # Attachment downloads can abort navigation while still
                # delivering a download event. Do not discard that event.
                logger.debug("PDF navigation interrupted: %s", error)
            self._check_pdf_response(response)
            if response is not None:
                content_type = response.headers.get("content-type", "")
                self.last_download_diagnostics.update(
                    final_url=_diagnostic_url(response.url),
                    http_status=response.status,
                    content_type=content_type,
                )
                try:
                    pdf_body = response.body()
                    if self._is_pdf_bytes(pdf_body):
                        self.last_download_diagnostics["delivery"] = "inline_response"
                        logger.info(
                            "Browser inline PDF succeeded: %d bytes", len(pdf_body),
                        )
                        return pdf_body
                    self._cache_html_response(pdf_body, content_type)
                    if pdf_body and self._is_bot_page(
                        pdf_body.decode("utf-8", errors="replace")
                    ):
                        return None
                except Exception as error:
                    self.last_download_diagnostics["response_body_error"] = (
                        type(error).__name__
                    )
                    self.last_download_diagnostics["response_body_error_message"] = (
                        str(error)[:300]
                    )
                    logger.debug("PDF navigation response unavailable: %s", error)
            delivery = "attachment"
            if not downloads and response is not None:
                # Firefox's privileged PDF.js viewer can hide the navigation
                # body, and its native Save action need not emit a Playwright
                # download. Read the already loaded document's raw data.
                viewer_html = self.page.content()
                if isinstance(viewer_html, str) and (
                    "application/pdf" in response.headers.get(
                        "content-type", "",
                    ).lower()
                    and 'resource://pdf.js/web/viewer.mjs' in viewer_html
                    and 'id="downloadButton"' in viewer_html
                ):
                    remaining = int((deadline - time.monotonic()) * 1000)
                    if remaining <= 0:
                        return None
                    self.last_download_diagnostics["viewer_data_attempted"] = True
                    self.page.wait_for_function(
                        "() => Boolean((window.wrappedJSObject || window)"
                        ".PDFViewerApplication?.pdfDocument)",
                        timeout=remaining,
                    )
                    remaining = int((deadline - time.monotonic()) * 1000)
                    if remaining <= 0:
                        return None
                    encoded = self.page.evaluate("""
                        async (timeoutMs) => {
                            let timer;
                            try {
                                const result = await Promise.race([
                                    (window.wrappedJSObject || window)
                                        .PDFViewerApplication.pdfDocument.getData(),
                                    new Promise((_, reject) => {
                                        timer = setTimeout(() => reject(
                                            new Error('PDF viewer data timeout')
                                        ), timeoutMs);
                                    }),
                                ]);
                                const data = result.wrappedJSObject || result;
                                const chunks = [];
                                for (let offset = 0; offset < data.length; offset += 32768) {
                                    chunks.push(String.fromCharCode(
                                        ...data.subarray(offset, offset + 32768)
                                    ));
                                }
                                return btoa(chunks.join(''));
                            } finally {
                                clearTimeout(timer);
                            }
                        }
                    """, remaining)
                    pdf_body = base64.b64decode(encoded, validate=True)
                    if not self._is_pdf_bytes(pdf_body):
                        return None
                    self.last_download_diagnostics["delivery"] = "firefox_pdf_viewer"
                    logger.info(
                        "Firefox viewer PDF succeeded: %d bytes", len(pdf_body),
                    )
                    return pdf_body
                if isinstance(viewer_html, str) and (
                    "application/pdf" in response.headers.get(
                        "content-type", "",
                    ).lower()
                    and "chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/"
                    "pdf_embedder.css" in viewer_html
                ):
                    # Chromium returns its PDF embedder HTML as response.body().
                    # Fetch in the same browser origin to retain its network
                    # stack and cookies, rather than using an API client.
                    remaining = int((deadline - time.monotonic()) * 1000)
                    if remaining <= 0:
                        return None
                    self.last_download_diagnostics["browser_fetch_attempted"] = True
                    result = self.page.evaluate("""
                        async ({url, timeoutMs}) => {
                            const controller = new AbortController();
                            const timer = setTimeout(
                                () => controller.abort(), timeoutMs
                            );
                            try {
                                const response = await fetch(url, {
                                    credentials: 'include',
                                    signal: controller.signal,
                                });
                                const data = new Uint8Array(
                                    await response.arrayBuffer()
                                );
                                const chunks = [];
                                for (let offset = 0; offset < data.length; offset += 32768) {
                                    chunks.push(String.fromCharCode(
                                        ...data.subarray(offset, offset + 32768)
                                    ));
                                }
                                return {
                                    encoded: btoa(chunks.join('')),
                                    status: response.status,
                                    contentType: response.headers.get('content-type') || '',
                                    retryAfter: response.headers.get('retry-after'),
                                    cfMitigated: response.headers.get('cf-mitigated'),
                                    cfRay: response.headers.get('cf-ray'),
                                    url: response.url,
                                };
                            } finally {
                                clearTimeout(timer);
                            }
                        }
                    """, {"url": response.url, "timeoutMs": remaining})
                    self.last_download_diagnostics.update(
                        fetch_http_status=result["status"],
                        fetch_content_type=result["contentType"],
                        fetch_final_url=_diagnostic_url(result["url"]),
                    )
                    fetch_headers = {
                        name: value for name, value in {
                            "retry-after": result.get("retryAfter"),
                            "cf-mitigated": result.get("cfMitigated"),
                            "cf-ray": result.get("cfRay"),
                        }.items() if value
                    }
                    self._check_pdf_response(SimpleNamespace(
                        status=result["status"], url=result["url"], headers=fetch_headers,
                    ))
                    pdf_body = base64.b64decode(result["encoded"], validate=True)
                    if result["status"] != 200 or not self._is_pdf_bytes(pdf_body):
                        self._cache_html_response(pdf_body, result["contentType"])
                        return None
                    self.last_download_diagnostics["delivery"] = "chromium_pdf_fetch"
                    logger.info(
                        "Chromium viewer PDF succeeded: %d bytes", len(pdf_body),
                    )
                    return pdf_body
            if downloads:
                download = downloads[0]
            else:
                remaining = int((deadline - time.monotonic()) * 1000)
                if remaining <= 0:
                    return None
                download = self.page.wait_for_event("download", timeout=remaining)
            download_path = download.path()
            pdf_body = Path(download_path).read_bytes()
            if not self._is_pdf_bytes(pdf_body):
                self._cache_html_response(pdf_body)
                return None
            self.last_download_diagnostics.update(
                delivery=delivery, final_url=_diagnostic_url(download.url),
            )
            logger.info("Browser %s PDF succeeded: %d bytes", delivery, len(pdf_body))
            return pdf_body
        except Exception as err:
            if isinstance(err, (SourceRateLimited, SourceAccessDenied, PublisherBotBlock)):
                raise
            self.last_download_diagnostics["error_type"] = type(err).__name__
            self.last_download_diagnostics["error"] = str(err)[:300]
            logger.debug(f"Browser navigation download failed: {err}")
            try:
                page_html = self.page.content()
                if isinstance(page_html, str) and page_html:
                    self.html = page_html
            except Exception:
                pass
            return None
        finally:
            if listener_registered:
                try:
                    self.page.remove_listener("download", listener)
                except Exception as error:
                    logger.debug("Could not remove download listener: %s", error)

    def _download_timeout(self, milliseconds):
        """Clamp one PDF transport to the current download attempt."""
        deadline = getattr(self, "_download_deadline", None)
        if deadline is None:
            return milliseconds
        remaining = int((deadline - time.monotonic()) * 1000)
        if remaining <= 0:
            raise AccessBudgetExceeded(
                "PDF download attempt", CFG.PHASE_E2_DOWNLOAD_ATTEMPT_BUDGET_SECONDS,
            )
        return min(milliseconds, remaining)

    def download_pdf(self, pdf_url: str, page_url: str | None = None,
                     timeout: int = 60000) -> bytes:
        """利用已有浏览器上下文下载 PDF。

        三级兜底链，依次尝试，直到成功获取有效 PDF：
        1. **requests + 浏览器 cookies**：最快，复用浏览器反爬 cookie。
           适用于 AIP/APS/Nature/Cambridge/IOP/Science 等绝大多数 publisher。
        2. **context.request.get()**：继承浏览器代理和 cookies 的子资源请求，
           适用于 Optica 等经代理放行后返回完整 PDF 的场景。
        3. **浏览器导航下载**：直接读取内联 PDF 响应，或通过下载事件获取附件文件；
           Firefox 内置查看器响应不可读时读取已加载文档，校验文件头后作为最后兜底。

        先访问文章页面（page_url）建立正确的 referrer/session 上下文，
        再依次尝试上述三种下载方式。

        Parameters
        ----------
        pdf_url : str
            PDF 下载链接。
        page_url : str, optional
            论文页面 URL，提供后先访问此页面建立上下文。
        timeout : int, optional
            三级下载各自请求的超时时间（毫秒），默认 60000。
            文章页预热由 prewarm_budget_seconds 单独限制，
            导航使用 navigation_timeout_seconds 上限。

        Returns
        -------
        bytes
            PDF 文件的原始字节。

        Raises
        ------
        RuntimeError
            无法获取有效 PDF。
        """
        logger = logging.getLogger(__name__)

        # A downloader is reused across papers and candidate URLs.  Clear the
        # previous page before each attempt so an E2 error snapshot cannot
        # accidentally persist HTML from an earlier paper.
        self.page_url = page_url or ""
        self.html = ""
        self._navigation_origin_url = None
        preflight = {
            "article_url": _diagnostic_url(page_url),
            "candidate_url": _diagnostic_url(pdf_url),
            "pdf_request_sent": False,
        }
        self.last_download_diagnostics = {"preflight": preflight}

        # 先在论文页面建立上下文（referrer / cookie / session）
        if page_url:
            logger.debug(f"访问论文页面建立上下文: {page_url}")
            with self._access_budget(
                CFG.PUBLISHER_PREWARM_BUDGET_SECONDS,
                "Article page prewarm before PDF download",
            ), _observe_pdf_prewarm(self.page) as navigation_snapshot:
                stage = "domcontentloaded"
                try:
                    response = self.page.goto(
                        page_url, wait_until="domcontentloaded",
                        timeout=self._navigation_timeout(),
                    )
                    self._check_pdf_response(response)
                    stage = "post_navigation_wait"
                    self._wait_with_budget(15000)
                    stage = "page_content"
                    page_html = self.page.content()
                    if isinstance(page_html, str):
                        self.html = page_html
                except (SourceRateLimited, SourceAccessDenied, PublisherBotBlock):
                    raise
                except Exception as error:
                    if isinstance(error, (TimeoutError, PlaywrightTimeoutError)):
                        preflight["navigation_timeout"] = {
                            **navigation_snapshot(), "wait_stage": stage,
                        }
                    # A DOI landing page may timeout or be blocked while the
                    # actual PDF endpoint is still reachable.  Keep trying the
                    # supplied PDF URL instead of aborting the whole chain.
                    logger.warning(
                        "论文页预热失败（时间上限 %s 秒），继续尝试 PDF URL: %s",
                        CFG.PUBLISHER_PREWARM_BUDGET_SECONDS, type(error).__name__,
                    )
                    try:
                        page_html = self.page.content()
                        if isinstance(page_html, str) and page_html:
                            self.html = page_html
                    except Exception:
                        pass

            # 仅 APS 需要：从文章页提取同域 PDF 直链，改写 link.aps.org
            # 跨域重定向链接（其他 publisher 关闭，避免误选配图链接）。
            if self.extract_on_page_pdf_link:
                on_page_url = None
                for _attempt in range(2):
                    try:
                        on_page_url = self.page.evaluate("""
                            () => {
                                for (const a of document.querySelectorAll('a')) {
                                    if (a.textContent.trim() === 'PDF') {
                                        return new URL(a.getAttribute('href'),
                                                       location.origin).href;
                                    }
                                }
                                return null;
                            }
                        """)
                        break
                    except Exception:
                        if _attempt == 0:
                            logger.debug("上下文可能因导航被销毁，3s 后重试...")
                            self.page.wait_for_timeout(self._download_timeout(3000))
                if on_page_url:
                    logger.debug(f"页面中找到同域 PDF 链接: {on_page_url}")
                    pdf_url = on_page_url

        # Accepted Papers intentionally have no published PDF.  Check both
        # the requested and the post-redirect URL, plus the visible marker.
        final_url = (getattr(self.page, "url", "") or "") if page_url else ""
        preflight.update(
            final_article_url=_diagnostic_url(final_url),
            selected_pdf_url=_diagnostic_url(pdf_url),
        )
        accepted_signals = [
            name for name, matches in (
                ("article_url", "/accepted/" in final_url.lower()),
                ("pdf_url", "/accepted/" in str(pdf_url).lower()),
                ("html_marker", self._has_accepted_paper_badge()),
            ) if matches
        ]
        if accepted_signals:
            preflight["accepted_signals"] = accepted_signals
            raise RuntimeError("not_yet_published: Accepted Paper has no PDF")

        logger.debug(f"下载 PDF: {pdf_url}")
        if getattr(self, "browser_only_pdf", False):
            payload = self._browser_nav_download(
                pdf_url, timeout=self._download_timeout(timeout),
            )
            self._check_pdf_verification(payload)
            if not self._is_pdf_bytes(payload):
                raise RuntimeError("Invalid PDF content from browser navigation")
            return payload
        try:
            ua = self.page.evaluate("navigator.userAgent")
        except Exception:
            ua = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

        pdf_body = self._http_get_with_cookies(
            pdf_url, page_url, ua,
            timeout_sec=self._download_timeout(max(timeout, 30000)) / 1000,
        )
        self._check_pdf_verification(pdf_body)

        if not self._is_pdf_bytes(pdf_body):
            logger.debug("HTTP download returned non-PDF, trying context request...")
            pdf_body = self._context_request_get(
                pdf_url, page_url, timeout=self._download_timeout(timeout),
            )
            self._check_pdf_verification(pdf_body)

        if not self._is_pdf_bytes(pdf_body):
            logger.debug(
                "Previous paths returned non-PDF, "
                "trying browser navigation download..."
            )
            pdf_body = self._browser_nav_download(
                pdf_url, timeout=self._download_timeout(timeout),
            )

        if not self._is_pdf_bytes(pdf_body):
            if self._is_bot_page(self.html):
                title = Selector(text=self.html).css("title::text").get() or ""
                raise RuntimeError(
                    f"Bot block: PDF request returned a verification page "
                    f"(title={title[:80]})"
                )
            raise RuntimeError(
                "页面未返回有效 PDF（可能需登录或链接不可用）"
            )

        return pdf_body

    def _check_pdf_verification(self, payload):
        if (getattr(self, "_download_deadline", None) is not None
                and not self._is_pdf_bytes(payload) and self._is_bot_page(self.html)):
            raise PublisherBotBlock("Bot block: PDF request returned a verification page")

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


# ──────────────────────────────────────────────────────────
# 自定义异常类
# ──────────────────────────────────────────────────────────

class PageParseError(Exception):
    """页面解析异常。

    当 HTML 文件不存在、页面结构发生变化、或无法找到预期的元素时抛出。
    """
    pass


class ArticleNavigationError(PageParseError):
    """Article navigation failed before the requested document was ready."""


class ArticleNavigationTimeout(ArticleNavigationError):
    """The main document did not arrive before the navigation deadline."""


class NonResearchPageError(Exception):
    """非论文页面异常。

    在 Nature 或 Science 爬虫中，当检测到页面类型不是学术论文时抛出。
    例如：Nature 中的 News（新闻）、Podcast（播客）、Highlight（亮点）页面，
          或 Science 中非 research-article 类型的页面。

    上层调用方可以捕获此异常并跳过该页面的处理。
    """
    pass


class AcceptedPaperError(NonResearchPageError):
    """Accepted Paper 异常，继承自 NonResearchPageError。

    APS 在正式发表前会发布 Accepted Paper 版本（URL 含 /accepted/ 路径，
    页面含 li.article-feature-tag:contains("Accepted Paper") 标签）。
    这类页面有摘要但页面结构与正式论文不同（当前选择器无法提取 abstract，
    且不提供 PDF 链接），无正文内容可供 MinerU 解析和 LLM 总结。

    检测到后标记 skipped 并级联跳过下游所有阶段。
    不为此类页面编写专门的选择器适配。
    """
    pass


# ──────────────────────────────────────────────────────────
# 各出版商 Scraper 实现
# ──────────────────────────────────────────────────────────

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
            logging.getLogger(__name__).warning(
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
