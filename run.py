from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import ConfigError, StartupConfig, add_env_file_option


def main() -> None:
    parser = argparse.ArgumentParser(description="beamplanner v2")
    add_env_file_option(parser)
    args = parser.parse_args()
    try:
        config = StartupConfig(args.env_file)
        settings = config.settings()
    except ConfigError as exc:
        parser.error(str(exc))

    print(f"启动配置：{config.path}")
    from app.server import ListenError, serve

    try:
        serve(settings=settings)
    except ListenError as exc:
        parser.error(f"{config.path}：{exc}")


if __name__ == "__main__":
    main()
