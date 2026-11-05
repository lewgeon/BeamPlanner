from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import load_settings  # noqa: E402
from beamplanner.sources import fetch_cad_snapshot  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="抓取获准公开来源并保存快照")
    parser.add_argument("--start", default="2027-01-01")
    parser.add_argument("--end", default="2027-01-31")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--workspace", default=None)
    args = parser.parse_args()
    settings = load_settings()
    workspace = args.workspace or settings.default_workspace
    init_db(settings.db_path)
    with session(settings.db_path) as connection:
        result = fetch_cad_snapshot(
            connection,
            workspace_id=workspace,
            settings=settings,
            start=args.start,
            end=args.end,
            dry_run=args.dry_run,
        )
    print(result)


if __name__ == "__main__":
    main()