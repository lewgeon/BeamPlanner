from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner_status import ACTIVE, DISABLED  # noqa: E402
from beamplanner.auth import create_user, get_user_by_username, set_user_status  # noqa: E402
from beamplanner.config import load_settings, project_path  # noqa: E402
from beamplanner.storage import audit, init_db, session  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="在本机创建或维护平台管理员")
    parser.add_argument("--username", required=True)
    parser.add_argument("--password", default=None)
    parser.add_argument("--display-name", default=None)
    parser.add_argument("--set-status", choices=(ACTIVE, DISABLED), help="启用或停用已有管理员")
    parser.add_argument("--db", default=None)
    args = parser.parse_args()
    if args.set_status and (args.password is not None or args.display_name is not None):
        parser.error("--set-status 仅更新状态，不能同时指定密码或显示名")
    if args.db is not None and not args.db.strip():
        parser.error("--db 需要数据库路径")

    settings = load_settings()
    db_path = settings.db_path if args.db is None else project_path(args.db)
    init_db(db_path)
    try:
        with session(db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            if args.set_status:
                user = get_user_by_username(connection, args.username)
                if not user or user["role"] != "admin":
                    raise ValueError("找不到指定的平台管理员")
                if user["status"] != args.set_status:
                    if args.set_status == DISABLED and not connection.execute(
                        f"SELECT 1 FROM users WHERE role='admin' AND status='{ACTIVE}' AND id != ? LIMIT 1",
                        (user["id"],),
                    ).fetchone():
                        raise ValueError("至少保留一个启用的平台管理员")
                    set_user_status(connection, user["id"], args.set_status)
                    audit(connection, None, "user", user["id"], f"user_{args.set_status}", "cli", user["username"])
            else:
                password = args.password if args.password is not None else secrets.token_urlsafe(9)
                user = create_user(connection, args.username, password, display_name=args.display_name, role="admin",
                                   temporary_password=True)
                audit(connection, None, "user", user["id"], "user_created", "cli", user["username"])
    except ValueError as exc:
        print(f"操作失败：{exc}")
        return 1
    print(f"数据库：{db_path}")
    if args.set_status:
        state = "启用" if args.set_status == ACTIVE else "停用"
        print(f"管理员 {user['username']} 已{state}")
    else:
        print(f"管理员：{user['username']}")
        if args.password is None:
            print(f"临时密码：{password}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
