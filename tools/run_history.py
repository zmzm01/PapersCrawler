#!/usr/bin/env python3
"""Read completed PapersCrawler runs from the local SQLite history."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import DB_PATH  # noqa: E402
from pipeline.run_history import list_runs  # noqa: E402


def main(argv=None):
    """Print a page of runs in human-readable or JSON format."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("daily", "weekly", "all", "custom"))
    parser.add_argument("--start", metavar="YYYY-MM-DD")
    parser.add_argument("--end", metavar="YYYY-MM-DD")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        page = list_runs(
            DB_PATH, mode=args.mode, start=args.start, end=args.end,
            limit=args.limit, offset=args.offset,
        )
    except ValueError as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(page, ensure_ascii=False, indent=2))
        return
    if not page["runs"]:
        print("没有匹配的运行历史。")
        return
    print("完成时间\t模式\t状态\tRSS 新增\tCrossref 新增\tE A/B/C/D\tE3 A/B/C/D\t最终失败")
    for run in page["runs"]:
        metrics = run["metrics"]
        discovery = metrics.get("discovery", {})
        categories = metrics.get("categories", {})
        phases = {phase["name"]: phase["status"] for phase in run["phases"]}
        classifications = [
            "/".join(str(categories[phase][cat]) for cat in "ABCD")
            if phase in categories and phases.get(phase) in {"success", "failed"}
            else "—"
            for phase in ("E", "E3")
        ]
        failures = ", ".join(
            f"{phase}={count}" for phase, count in metrics.get("failure_counts", {}).items()
            if count
        )
        print(*(
            run["finished_at"], run["mode"], run["status"],
            discovery.get("A-RSS", 0), discovery.get("A-CR", 0),
            *classifications, failures or "—",
        ), sep="\t")
    if page["has_more"]:
        print(f"下一页 --offset {args.offset + args.limit}")


if __name__ == "__main__":
    main()
