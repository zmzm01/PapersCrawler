"""Publisher response checks and exceptions."""

from urllib.parse import urlsplit

from sources.retry import retry_after_seconds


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


class PageParseError(Exception):
    """页面解析异常。

    当 HTML 文件不存在、页面结构发生变化、或无法找到预期的元素时抛出。
    """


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


class AcceptedPaperError(NonResearchPageError):
    """Accepted Paper 异常，继承自 NonResearchPageError。

    APS 在正式发表前会发布 Accepted Paper 版本（URL 含 /accepted/ 路径，
    页面含 li.article-feature-tag:contains("Accepted Paper") 标签）。
    这类页面有摘要但页面结构与正式论文不同（当前选择器无法提取 abstract，
    且不提供 PDF 链接），无正文内容可供 MinerU 解析和 LLM 总结。

    检测到后标记 skipped 并级联跳过下游所有阶段。
    不为此类页面编写专门的选择器适配。
    """
