from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import load_settings, project_path  # noqa: E402
from beamplanner.demo import DEMO_DB_PATH  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402
from beamplanner.target_library import ImportRequest, import_library, prepare_batch  # noqa: E402
from beamplanner.utils import utcnow  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="为真实目标库保存 CAD 快照及固定批次的 SBDB 档案")
    parser.add_argument("--db")
    parser.add_argument("--source", choices=("real",))
    parser.add_argument("--start", type=date.fromisoformat, help="CAD 区间的起始日期，默认当天 UTC")
    parser.add_argument("--years", type=int)
    parser.add_argument("--dist-max", type=float)
    parser.add_argument("--evaluate-limit", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true")
    mode.add_argument("--refresh-range", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    request = ImportRequest(args.start, args.years, args.dist_max, args.evaluate_limit, args.resume, args.refresh_range)
    try:
        settings = load_settings()
        if args.source is None and settings.target_source != "real":
            raise ValueError("请设置 BEAM_TARGET_SOURCE=real 或显式指定 --source real")
        path = project_path(args.db) if args.db is not None else settings.db_path
        if path.resolve() == project_path(DEMO_DB_PATH).resolve():
            raise ValueError("真实目标库需要独立数据库，请通过 --db 指定真实库")
        request.validate()
        started = time.perf_counter()
        today = utcnow().date()
        if args.dry_run:
            if path.is_file():
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
                    connection.row_factory = sqlite3.Row
                    state, skipped = prepare_batch(connection, request, today=today)
            else:
                state, skipped = prepare_batch(None, request, today=today)
        else:
            init_db(path)
            with session(path) as connection:
                state, skipped = prepare_batch(connection, request, today=today)
                if not skipped:
                    state = import_library(connection, state)
        print(json.dumps({"db": str(path), "dry_run": args.dry_run, "skipped": skipped,
                          "elapsed_s": round(time.perf_counter() - started, 3), **state}, ensure_ascii=False))
        return int(not args.dry_run and state["status"] != "complete")
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"初始化失败：{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
