from __future__ import annotations

import argparse
import secrets
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.auth import create_user, get_user_by_username  # noqa: E402
from beamplanner.config import load_settings  # noqa: E402
from beamplanner.demo import seed_workspace  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402


def _path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def main() -> None:
    parser = argparse.ArgumentParser(description="显式加载演示数据，不影响产品库")
    parser.add_argument("--db", default="data/demo.db")
    parser.add_argument("--targets", type=int, default=100)
    parser.add_argument("--no-catalog", action="store_true")
    parser.add_argument("--workspace", default="ws-demo")
    parser.add_argument("--equipment", default=None)
    parser.add_argument("--username", default=None)
    parser.add_argument("--password", default=None)
    args = parser.parse_args()

    settings = load_settings()
    settings = replace(
        settings,
        db_path=_path(args.db),
        default_workspace=args.workspace,
        equipment_path=_path(args.equipment) if args.equipment else settings.equipment_path,
    )
    init_db(settings.db_path)
    print(f"演示数据目标库：{settings.db_path}")
    username = (args.username or settings.demo_user).strip()
    password = args.password or secrets.token_urlsafe(9)
    with session(settings.db_path) as connection:
        summary = seed_workspace(
            connection,
            settings,
            with_catalog=not args.no_catalog,
            target_count=args.targets,
        )
        if get_user_by_username(connection, username) is not None:
            print(f"演示账号：{username} 已存在，未修改密码")
        else:
            try:
                create_user(
                    connection,
                    username,
                    password,
                    display_name=username,
                    user_id=settings.demo_user,
                )
            except ValueError as exc:
                print(f"演示账号创建失败：{exc}")
                raise SystemExit(1)
            print(f"演示账号：{username} / {password}")
    for key, value in summary.items():
        print(f"{key}: {value}")
    print(f"启动演示库：BEAM_DB_PATH={settings.db_path}")


if __name__ == "__main__":
    main()