"""Manually send an existing Markdown report, independent of the pipeline."""

import argparse
import logging
import os
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from extensions.email.delivery import _deliver
from extensions.email.mail_config import (
    AUTO_REPORT_DIR,
    USER_REPORT_DIR,
    _load_environment,
    _template_name,
    load_email_recipients,
)


def _build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。

    Returns
    -------
    argparse.ArgumentParser
    """
    parser = argparse.ArgumentParser(
        description="PaperCrawler 邮件发送工具 —— 发送指定报告",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  %(prog)s --report report_20260726.md\n"
            "  %(prog)s --report report_20260726.md --recipients a@x.com,b@y.com\n"
            "  %(prog)s --report report_20260726.md --dry-run\n"
        ),
    )

    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--no-updates", action="store_true", help="发送无更新通知，不附报告")
    parser.add_argument("--template", help="模板名称，如 default、detailed 或 funny")
    source.add_argument(
        "--report",
        type=str,
        metavar="FILENAME",
        help="报告路径或文件名（按 auto/、user/ 顺序查找）",
    )
    parser.add_argument(
        "--recipients",
        type=str,
        default=None,
        metavar="a@x.com,b@y.com",
        help="收件人列表（逗号分隔），覆盖默认收件人配置",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="干跑模式：仅打印发送计划，不实际发送",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default=os.getenv("LOG_LEVEL", "INFO"),
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="日志级别（默认从环境变量 LOG_LEVEL 读取，未设置则为 INFO）",
    )

    return parser


def _find_report_file(filename: str) -> Path:
    path = Path(filename).expanduser()
    candidates = [path] if path.name != filename else [
        AUTO_REPORT_DIR / path, USER_REPORT_DIR / path, path,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(f"Report not found: {filename}")


def main(argv=None) -> int:
    """发送报告或检查发送计划。

    Parameters
    ----------
    argv : list[str], optional
        命令行参数。

    Returns
    -------
    int
        成功返回 0，发送失败返回 1。参数或配置错误由 argparse 以 2 退出。
    """
    _load_environment()
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level)
    try:
        report = _find_report_file(args.report) if args.report is not None else None
        recipients = (
            load_email_recipients() if args.recipients is None else
            [address.strip() for address in args.recipients.split(",") if address.strip()]
        )
        _deliver(report, recipients, args.template or _template_name(), dry_run=args.dry_run)
    except (ValueError, FileNotFoundError) as error:
        parser.error(str(error))
    except OSError as error:
        logging.getLogger(__name__).error("Delivery failed (%s)", type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
