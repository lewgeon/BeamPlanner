from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import load_settings  # noqa: E402
from beamplanner.storage import (  # noqa: E402
    latest_catalog,
    latest_schedule,
    list_events,
    list_notifications,
    list_proposals,
    session,
    stats,
)


def main() -> None:
    settings = load_settings()
    with session(settings.db_path) as connection:
        workspace = settings.default_workspace
        print("stats:", json.dumps(stats(connection, workspace), ensure_ascii=False))
        catalog = latest_catalog(connection, workspace)
        if catalog:
            print("catalog:", catalog["id"])
            print("coverage:", json.dumps(catalog["coverage"], ensure_ascii=False))
            print("targets/opportunities:", catalog["target_count"], catalog["opportunity_count"])
            proposals = list_proposals(connection, workspace, catalog["id"])
            utility = [item for item in proposals if item["ranking_mode"] == "utility"]
            feasibility = [item for item in proposals if item["ranking_mode"] == "feasibility_urgency"]
            unknown = [item for item in proposals if item["ranking_mode"] == "information_needed"]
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