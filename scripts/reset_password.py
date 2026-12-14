"""在本机为已核实身份的账号签发临时密码。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from app.accounts import reset_password
from beamplanner.config import ConfigError, StartupConfig, add_env_file_option
from beamplanner.storage import init_db, session


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    add_env_file_option(parser)
    args = parser.parse_args()
    try:
        path = StartupConfig(args.env_file).database_target()
    except ConfigError as exc:
        parser.error(str(exc))
    if isinstance(path, Path) and not path.is_file():
        parser.error("账号数据库不存在")
    init_db(path)
    try:
        with session(path) as db:
            username, temporary = reset_password(db, args.username)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"用户名：{username}\n临时密码：{temporary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
