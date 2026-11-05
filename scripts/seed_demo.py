from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import load_settings  # noqa: E402
from beamplanner.demo import seed_workspace  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--targets", type=int, default=100)
    parser.add_argument("--no-catalog", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    init_db(settings.db_path)
    with session(settings.db_path) as connection:
        summary = seed_workspace(
            connection,
            settings,
            with_catalog=not args.no_catalog,
            target_count=args.targets,
        )
    for key, value in summary.items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()