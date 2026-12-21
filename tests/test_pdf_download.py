"""
测试: download_pdf 三级兜底链 (sources/publisher.py)

覆盖范围:
  - 三级下载链的编排逻辑（任一成功即短路）
  - 全部失败时抛 RuntimeError
  - on_page_pdf_link 门控：仅 APSScraper 触发文章页同域 PDF 链接提取
  - _is_pdf_bytes 判定

不启动真实浏览器，全部使用 mock。
"""

import base64
import os
import sys

import pytest
from unittest.mock import MagicMock
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from sources.publisher import APSScraper, BasePublisherScraper

PDF_BYTES = b"%PDF-1.4\nfake pdf content"


def _make_scraper(cls, tmp_path):
    """构造指定 scraper，使用临时目录作为 user_data_dir。"""
    user_data_dir = tmp_path / "profile"
    user_data_dir.mkdir(parents=True, exist_ok=True)
    return cls(str(user_data_dir))


def _mock_page(link_extract_result=None):
    """构造带导航/求值能力的 mock page 对象。

    Args:
        link_extract_result: on-page PDF 链接提取脚本的返回值。

    Returns:
        MagicMock: 模拟的 page。
    """
    page = MagicMock()
    if link_extract_result is not None:
        page.evaluate.side_effect = [link_extract_result, "test-ua"]
    else:
        page.evaluate.return_value = "test-ua"
    return page


class TestIsPdfBytes:
    def test_pdf_header(self):
        assert BasePublisherScraper._is_pdf_bytes(b"%PDF-1.4")

    def test_none(self):
        assert not BasePublisherScraper._is_pdf_bytes(None)

    def test_empty(self):
        assert not BasePublisherScraper._is_pdf_bytes(b"")

    def test_html(self):
        assert not BasePublisherScraper._is_pdf_bytes(b"<html>captcha</html>")

    def test_short_body(self):
        assert not BasePublisherScraper._is_pdf_bytes(b"%PDF")


def test_html_response_is_cached_for_error_snapshot(tmp_path):
    """A non-PDF HTML response remains available for E2 diagnostics."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)

    scraper._cache_html_response(
        b"<!doctype html><html><body>blocked</body></html>",
        "text/html; charset=utf-8",
    )

    assert "blocked" in scraper.html


def test_http_html_response_is_cached_for_e2_snapshot(tmp_path, monkeypatch):
    """The requests transport keeps an HTML error body for E2 snapshots."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    scraper.context = MagicMock()
    scraper.page = _mock_page()

    class FakeResponse:
        """Minimal HTTP response containing a blocked HTML page."""

        content = b"<html><body>request blocked</body></html>"
        headers = {"Content-Type": "text/html; charset=utf-8"}
        status_code = 403
        url = "https://publisher.test/paper.pdf"

        def raise_for_status(self):
            raise RuntimeError("403 blocked")

    class FakeSession:
        """Minimal requests session used by the direct transport."""

        trust_env = False

        def __init__(self):
            self.cookies = MagicMock()
            self.headers = {}

        def get(self, *_args, **_kwargs):
            return FakeResponse()

    monkeypatch.setattr(
        "sources.publishers.pdf.py_requests.Session", FakeSession,
    )
    monkeypatch.setattr(
        scraper, "_context_request_get", lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        scraper, "_browser_nav_download", lambda *_args, **_kwargs: None,
    )

    with pytest.raises(RuntimeError, match="未返回有效 PDF"):
        scraper.download_pdf("https://publisher.test/paper.pdf")

    assert "request blocked" in scraper.html


class TestDownloadPdfTiering:
    def test_tier1_success_short_circuits(self, tmp_path, monkeypatch):
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.page = _mock_page()
        scraper.context = MagicMock()

        monkeypatch.setattr(
            scraper, "_http_get_with_cookies", lambda *a, **k: PDF_BYTES
        )
        context_get = MagicMock()
        nav_download = MagicMock()
        monkeypatch.setattr(scraper, "_context_request_get", context_get)
        monkeypatch.setattr(scraper, "_browser_nav_download", nav_download)

        result = scraper.download_pdf("https://example.com/paper.pdf")

        assert result == PDF_BYTES
        context_get.assert_not_called()
        nav_download.assert_not_called()

    def test_tier1_fail_tier2_success(self, tmp_path, monkeypatch):
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.page = _mock_page()
        scraper.context = MagicMock()

        monkeypatch.setattr(scraper, "_http_get_with_cookies", lambda *a, **k: None)
        monkeypatch.setattr(scraper, "_context_request_get", lambda *a, **k: PDF_BYTES)
        nav_download = MagicMock()
        monkeypatch.setattr(scraper, "_browser_nav_download", nav_download)

        result = scraper.download_pdf("https://example.com/paper.pdf")

        assert result == PDF_BYTES
        nav_download.assert_not_called()

    def test_tier1_tier2_fail_tier3_success(self, tmp_path, monkeypatch):
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.page = _mock_page()
        scraper.context = MagicMock()

        monkeypatch.setattr(scraper, "_http_get_with_cookies", lambda *a, **k: None)
        monkeypatch.setattr(
            scraper, "_context_request_get", lambda *a, **k: b"<html>not pdf</html>"
        )
        monkeypatch.setattr(scraper, "_browser_nav_download", lambda *a, **k: PDF_BYTES)

        result = scraper.download_pdf("https://example.com/paper.pdf")

        assert result == PDF_BYTES

    def test_all_fail_raises_runtime_error(self, tmp_path, monkeypatch):
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.page = _mock_page()
        scraper.context = MagicMock()

        monkeypatch.setattr(scraper, "_http_get_with_cookies", lambda *a, **k: None)
        monkeypatch.setattr(
            scraper, "_context_request_get", lambda *a, **k: b"<html>captcha</html>"
        )
        monkeypatch.setattr(scraper, "_browser_nav_download", lambda *a, **k: None)

        with pytest.raises(RuntimeError, match="未返回有效 PDF"):
            scraper.download_pdf("https://example.com/paper.pdf")

    def test_tier2_not_called_when_tier1_returns_non_pdf_html(
            self, tmp_path, monkeypatch):
        # tier1 返回 HTML（如 captcha 页）时应降级，而非当作成功返回
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.page = _mock_page()
        scraper.context = MagicMock()

        monkeypatch.setattr(
            scraper, "_http_get_with_cookies",
            lambda *a, **k: b"<html>Radware captcha</html>",
        )
        monkeypatch.setattr(scraper, "_context_request_get", lambda *a, **k: PDF_BYTES)

        result = scraper.download_pdf("https://example.com/paper.pdf")

        assert result == PDF_BYTES


class TestOnPagePdfLinkGating:
    def test_aps_enables_link_extraction(self, tmp_path):
        scraper = _make_scraper(APSScraper, tmp_path)
        link_url = "https://journals.aps.org/prab/pdf/10.1103/abc-def"
        scraper.page = _mock_page(link_extract_result=link_url)
        scraper.context = MagicMock()
        scraper._http_get_with_cookies = lambda *a, **k: PDF_BYTES

        scraper.download_pdf(
            "http://link.aps.org/pdf/10.1103/abc-def",
            page_url="https://journals.aps.org/prab/abstract/10.1103/abc-def",
        )

        # 验证评估了链接提取脚本（先于 UA 求值）
        ua_call = None
        link_call = None
        for call in scraper.page.evaluate.call_args_list:
            arg = call.args[0]
            if isinstance(arg, str) and arg.strip() == "navigator.userAgent":
                ua_call = call
            elif isinstance(arg, str) and "querySelectorAll('a')" in arg:
                link_call = call
        assert link_call is not None
        assert ua_call is not None
        assert link_call.args[0].find("a.textContent.trim() === 'PDF'") != -1

    def test_base_disables_link_extraction(self, tmp_path):
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.page = _mock_page()  # 无 link 提取返回值
        scraper.context = MagicMock()
        scraper._http_get_with_cookies = lambda *a, **k: PDF_BYTES

        scraper.download_pdf(
            "https://example.com/paper.pdf",
            page_url="https://example.com/abstract/1",
        )

        # 基类不应执行链接提取脚本，只应求值 UA
        for call in scraper.page.evaluate.call_args_list:
            arg = call.args[0]
            if isinstance(arg, str) and "querySelectorAll('a')" in arg:
                pytest.fail("Base scraper should not extract on-page PDF link")

    def test_aps_link_extraction_overrides_pdf_url(self, tmp_path):
        scraper = _make_scraper(APSScraper, tmp_path)
        link_url = "https://journals.aps.org/prl/pdf/10.1103/x1y2-z3w4"
        scraper.page = _mock_page(link_extract_result=link_url)
        scraper.context = MagicMock()

        captured = {}

        def fake_http_get(pdf_url, page_url, ua, **kwargs):
            captured["pdf_url"] = pdf_url
            return PDF_BYTES

        scraper._http_get_with_cookies = fake_http_get

        scraper.download_pdf(
            "http://link.aps.org/pdf/10.1103/x1y2-z3w4",
            page_url="https://journals.aps.org/prl/abstract/10.1103/x1y2-z3w4",
        )

        assert captured["pdf_url"] == link_url


@pytest.mark.parametrize("signal", ["article_url", "pdf_url", "html_marker"])
def test_accepted_preflight_records_trigger_and_resets(tmp_path, signal):
    """Keep accepted signals local to the candidate that triggered them."""
    scraper = _make_scraper(APSScraper, tmp_path)
    page = scraper.page = _mock_page()
    page.evaluate.side_effect = [None, "test-ua"]
    page.url = "https://publisher.test/article?session=secret"
    page.content.return_value = "<html>Article</html>"
    pdf_url = "https://publisher.test/paper.pdf?token=secret#viewer"
    if signal == "article_url":
        page.url = "https://publisher.test/accepted/article"
    elif signal == "pdf_url":
        pdf_url = "https://publisher.test/accepted/paper.pdf"
    else:
        page.content.return_value = (
            '<ul class="flex justify-start"><li class="article-feature-tag">Open Access</li>'
            '<li class="article-feature-tag"> Accepted <span>Paper</span></li></ul>'
        )

    transport = scraper._http_get_with_cookies = MagicMock(return_value=PDF_BYTES)
    with pytest.raises(RuntimeError, match="not_yet_published"):
        scraper.download_pdf(pdf_url, page_url="https://publisher.test/article")
    details = scraper.last_download_diagnostics["preflight"]
    assert details["accepted_signals"] == [signal]
    assert details["pdf_request_sent"] is False
    assert "secret" not in str(details)
    transport.assert_not_called()

    page.url = "https://publisher.test/next"
    assert scraper.download_pdf("https://publisher.test/next.pdf") == PDF_BYTES
    assert "accepted_signals" not in scraper.last_download_diagnostics["preflight"]


def test_aps_accepted_papers_filter_does_not_block_pdf(tmp_path):
    """Ignore the site-wide filter label on a published APS article."""
    scraper = _make_scraper(APSScraper, tmp_path)
    pdf_url = "https://journals.aps.org/prl/pdf/10.1103/w5l7-jc9r"
    page = scraper.page = _mock_page(link_extract_result=pdf_url)
    page.url = "https://journals.aps.org/prl/abstract/10.1103/w5l7-jc9r"
    page.content.return_value = (
        '<dialog aria-label="Accepted Papers Filter Modal" '
        'id="accepted-papers-filter-dialog">Accepted Papers</dialog>'
    )
    transport = scraper._http_get_with_cookies = MagicMock(return_value=PDF_BYTES)

    assert scraper.download_pdf(
        "http://link.aps.org/pdf/10.1103/w5l7-jc9r", page_url=page.url,
    ) == PDF_BYTES
    assert transport.call_args.args[0] == pdf_url
    assert "accepted_signals" not in scraper.last_download_diagnostics["preflight"]


def test_pdf_prewarm_timeout_records_unfinished_resources(tmp_path):
    """Distinguish a loaded main document from blocked subresources."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    page = scraper.page = _mock_page()
    page.url = "https://publisher.test/article?session=secret"
    page.locator.return_value.evaluate.return_value = "loading"
    handlers = {}
    page.on.side_effect = handlers.__setitem__

    def remove(name, handler):
        assert handlers.pop(name) is handler

    page.remove_listener.side_effect = remove

    def navigate(*args, **kwargs):
        document = MagicMock()
        document.is_navigation_request.return_value = True
        document.frame = page.main_frame
        handlers["response"](SimpleNamespace(request=document, status=200))
        for host, kind, failed in [
            ("fonts.example", "stylesheet", False),
            ("scripts.example", "script", True),
        ]:
            request = MagicMock(url=f"https://{host}/asset?secret=1", resource_type=kind)
            request.is_navigation_request.return_value = False
            handlers["request"](request)
            if failed:
                handlers["requestfailed"](request)
        raise TimeoutError("navigation timed out")

    page.goto.side_effect = navigate

    def download(*args, **kwargs):
        scraper._mark_pdf_request()
        scraper._record_pdf_transport(http_status=200)
        return PDF_BYTES

    scraper._http_get_with_cookies = download
    assert scraper.download_pdf("https://publisher.test/paper.pdf", page_url=page.url)
    details = scraper.last_download_diagnostics["preflight"]
    navigation = details["navigation_timeout"]
    assert navigation["document_http_status"] == 200
    assert navigation["ready_state"] == "loading"
    assert navigation["wait_stage"] == "domcontentloaded"
    assert navigation["pending"] == [{"host": "fonts.example", "type": "stylesheet", "count": 1}]
    assert navigation["failed"] == [{"host": "scripts.example", "type": "script", "count": 1}]
    assert details["pdf_request_sent"] is True
    assert "secret" not in str(details)
    assert not handlers


class TestHttpGetWithCookies:
    def test_skips_cookie_without_domain(self, tmp_path, monkeypatch):
        """domain 为空的 cookie 应被跳过，避免 requests 收到无效 domain（风险点 3）。"""
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.context = MagicMock()
        scraper.context.cookies.return_value = [
            {"name": "cf_clearance", "value": "abc", "domain": "example.com",
             "path": "/"},
            {"name": "no_domain", "value": "x"},
        ]

        set_call = MagicMock()

        class FakeSession:
            headers = {}

            def __init__(self):
                self.cookies = MagicMock()
                self.cookies.set = set_call

            def get(self, *a, **k):
                resp = MagicMock()
                resp.raise_for_status.return_value = None
                resp.content = b"%PDF-1.4"
                return resp

        monkeypatch.setattr(
            "sources.publishers.pdf.py_requests.Session", FakeSession
        )

        body = scraper._http_get_with_cookies(
            "https://example.com/paper.pdf", None, "test-ua"
        )

        assert body == b"%PDF-1.4"
        # 只设置有 domain 的 cookie，且带 path
        set_call.assert_called_once()
        args, kwargs = set_call.call_args
        assert args[0] == "cf_clearance"
        assert args[1] == "abc"
        assert kwargs.get("domain") == "example.com"
        assert kwargs.get("path") == "/"

    def test_timeout_threaded_to_context_request(self, tmp_path, monkeypatch):
        """download_pdf 的 timeout 应透传给 _context_request_get（回归 #5 / 风险点 4）。"""
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.page = _mock_page()
        scraper.context = MagicMock()

        monkeypatch.setattr(scraper, "_http_get_with_cookies", lambda *a, **k: None)
        captured = {}

        def fake_context_get(pdf_url, page_url=None, timeout=None):
            captured["timeout"] = timeout
            return b"<html>captcha</html>"

        monkeypatch.setattr(scraper, "_context_request_get", fake_context_get)
        monkeypatch.setattr(scraper, "_browser_nav_download", lambda *a, **k: PDF_BYTES)

        scraper.download_pdf("https://example.com/paper.pdf", timeout=99999)

        assert captured["timeout"] == 99999


class TestFetchPagePrimaryBotCheck:
    def _bot_page_html(self):
        return "<html><head><title>Just a moment...</title></head><body></body></html>"

    def test_primary_bot_page_falls_through_to_browser(self, tmp_path, monkeypatch):
        """primary 策略下 HTTP 返回 bot 页时应降级走浏览器（回归 #9）。"""
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.http_fallback_mode = "requests"
        scraper.http_fallback_strategy = "primary"
        scraper.context = MagicMock()
        scraper.page = MagicMock()
        scraper.page.content.return_value = (
            "<html><head><title>Real Paper Page</title></head><body>ok</body></html>"
        )
        scraper.page.title.return_value = "Real Paper Page"

        def fake_http_fetch(url, timeout_sec=30):
            scraper.html = self._bot_page_html()
            return True

        monkeypatch.setattr(scraper, "_http_fetch", fake_http_fetch)
        monkeypatch.setattr(scraper, "_is_bot_page", lambda html, title="": True)

        scraper.fetch_page("https://example.com/paper")

        # 未被 bot 页短路，浏览器 goto 被执行
        scraper.page.goto.assert_called()
        assert "Real Paper Page" in scraper.html

    def test_primary_clean_page_short_circuits(self, tmp_path, monkeypatch):
        """primary 策略下 HTTP 返回正常页面时应短路返回，不启动浏览器（回归 #9）。"""
        scraper = _make_scraper(BasePublisherScraper, tmp_path)
        scraper.http_fallback_mode = "requests"
        scraper.http_fallback_strategy = "primary"
        scraper.context = MagicMock()
        scraper.page = MagicMock()

        def fake_http_fetch(url, timeout_sec=30):
            scraper.html = "<html><head><title>Real</title></head><body>ok</body></html>"
            return True

        monkeypatch.setattr(scraper, "_http_fetch", fake_http_fetch)

        scraper.fetch_page("https://example.com/paper")

        scraper.page.goto.assert_not_called()


@pytest.mark.parametrize("transport", ["requests", "curl_cffi"])
def test_http_200_captcha_is_rejected_with_response_evidence(
    tmp_path, monkeypatch, caplog, transport,
):
    """Both HTTP transports reject a redirect to an HTTP 200 CAPTCHA."""
    import logging

    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    scraper.http_fallback_mode = transport
    captcha = "<html><title>Radware Bot Manager Captcha</title></html>"
    response = SimpleNamespace(
        text=captcha, status_code=200,
        url="https://validate.perfdrive.com/challenge/?token=private",
        headers={"Content-Type": "text/html"},
        raise_for_status=lambda: None,
    )
    if transport == "requests":
        session = MagicMock()
        session.get.return_value = response
        monkeypatch.setattr("sources.publishers.pdf.py_requests.Session", lambda: session)
    else:
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = response
        monkeypatch.setitem(sys.modules, "curl_cffi", SimpleNamespace(
            CurlOpt=SimpleNamespace(PROXY=1, NOPROXY=2),
            requests=SimpleNamespace(Session=lambda **kwargs: session),
        ))

    with caplog.at_level(logging.INFO, logger="sources.publisher"):
        assert scraper._http_fetch("https://doi.org/10.1088/test") is False

    assert scraper.html == captcha
    assert scraper.last_page_diagnostics["http_status"] == 200
    assert scraper.last_page_diagnostics["failure_kind"] == "bot_block"
    assert "rejected bot page" in caplog.text
    assert " OK:" not in caplog.text
    assert "token=private" not in caplog.text


def test_pdf_captcha_remains_explicit_bot_block(tmp_path, monkeypatch):
    """Known PDF endpoints blocked by CAPTCHA report an access failure."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    scraper.page = _mock_page()

    def blocked_response(*args, **kwargs):
        scraper.html = "<html><title>Radware Bot Manager Captcha</title></html>"
        return scraper.html.encode()

    monkeypatch.setattr(scraper, "_http_get_with_cookies", blocked_response)
    monkeypatch.setattr(scraper, "_context_request_get", blocked_response)
    monkeypatch.setattr(scraper, "_browser_nav_download", blocked_response)

    with pytest.raises(RuntimeError, match="Bot block: PDF request"):
        scraper.download_pdf("https://iopscience.iop.org/article/10.1088/test/pdf")


@pytest.mark.parametrize("delivery", ["inline_response", "attachment"])
def test_browser_navigation_reads_inline_pdf_or_standard_download(
    tmp_path, delivery,
):
    """Real Playwright responses and Download.path work without content()."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    pdf_url = "https://iopscience.iop.org/article/10.1088/test/pdf"
    downloaded_file = tmp_path / "downloaded.pdf"
    downloaded_file.write_bytes(PDF_BYTES)
    listeners = {}
    page = MagicMock()
    page.on.side_effect = lambda event, listener: listeners.update({event: listener})
    page.remove_listener.side_effect = lambda event, listener: listeners.pop(event)
    page.wait_for_event.side_effect = AssertionError("No event wait is needed")

    def navigate(*args, **kwargs):
        if delivery == "attachment":
            listeners["download"](SimpleNamespace(
                path=lambda: downloaded_file, url=pdf_url,
            ))
            raise RuntimeError("Navigation interrupted by attachment download")
        return SimpleNamespace(
            headers={"content-type": "application/pdf"},
            url=pdf_url, status=200, body=lambda: PDF_BYTES,
        )

    page.goto.side_effect = navigate
    scraper.page = page

    assert scraper._browser_nav_download(pdf_url) == PDF_BYTES
    assert scraper.last_download_diagnostics["delivery"] == delivery
    assert listeners == {}
    page.wait_for_event.assert_not_called()


@pytest.mark.parametrize("response_status,response_body", [
    (200, PDF_BYTES),
    (200, b"<html><title>Radware Bot Manager Captcha</title></html>"),
    (403, PDF_BYTES),
])
def test_chromium_viewer_fetch_requires_success_and_pdf_bytes(
    tmp_path, response_status, response_body,
):
    """Only a successful real PDF from the browser fetch may be accepted."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    pdf_url = "https://publisher.test/paper.pdf"
    page = MagicMock()
    embedder = (
        '<link rel="stylesheet" href="chrome-extension://'
        'mhjfbmdgcfjbbpaeojofohoefgiehjai/pdf_embedder.css">'
    )
    page.goto.return_value = SimpleNamespace(
        headers={"content-type": "application/pdf"}, url=pdf_url,
        status=200, body=lambda: embedder.encode(),
    )
    page.content.return_value = embedder
    page.evaluate.return_value = {
        "encoded": base64.b64encode(response_body).decode(),
        "status": response_status,
        "contentType": "application/pdf", "url": pdf_url,
    }
    scraper.page = page

    result = scraper._browser_nav_download(pdf_url, timeout=30000)

    if response_status == 200 and response_body == PDF_BYTES:
        assert result == PDF_BYTES
        assert scraper.last_download_diagnostics["delivery"] == "chromium_pdf_fetch"
    else:
        assert result is None
    assert scraper.last_download_diagnostics["fetch_http_status"] == response_status
    page.evaluate.assert_called_once()
    assert 0 < page.evaluate.call_args.args[1]["timeoutMs"] <= 30000
    assert page.evaluate.call_args.args[1]["url"] == pdf_url
    page.wait_for_event.assert_not_called()
    assert [call.args[0] for call in page.remove_listener.call_args_list] == [
        "response", "download",
    ]


def test_browser_pdf_content_type_does_not_accept_captcha_bytes(tmp_path):
    """An application/pdf header is insufficient without a PDF signature."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    page = MagicMock()
    page.goto.return_value = SimpleNamespace(
        headers={"content-type": "application/pdf"},
        url="https://publisher.test/pdf", status=200,
        body=lambda: b"<html><title>Radware Bot Manager Captcha</title></html>",
    )
    scraper.page = page

    assert scraper._browser_nav_download("https://publisher.test/pdf") is None
    assert "Radware" in scraper.html
    page.wait_for_event.assert_not_called()
    assert [call.args[0] for call in page.remove_listener.call_args_list] == [
        "response", "download",
    ]


@pytest.mark.parametrize("builtin_viewer", [True, False])
@pytest.mark.parametrize("body_unavailable", [True, False])
def test_browser_navigation_reads_only_builtin_firefox_pdf_viewer(
    tmp_path, builtin_viewer, body_unavailable,
):
    """An unreadable PDF response can be read from Firefox's PDF.js document."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    scraper.html = "<html><title>Radware Bot Manager Captcha</title></html>"
    pdf_url = "https://iopscience.iop.org/article/10.1088/test/pdf"
    listeners = {}
    page = MagicMock()
    page.on.side_effect = lambda event, listener: listeners.update({event: listener})
    page.remove_listener.side_effect = lambda event, listener: listeners.pop(event)
    page.content.return_value = (
        '<script src="resource://pdf.js/web/viewer.mjs"></script>'
        if builtin_viewer else '<script src="https://publisher.test/viewer.mjs"></script>'
    ) + '<button id="downloadButton">Save</button>'

    def unreadable_body():
        if body_unavailable:
            raise RuntimeError("Response body unavailable for PDF viewer")
        return b""

    page.goto.return_value = SimpleNamespace(
        headers={"content-type": "application/pdf"}, url=pdf_url,
        status=200, body=unreadable_body,
    )
    page.evaluate.return_value = base64.b64encode(PDF_BYTES).decode()
    page.wait_for_event.side_effect = TimeoutError("No download event")
    scraper.page = page

    result = scraper._browser_nav_download(pdf_url)

    if builtin_viewer:
        assert result == PDF_BYTES
        assert scraper.last_download_diagnostics["delivery"] == "firefox_pdf_viewer"
        page.wait_for_function.assert_called_once()
        page.evaluate.assert_called_once()
        page.wait_for_event.assert_not_called()
    else:
        assert result is None
        page.evaluate.assert_not_called()
    if body_unavailable:
        assert "unavailable" in scraper.last_download_diagnostics[
            "response_body_error_message"
        ]
    assert listeners == {}


def test_browser_only_pdf_uses_one_navigation(tmp_path):
    """The opt-in transport skips HTTP clients and validates the PDF."""
    scraper = _make_scraper(BasePublisherScraper, tmp_path)
    scraper.page = _mock_page()
    scraper.browser_only_pdf = True
    scraper._http_get_with_cookies = MagicMock()
    scraper._context_request_get = MagicMock()
    scraper._browser_nav_download = MagicMock(return_value=PDF_BYTES)
    assert scraper.download_pdf("https://example.test/paper.pdf") == PDF_BYTES
    scraper._browser_nav_download.assert_called_once()
    scraper._http_get_with_cookies.assert_not_called()
    scraper._context_request_get.assert_not_called()
