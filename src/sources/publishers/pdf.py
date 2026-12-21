"""Publisher PDF retrieval and validation."""

import base64
import time
from pathlib import Path
from types import SimpleNamespace

import requests as py_requests
from parsel import Selector
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from config import CFG
from sources.response_evidence import response_evidence

from . import logger
from .diagnostics import _diagnostic_url, _observe_main_response, _observe_pdf_prewarm
from .errors import (
    AccessBudgetExceeded,
    PublisherBotBlock,
    SourceAccessDenied,
    SourceRateLimited,
    _check_rate_limit,
    check_source_response,
)


class PdfDownloadMixin:
    """Download and validate PDF responses using the shared scraper session."""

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
