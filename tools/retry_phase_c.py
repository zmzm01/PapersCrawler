"""Inspect or retry one pending or failed publisher article."""

import argparse
import logging
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import DB_PATH, load_publishers  # noqa: E402
from db.database import DatabaseClient  # noqa: E402
from pipeline.phase_c import SCRAPER_MAP, _scrape_publisher  # noqa: E402


def _inspect(connection, doi):
    paper = connection.execute(
        "SELECT * FROM papers WHERE doi = ? COLLATE NOCASE", (doi,),
    ).fetchone()
    if paper is None:
        print("找不到 DOI")
        return None
    if "article_filter" in paper.keys() and paper["article_filter"] not in (None, "keep"):
        print("已排除，请先在人工处理中心恢复")
        return None
    publisher = paper["publisher"]
    status = paper["publisher_page_fetched_status"]
    print(paper["doi"], publisher, status, paper["publisher_page_failure_kind"] or "")
    enabled = {item["publisher"] for item in load_publishers() if item.get("enabled", True)}
    if publisher not in enabled or publisher not in SCRAPER_MAP:
        print("出版社未启用或无解析器")
        return None
    if status not in ("pending", "failed") or not paper["page_url"]:
        print("仅可重试有文章链接的待处理或失败论文")
        return None
    release = connection.execute(
        "SELECT retry_at FROM publisher_rate_limits WHERE publisher = ?", (publisher,),
    ).fetchone()
    until = release[0] if release else 0
    if paper["publisher_page_retry_after"]:
        until = max(until, datetime.fromisoformat(paper["publisher_page_retry_after"]).timestamp())
    if until > time.time():
        print("冷却至", datetime.fromtimestamp(until).isoformat(timespec="seconds"))
        return None
    return paper


def main(argv=None):
    """Inspect a DOI and optionally perform its Phase C request.

    Parameters
    ----------
    argv : list of str, optional
        CLI arguments.

    Returns
    -------
    int
        Zero if ready or successful, one if unresolved, two if ineligible.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("doi")
    parser.add_argument("--run", action="store_true", help="执行单篇抓取，默认只读预览")
    args = parser.parse_args(argv)
    doi = args.doi.strip()
    path = Path(os.environ.get("PAPERSCRAWLER_RETRY_DB", DB_PATH)).resolve()
    if not args.run:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            if _inspect(conn, doi) is None:
                return 2
            print("可重试，加 --run 执行")
            return 0
    logging.basicConfig(level=logging.INFO)
    with DatabaseClient(path) as database:
        paper = _inspect(database.conn, doi)
        if paper is None:
            return 2
        _scrape_publisher(database, paper["publisher"], [paper], manual=True)
        status = database.conn.execute(
            "SELECT publisher_page_fetched_status FROM papers WHERE id = ?", (paper["id"],),
        ).fetchone()
        print("重试结果", status[0] if status else "记录不存在")
        return 0 if status and status[0] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
