#!/usr/bin/env python
"""
tools/import_local_pdf.py — 手动导入本地 PDF 到 MinerU 解析队列

通过 --doi 和 --pdf 参数手动将本地 PDF 文件导入 MinerU 解析队列。
脚本会校验 PDF 文件合法性，将文件复制到 MinerU 输出目录，并将数据库中
该论文的 MinerU 解析状态重置为 pending，以便下次 daily 调度自动复用
该 PDF 进行 MinerU 解析，跳过下载步骤。

用法:
    python tools/import_local_pdf.py --doi <DOI> --pdf <PATH_TO_PDF>

示例:
    python tools/import_local_pdf.py \\
        --doi 10.1038/s41567-026-03184-9 \\
        --pdf /path/to/paper.pdf
"""

import argparse
import shutil
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

# 项目根目录（脚本在 tools/ 下，上溯一级）
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from config import DB_PATH, MINERU_OUTPUT_DIR
from db.database import DatabaseClient
from local_pdf import local_pdf_path


def validate_pdf(file_path: Path) -> None:
    """校验文件是否为合法的 PDF 文件。

    检查文件是否存在，并读取头部至少 5 字节确认以 ``b'%PDF-'`` 开头。

    Parameters
    ----------
    file_path : Path
        待校验的 PDF 文件路径。

    Raises
    ------
    SystemExit
        文件不存在时 exit code 1，头部校验失败时 exit code 2。
    """
    if not file_path.exists():
        print(f"错误: PDF 文件不存在: {file_path}", file=sys.stderr)
        sys.exit(1)

    with open(file_path, "rb") as f:
        header = f.read(5)
    if header != b'%PDF-':
        print(
            f"错误: 文件头部校验失败 (期望 b'%PDF-', 实际 {header!r}): {file_path}",
            file=sys.stderr,
        )
        sys.exit(2)


def import_pdf(doi: str, source: Path) -> tuple[Path, int]:
    """校验论文和 PDF，原子替换文件后提交待解析状态。

    Parameters
    ----------
    doi : str
        论文 DOI，查询时忽略大小写，文件路径使用数据库内的 DOI。
    source : Path
        待导入的本地 PDF。

    Returns
    -------
    tuple of Path and int
        目标 PDF 路径及更新的数据库行数。

    Raises
    ------
    SystemExit
        源文件无法校验，或 DOI 尚未入库。后者返回退出码 3。
    """
    validate_pdf(source)
    with DatabaseClient(DB_PATH) as db:
        db.init_db_papers()
        with db.conn:
            paper = db.conn.execute(
                """SELECT doi FROM papers WHERE LOWER(doi) = LOWER(?)
                   ORDER BY doi = ? DESC, id LIMIT 1""",
                (doi, doi),
            ).fetchone()
            rowcount = db.reset_mineru_parse(
                paper["doi"], imported_pdf=True,
            ) if paper else 0
            if not rowcount:
                print(
                    f"错误: DOI '{doi}' 尚未入库，请先运行 Phase A-E。",
                    file=sys.stderr,
                )
                sys.exit(3)

            destination = local_pdf_path(MINERU_OUTPUT_DIR, paper["doi"])
            destination.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=destination.parent, delete=False) as staged:
                staged_path = Path(staged.name)
                try:
                    staged.close()
                    shutil.copy2(source, staged_path)
                    staged_path.replace(destination)
                finally:
                    staged_path.unlink(missing_ok=True)
    return destination, rowcount


def main():
    """读取命令行参数并导入 PDF。"""
    parser = argparse.ArgumentParser(
        description="手动导入本地 PDF 到 MinerU 解析队列",
    )
    parser.add_argument(
        "--doi",
        required=True,
        help="论文 DOI（原始形式，含 '/'，例如 10.1038/s41567-026-03184-9）",
    )
    parser.add_argument(
        "--pdf",
        required=True,
        help="本地 PDF 文件路径",
    )
    args = parser.parse_args()

    doi = args.doi
    pdf_path = Path(args.pdf)

    try:
        destination, rowcount = import_pdf(doi, pdf_path)
        print(f"PDF 已落盘: {destination}")
        print(f"数据库状态已更新: DOI={doi}, 影响行数={rowcount}")
    except Exception as e:
        print(f"错误: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
