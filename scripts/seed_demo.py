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
from beamplanner.config import load_settings, project_path  # noqa: E402
from beamplanner.demo import DEMO_DB_PATH, DEMO_WORKSPACE_ID, seed_workspace  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="显式加载演示数据，不影响产品库")
    parser.add_argument("--db", default=DEMO_DB_PATH)
    parser.add_argument("--targets", type=int, default=100)
    parser.add_argument("--no-catalog", action="store_true")
    parser.add_argument("--workspace", default=DEMO_WORKSPACE_ID)
    parser.add_argument("--equipment", default=None)
    parser.add_argument("--username", default="owner")
    parser.add_argument("--password", default=None)
    args = parser.parse_args()

    if not args.workspace.strip():
        parser.error("--workspace 需要工作区 ID")
    if args.targets < 0:
        parser.error("--targets 需要非负整数")
    if not args.db.strip():
        parser.error("--db 需要数据库路径")
    if args.equipment is not None and not args.equipment.strip():
        parser.error("--equipment 需要设备配置文件路径")
    settings = load_settings()
    settings = replace(
        settings,
        db_path=project_path(args.db),
        equipment_path=project_path(args.equipment) if args.equipment is not None else settings.equipment_path,
    )
    init_db(settings.db_path)
    print(f"演示数据目标库：{settings.db_path}")
    username = args.username.strip()
    try:
        with session(settings.db_path) as connection:
            user = get_user_by_username(connection, username)
            if user is None:
                password = secrets.token_urlsafe(9) if args.password is None else args.password
                try:
                    user = create_user(connection, username, password, display_name=username)
                except ValueError as exc:
                    print(f"演示账号创建失败：{exc}")
                    raise SystemExit(1) from None
                print(f"演示账号：{username} / {password}")
            else:
                print(f"演示账号：{username} 已存在，未修改密码")
            summary = seed_workspace(
                connection,
                settings,
                workspace_id=args.workspace.strip(),
                user_id=user["id"],
                with_catalog=not args.no_catalog,
                target_count=args.targets,
            )
    except (OSError, ValueError) as exc:
        raise SystemExit(f"演示库准备失败：{exc}") from None
    for key, value in summary.items():
        print(f"{key}: {value}")
    print(f"启动演示库：BEAM_DB_PATH={settings.db_path}")


if __name__ == "__main__":
    main()
