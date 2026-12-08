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
    try:
        settings = load_settings()
    except ValueError as exc:
        parser.error(str(exc))

    from app.server import serve

    if args.host is not None and not args.host.strip():
        parser.error("--host 需要监听地址")
    host = settings.host if args.host is None else args.host
    port = settings.port if args.port is None else args.port
    if port == 0:
        parser.error("--port 或 BEAM_PORT 需要指定固定端口，不能为 0")
    serve(host=host, port=port, settings=settings)


if __name__ == "__main__":
    main()
