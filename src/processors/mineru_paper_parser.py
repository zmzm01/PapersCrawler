"""
MinerU PDF 论文解析模块
======================
利用 MinerU Precision Extract API (batch file upload) 完成论文 PDF 解析，
将结果 zip 包完整解压到指定目录，方便获取 markdown 全文以及文中提取出的图片。

依赖: pip install requests

用法:
    from mineru_paper_parser import MinerUParser

    token = "your_mineru_token"
    parser = MinerUParser(token)
    parser.parse_pdf("qdgp-tydj.pdf")
    # => 解压到 ./qdgp-tydj_output/ 目录，内含 full.md + images/

    # 也可指定解压目录
    parser.parse_pdf("paper.pdf", output_dir="./my_result/")
"""

import hashlib
import json
import logging
import os
import stat
import tempfile
import time
import zipfile
from pathlib import Path

import requests

from local_pdf import is_valid_pdf_file

logger = logging.getLogger(__name__)

# ---------- 常量 ----------
BASE_URL = "https://mineru.net/api/v4"     # MinerU API 基础地址
POLL_INTERVAL = 3                           # 轮询间隔（秒）
POLL_TIMEOUT = 600                          # 轮询超时（秒），10 分钟
MAX_RETRIES = 3                             # HTTP 请求最大重试次数
MAX_RESULT_ZIP_BYTES = 512 * 1024 * 1024    # 压缩包下载上限（512 MiB）
MAX_RESULT_FILES = 5000                     # 解压成员数量上限
MAX_RESULT_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024  # 解压总量上限（1 GiB）


class _TerminalBatchError(RuntimeError):
    """远程任务已明确失败或不存在，可以在后续调用重新提交。"""


class MinerUParser:
    """
    MinerU 论文解析器。
    封装了 batch file upload 全流程：申请上传地址 -> 上传文件 -> 轮询结果 -> 下载 zip 并完整解压。
    """

    def _request_with_retry(self, method, url, *, deadline=None, **kwargs):
        """带重试的 HTTP 请求封装。

        Parameters
        ----------
        method : str
            HTTP 方法名 ('get', 'post', 'put').
        url : str
            请求 URL.
        deadline : float, optional
            time.monotonic() 截止时间，重试和退避共享此预算。
        **kwargs
            传递给 requests.Session.request 的额外参数.

        Returns
        -------
        requests.Response
        """
        kwargs.setdefault("timeout", (10, 60))
        last_error = None
        for attempt in range(MAX_RETRIES):
            request_kwargs = dict(kwargs)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("MinerU polling request budget exhausted")
                request_kwargs["timeout"] = (min(10, remaining), min(60, remaining))
            try:
                resp = self._session.request(method, url, **request_kwargs)
                resp.raise_for_status()
                return resp
            except requests.RequestException as e:
                last_error = e
                if attempt < MAX_RETRIES - 1:
                    logger.debug(f"MinerU HTTP {method} {url[:60]} 失败 "
                                 f"(attempt {attempt+1}/{MAX_RETRIES}), "
                                 f"{2**attempt}s 后重试: {e}")
                    delay = 2 ** attempt
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(
                                "MinerU polling request budget exhausted"
                            ) from e
                        delay = min(delay, remaining)
                    time.sleep(delay)
        raise last_error

    def __init__(self, token):
        """
        初始化解析器。

        Args:
            token: MinerU API token，从 https://mineru.net 个人中心获取。
        """
        self.token = token
        self._session = requests.Session()
        self._session.headers.update({
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        })

    # ---------- 上下文管理器支持 ----------

    def close(self) -> None:
        """关闭 HTTP Session，释放连接池资源。"""
        if self._session is not None:
            self._session.close()
            self._session = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    # ---------- 公开接口 ----------

    def parse_pdf(self, pdf_path, output_dir=None):
        """
        解析单个 PDF 论文文件，下载结果 zip 并完整解压到指定目录。

        上传成功后保存 .mineru-task.json；超时或暂时故障保留记录供下次
        续查。内容或文件名变更、远端确认任务终止时才提交新任务。

        解压后的目录结构:
            output_dir/
            ├── full.md                  # 完整 markdown（全文）
            ├── images/                  # 文中提取的图片
            │   ├── xxx_0.jpg
            │   └── ...
            ├── layout.json              # 版面布局
            ├── *_model.json             # 模型识别结果
            └── *_content_list.json      # 内容列表

        Parameters
        ----------
        pdf_path:   待解析的 PDF 文件路径（str 或 Path）。
        output_dir: 解压目标目录，不传则默认在与 PDF 同目录下创建
                    名为 "{PDF名}_output" 的目录。

        Returns:
        --------
        Path: 解压后的目录路径。

        Raises:
        -------
        FileNotFoundError: PDF 文件不存在。
        ValueError:        PDF 文件首尾标记缺失。
        RuntimeError:      API 返回错误或解析失败。
        TimeoutError:      轮询等待超时。
        """
        pdf_path = Path(pdf_path)
        if not pdf_path.is_file():
            raise FileNotFoundError(f"PDF 文件不存在: {pdf_path}")

        if not is_valid_pdf_file(pdf_path):
            raise ValueError("PDF 文件无效或不完整，请重新下载或补传")

        # 默认输出目录：PDF 同目录下，名为 "{PDF名}_output"
        if output_dir is None:
            output_dir = pdf_path.parent / f"{pdf_path.stem}_output"
        else:
            output_dir = Path(output_dir)

        output_dir.mkdir(parents=True, exist_ok=True)

        task_path = output_dir / ".mineru-task.json"
        with pdf_path.open("rb") as stream:
            fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
        task = self._read_task(task_path, fingerprint, pdf_path.name)
        if task:
            logger.info("MinerU 续查已有任务 (batch_id=%s)", task["batch_id"])
            try:
                zip_url = self._poll_batch(task["batch_id"], pdf_path.name)
            except _TerminalBatchError as error:
                logger.info("MinerU 旧任务已失效，重新提交: %s", error)
                task_path.unlink(missing_ok=True)
                task = None
        if not task:
            logger.info("[1/4] 请求上传地址: %s", pdf_path.name)
            batch_id, file_urls = self._create_batch(pdf_path.name)
            logger.info("[2/4] 上传文件 (%d 字节)...", pdf_path.stat().st_size)
            self._upload_file(file_urls[0], pdf_path)
            self._save_task(task_path, {
                "batch_id": batch_id, "sha256": fingerprint,
                "filename": pdf_path.name,
            })
            logger.info("[3/4] 等待解析完成 (batch_id=%s)...", batch_id)
            try:
                zip_url = self._poll_batch(batch_id, pdf_path.name)
            except _TerminalBatchError:
                task_path.unlink(missing_ok=True)
                raise

        # ---- 步骤 4: 下载结果 zip 并完整解压 ----
        logger.info(f"[4/4] 下载结果并解压到 {output_dir} ...")
        self._download_and_extract(zip_url, output_dir)

        markdown_path = output_dir / "full.md"
        if not markdown_path.is_file():
            raise RuntimeError("MinerU output missing full.md")
        task_path.unlink(missing_ok=True)
        logger.info(f"MinerU 完成! Markdown: {markdown_path}")
        return output_dir

    # ---------- 内部方法 ----------

    @staticmethod
    def _read_task(task_path, fingerprint, filename):
        """读取与当前 PDF 匹配的续查任务，不保存凭据或签名 URL。"""
        try:
            task = json.loads(task_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (ValueError, OSError) as error:
            raise RuntimeError(f"无法读取 MinerU 续查记录: {task_path}") from error
        if not isinstance(task, dict) or not isinstance(task.get("batch_id"), str):
            raise RuntimeError(f"无效 MinerU 续查记录: {task_path}")
        if (not task["batch_id"]
                or not isinstance(task.get("filename"), str)
                or not task["filename"]
                or not isinstance(task.get("sha256"), str)
                or len(task["sha256"]) != 64):
            raise RuntimeError(f"无效 MinerU 续查记录: {task_path}")
        if task.get("sha256") == fingerprint and task.get("filename") == filename:
            return task
        logger.info("PDF 内容或文件名已变更，将提交新 MinerU 任务")
        return None

    @staticmethod
    def _save_task(task_path, task):
        """原子保存任务信息，避免中断产生半写入 JSON。"""
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=task_path.parent,
                prefix=".mineru-task-", suffix=".tmp", delete=False,
            ) as stream:
                temporary_path = Path(stream.name)
                json.dump(task, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            temporary_path.replace(task_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _create_batch(self, filename):
        """
        向 MinerU 申请批量文件上传地址。

        POST /api/v4/file-urls/batch

        Args:
            filename: 文件名（含扩展名）。

        Returns:
            (batch_id, file_urls): batch_id 用于后续轮询, file_urls 是上传 URL 列表。

        请求体:
            {
                "files": [{"name": "xxx.pdf"}],   # 可批量，这里只传 1 个
                "model_version": "vlm",           # 使用 vlm 模型，精度最高
                "enable_formula": true,           # 启用公式识别
                "enable_table": true,             # 启用表格识别
                "language": "en"                  # 论文语言为英文
            }
        """
        payload = {
            "files": [{"name": filename}],
            "model_version": "vlm",
            "enable_formula": True,
            "enable_table": True,
            "language": "en",
        }
        resp = self._request_with_retry("post", f"{BASE_URL}/file-urls/batch",
                                        json=payload)
        result = resp.json()

        if result["code"] != 0:
            raise RuntimeError(f"获取上传地址失败: {result.get('msg', '未知错误')}")

        data = result["data"]
        return data["batch_id"], data["file_urls"]

    def _upload_file(self, upload_url, file_path):
        """将本地 PDF 文件 PUT 上传到 OSS 预签名 URL。

        严格遵循 MinerU 官方文档：
        - "No Content-Type header is required when uploading files"
        - 官方示例使用 ``requests.put(url, data=f)``
          (https://mineru.net/api/v4/file-urls/batch)

        因此使用 module-level ``requests.put()`` 而非 self._session
        （self._session 带 ``Content-Type: application/json`` 导致 OSS
        签名校验失败 403）。同时不设自定义 Content-Type header，
        requests 自动使用 ``application/octet-stream`` 匹配 OSS 预签名。

        Parameters
        ----------
        upload_url : str
            OSS 预签名上传地址（来自 _create_batch 的响应）。
        file_path : Path
            本地 PDF 文件路径。
        """
        with open(file_path, "rb") as f:
            data = f.read()
        last_error = None
        for attempt in range(MAX_RETRIES):
            try:
                resp = requests.put(upload_url, data=data, timeout=(10, 120))
                if resp.status_code in (200, 201):
                    return
                raise RuntimeError(f"文件上传失败: HTTP {resp.status_code}")
            except Exception as e:
                last_error = e
                if attempt < MAX_RETRIES - 1:
                    logger.debug(f"MinerU OSS PUT 失败 "
                                 f"(attempt {attempt+1}/{MAX_RETRIES}), "
                                 f"{2**attempt}s 后重试: {e}")
                    time.sleep(2 ** attempt)
        raise RuntimeError(f"文件上传失败: {last_error}")

    def _poll_batch(self, batch_id, filename):
        """
        轮询批量解析任务状态，直到完成或失败。

        GET /api/v4/extract-results/batch/{batch_id}

        响应示例:
            {
                "code": 0,
                "data": {
                    "batch_id": "...",
                    "extract_result": [
                        {
                            "file_name": "demo.pdf",
                            "state": "done",        # pending/running/done/failed
                            "full_zip_url": "https://..."  # 结果 zip 包地址
                        }
                    ]
                }
            }

        Args:
            batch_id: 批量任务 ID。
            filename: 要匹配的文件名。

        Returns:
            str: 结果 zip 包的 URL。
        """
        url = f"{BASE_URL}/extract-results/batch/{batch_id}"
        start = time.monotonic()

        while time.monotonic() - start < POLL_TIMEOUT:
            resp = self._request_with_retry(
                "get", url, deadline=start + POLL_TIMEOUT,
            )
            result = resp.json()

            if str(result["code"]) == "-60012":
                raise _TerminalBatchError("MinerU task not found (code=-60012)")
            if result["code"] != 0:
                raise RuntimeError(f"查询任务状态失败: {result.get('msg')}")

            extract_results = result["data"].get("extract_result", [])
            for item in extract_results:
                if item.get("file_name") == filename:
                    state = item["state"]
                    elapsed = int(time.monotonic() - start)

                    if state == "done":
                        logger.debug(f"[{elapsed}s] MinerU 解析完成")
                        return item["full_zip_url"]

                    if state == "failed":
                        err_code = item.get("err_code", "")
                        err_msg = item.get("err_msg", "未知错误")
                        detail = f" (code={err_code})" if err_code not in (None, "") else ""
                        raise _TerminalBatchError(f"解析失败{detail}: {err_msg}")

                    # 打印进度信息
                    progress = item.get("extract_progress", {})
                    pages_info = ""
                    if progress:
                        pages_info = f" (已解析 {progress.get('extracted_pages', 0)}/{progress.get('total_pages', 0)} 页)"
                    logger.debug(f"[{elapsed}s] MinerU 状态: {state}{pages_info}")
                    break

            remaining = POLL_TIMEOUT - (time.monotonic() - start)
            if remaining > 0:
                time.sleep(min(POLL_INTERVAL, remaining))

        raise TimeoutError(f"轮询超时 ({POLL_TIMEOUT}s)，下次运行将续查 batch_id={batch_id}")

    def _download_and_extract(self, zip_url, output_dir):
        """
        下载结果 zip 包，将全部内容解压到 output_dir。

        MinerU 结果 zip 内文件说明:
            full.md             - 完整 markdown 全文
            images/             - 文中提取的图片
            layout.json         - 版面布局信息
            *_model.json        - 模型识别结果
            *_content_list.json - 内容列表

        Args:
            zip_url:    结果 zip 包的下载 URL。
            output_dir: 解压目标目录（Path 对象）。
        """
        resp = self._request_with_retry("get", zip_url, stream=True)
        resp.raise_for_status()  # 冗余保护 stream 模式下的残留错误

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                    suffix=".zip", delete=False) as tmp:
                tmp_path = tmp.name
                downloaded_bytes = 0
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        downloaded_bytes += len(chunk)
                        if downloaded_bytes > MAX_RESULT_ZIP_BYTES:
                            raise RuntimeError(
                                "MinerU result archive exceeds download size "
                                "limit"
                            )
                        tmp.write(chunk)
            with zipfile.ZipFile(tmp_path, "r") as zf:
                output_dir = Path(output_dir)
                output_dir.mkdir(parents=True, exist_ok=True)
                output_root = output_dir.resolve()
                members = zf.infolist()
                if len(members) > MAX_RESULT_FILES:
                    raise RuntimeError(
                        "MinerU result archive contains too many files"
                    )
                total_size = sum(member.file_size for member in members)
                if total_size > MAX_RESULT_UNCOMPRESSED_BYTES:
                    raise RuntimeError(
                        "MinerU result archive exceeds extraction size limit"
                    )
                for member in members:
                    normalized_name = member.filename.replace("\\", "/")
                    member_path = Path(normalized_name)
                    if (
                        member_path.is_absolute()
                        or ".." in member_path.parts
                        or (
                            member_path.parts
                            and member_path.parts[0].endswith(":")
                        )
                    ):
                        raise RuntimeError(
                            "MinerU result archive contains an unsafe path"
                        )
                    target_path = (output_root / member_path).resolve()
                    try:
                        target_path.relative_to(output_root)
                    except ValueError as error:
                        raise RuntimeError(
                            "MinerU result archive escapes the output directory"
                        ) from error
                    unix_mode = member.external_attr >> 16
                    if stat.S_ISLNK(unix_mode):
                        raise RuntimeError(
                            "MinerU result archive contains a symbolic link"
                        )
                zf.extractall(output_dir)
        finally:
            if tmp_path is not None:
                os.unlink(tmp_path)


# ---------- 快捷函数 ----------

def parse_paper(pdf_path, token, output_dir=None):
    """
    一行调用解析论文 PDF，结果完整解压到目录。

    Args:
        pdf_path:   PDF 文件路径。
        token:      MinerU API token。
        output_dir: (可选) 解压目标目录。

    Returns:
        Path: 解压后的目录路径。

    用法:
        parse_paper("paper.pdf", "your_token")
    """
    return MinerUParser(token).parse_pdf(pdf_path, output_dir)


if __name__ == "__main__":
    token = os.getenv("MINERU_TOKEN", "your-token-placeholder")
    parser = MinerUParser(token)
    dir_path = Path(__file__).parent
    parser.parse_pdf(dir_path / "qdgp-tydj.pdf", dir_path / "qdgp-tydj")
