from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from app.render import render_page  # noqa: E402
from app.server import BeamHandler  # noqa: E402
from beamplanner.config import load_settings  # noqa: E402
from beamplanner.storage import list_events, list_proposals, session  # noqa: E402


def main() -> None:
    settings = load_settings()
    handler = object.__new__(BeamHandler)
    handler.settings = settings
    workspace = settings.default_workspace
    with session(settings.db_path) as connection:
        proposal = next(
            item for item in list_proposals(connection, workspace) if item["ranking_mode"] == "utility"
        )
        event = list_events(connection, workspace)[0]
    queries = {
        "equipment": {"tab": ["equipment"], "workspace": [workspace]},
        "catalog": {"tab": ["catalog"], "workspace": [workspace]},
        "events": {"tab": ["events"], "workspace": [workspace], "event": [event["id"]]},
        "proposal": {"tab": ["proposal"], "workspace": [workspace], "proposal": [proposal["id"]]},
        "schedule": {"tab": ["schedule"], "workspace": [workspace]},
    }
    for name, query in queries.items():
        ctx = handler._context(query)
        page = render_page(ctx)
        print(name, len(page), "None" in page)


if __name__ == "__main__":
    main()