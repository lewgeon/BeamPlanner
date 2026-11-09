from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import load_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="beamplanner v2")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()
    settings = load_settings()

    from app.server import serve

    host = args.host or settings.host
    port = args.port or settings.port
    print(f"beamplanner v2 运行于 http://{host}:{port}")
    print(f"数据库：{settings.db_path}")
    serve(host=host, port=port, settings=settings)


if __name__ == "__main__":
    main()