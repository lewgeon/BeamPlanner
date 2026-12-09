from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import ConfigError, StartupConfig, add_env_file_option  # noqa: E402
from beamplanner.sources import cad_url, fetch_cad_snapshot  # noqa: E402
from beamplanner.storage import get_workspace, init_db, session  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="抓取获准公开来源并保存快照")
    parser.add_argument("--start", default="2027-01-01")
    parser.add_argument("--end", default="2027-01-31")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--workspace")
    add_env_file_option(parser)
    args = parser.parse_args()
    if args.workspace is None or not args.workspace.strip():
        parser.error("--workspace 需要工作区 ID")
    try:
        db_path = StartupConfig(args.env_file).database()
    except ConfigError as exc:
        parser.error(str(exc))
    workspace = args.workspace.strip()
    if args.dry_run:
        print({"workspace": workspace, "dry_run": True, "url": cad_url(args.start, args.end),
               "method": "GET", "expected": "JPL CAD JSON"})
        return
    init_db(db_path)
    with session(db_path) as connection:
        if get_workspace(connection, workspace) is None:
            parser.error(f"工作区 {workspace!r} 不存在，请用 --workspace 指定数据库中已有的工作区")
        result = fetch_cad_snapshot(
            connection,
            workspace_id=workspace,
            start=args.start,
            end=args.end,
        )
    print({"workspace": workspace, **result})


if __name__ == "__main__":
    main()
