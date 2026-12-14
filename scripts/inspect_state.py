from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner_status import FEASIBILITY_URGENCY, INFORMATION_NEEDED, UTILITY  # noqa: E402
from beamplanner.config import ConfigError, StartupConfig, add_env_file_option  # noqa: E402
from beamplanner.storage import (  # noqa: E402
    StoredRecordError,
    get_workspace,
    latest_catalog,
    latest_schedule,
    list_events,
    list_notifications,
    list_proposals,
    session,
    stats,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="查看指定工作区的数据库记录")
    parser.add_argument("--workspace")
    add_env_file_option(parser)
    args = parser.parse_args()
    if args.workspace is None or not args.workspace.strip():
        parser.error("--workspace 需要工作区 ID")
    workspace = args.workspace.strip()
    try:
        db_path = StartupConfig(args.env_file).database_target()
    except ConfigError as exc:
        parser.error(str(exc))
    if isinstance(db_path, Path) and not db_path.is_file():
        parser.error(f"数据库不存在：{db_path}")
    with session(db_path) as connection:
        if get_workspace(connection, workspace) is None:
            parser.error(f"工作区 {workspace!r} 不存在")
        print("stats:", json.dumps(stats(connection, workspace), ensure_ascii=False))
        try:
            catalog = latest_catalog(connection, workspace)
        except StoredRecordError as exc:
            parser.exit(1, f"{exc}\n")
        if catalog:
            print("catalog:", catalog["id"])
            print("coverage:", json.dumps(catalog["coverage"], ensure_ascii=False))
            print("targets/opportunities:", catalog["target_count"], catalog["opportunity_count"])
            proposals = list_proposals(connection, workspace, catalog["id"])
            utility = [item for item in proposals if item["ranking_mode"] == UTILITY]
            feasibility = [item for item in proposals if item["ranking_mode"] == FEASIBILITY_URGENCY]
            unknown = [item for item in proposals if item["ranking_mode"] == INFORMATION_NEEDED]
            print("proposals:", len(proposals), "utility:", len(utility), "feasibility:", len(feasibility), "unknown:", len(unknown))
            for item in utility[:3]:
                print("  U:", item["target_id"], item["duration_s"], item["u_value"], item["g_nats"])
            for item in feasibility[:2]:
                print("  F:", item["target_id"], item["duration_s"], item["expires_at"])
        print("events:", [(item["id"], item["event_type"], item["ranking_mode"]) for item in list_events(connection, workspace)])
        print("notifications:", [(item["id"], item["title"]) for item in list_notifications(connection, workspace)])
        schedule = latest_schedule(connection, workspace)
        if schedule:
            print("schedule:", schedule["id"], "items:", len(schedule["items"]), "validation:", schedule["validation"]["ok"])


if __name__ == "__main__":
    main()
