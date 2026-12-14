from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import StartupConfig, add_env_file_option  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402
from beamplanner.survey_cache import evaluate_library  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="在本地预先评估工作区的所有真实目标")
    parser.add_argument("--workspace", required=True)
    add_env_file_option(parser)
    args = parser.parse_args()
    try:
        config = StartupConfig(args.env_file)
        config.target_source(expected="real")
        db_path = config.database(purpose="real")
        init_db(db_path)
        with session(db_path) as connection:
            for done, total in evaluate_library(connection, args.workspace):
                print(f"已评估 {done}/{total} 个目标", flush=True)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"本地评估失败：{exc}\n")


if __name__ == "__main__":
    main()
