from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import load_settings
from beamplanner.demo import ensure_seeded, seed_workspace
from beamplanner.storage import init_db, session


def main() -> None:
    parser = argparse.ArgumentParser(description="beamplanner v2")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--seed", action="store_true")
    parser.add_argument("--targets", type=int, default=100)
    parser.add_argument("--no-catalog", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    init_db(settings.db_path)
    with session(settings.db_path) as connection:
        if args.seed:
            summary = seed_workspace(
                connection,
                settings,
                with_catalog=not args.no_catalog,
                target_count=args.targets,
            )
            print("演示数据：", summary)
        elif settings.auto_seed:
            summary = ensure_seeded(connection, settings)
            if summary:
                print("首次启动载入演示数据：", summary)
    from app.server import serve

    host = args.host or settings.host
    port = args.port or settings.port
    print(f"beamplanner v2 运行于 http://{host}:{port}")
    print("当前为合成工作区。")
    serve(host=host, port=port, settings=settings)


if __name__ == "__main__":
    main()
