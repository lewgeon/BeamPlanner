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

from beamplanner.config import StartupConfig, add_env_file_option  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402
from beamplanner.target_library import ImportRequest, backfill_orbits, import_library, prepare_batch  # noqa: E402
from beamplanner.utils import utcnow  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="为真实目标库保存 CAD 快照及固定批次的 SBDB 档案")
    parser.add_argument("--start", type=date.fromisoformat, help="CAD 区间的起始日期，默认当天 UTC")
    parser.add_argument("--years", type=int)
    parser.add_argument("--dist-max", type=float)
    parser.add_argument("--evaluate-limit", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true")
    mode.add_argument("--refresh-range", action="store_true")
    mode.add_argument("--backfill-orbits", action="store_true", help="为 CAD 库中剩余目标批量补取 SBDB 轨道")
    parser.add_argument("--dry-run", action="store_true")
    add_env_file_option(parser)
    args = parser.parse_args()
    request = ImportRequest(args.start, args.years, args.dist_max, args.evaluate_limit, args.resume, args.refresh_range)
    try:
        config = StartupConfig(args.env_file)
        config.target_source(expected="real")
        path = config.database(purpose="real")
        request.validate()
        started = time.perf_counter()
        if args.backfill_orbits:
            if any(value is not None for value in (args.start, args.years, args.dist_max, args.evaluate_limit)):
                parser.error("--backfill-orbits 沿用已初始化的 CAD 范围")
            if args.dry_run:
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
                    connection.row_factory = sqlite3.Row
                    result = backfill_orbits(connection, dry_run=True)
            else:
                init_db(path)
                with session(path) as connection:
                    result = backfill_orbits(connection)
            print(json.dumps({"db": str(path), "dry_run": args.dry_run,
                              "elapsed_s": round(time.perf_counter() - started, 3), **result}, ensure_ascii=False))
            return int(bool(result["failed_designations"] or result["zero_result_designations"]))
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
