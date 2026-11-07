from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.auth import create_user  # noqa: E402
from beamplanner.config import load_settings  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402


def _path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def main() -> int:
    parser = argparse.ArgumentParser(description="创建第一个平台管理员")
    parser.add_argument("--username", required=True)
    parser.add_argument("--password", default=None)
    parser.add_argument("--display-name", default=None)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    settings = load_settings()
    db_path = _path(args.db) if args.db else settings.db_path
    password = args.password or secrets.token_urlsafe(9)
    init_db(db_path)
    with session(db_path) as connection:
        try:
            user = create_user(
                connection,
                args.username,
                password,
                display_name=args.display_name,
                role="admin",
            )
        except ValueError as exc:
            print(f"创建失败：{exc}")
            return 1
    print(f"数据库：{db_path}")
    print(f"管理员：{user['username']} / {password}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())