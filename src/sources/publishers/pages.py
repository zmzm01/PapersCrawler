"""Article retrieval and HTML snapshots."""

import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import requests as py_requests
from parsel import Selector
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from article_evidence import _science_article
from config import CFG, RAW_PAGE_DIR
from sources.response_evidence import response_evidence

from . import logger
from .errors import (
    AccessBudgetExceeded,
    ArticleNavigationError,
    ArticleNavigationTimeout,
    PageParseError,
    PublisherBotBlock,
    SourceAccessDenied,
    SourceRateLimited,
    _check_rate_limit,
    check_source_response,
)


class ArticlePageMixin:
    """Fetch and save article pages using the scraper's shared session."""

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
                from curl_cffi import CurlOpt
                from curl_cffi import requests as curl_req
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
                    logger.info(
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
            logger.debug(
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
                logger.debug(
                    "No page HTML available for error snapshot: %s",
                    url_or_doi,
                )
                return False
            save_path.write_text(html, encoding="utf-8")
            logger.info(f"Error HTML saved to {save_path}")
            return True
        except Exception as save_err:
            logger.warning(f"Failed to save error HTML: {save_err}")
            return False
