from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.auth import create_user, get_user_by_username  # noqa: E402
from beamplanner.config import (  # noqa: E402
    load_equipment,
    load_settings,
    project_path,
)
from beamplanner.demo import DEMO_DB_PATH, DEMO_WORKSPACE_ID  # noqa: E402
from beamplanner.storage import (  # noqa: E402
    add_workspace_member,
    audit,
    create_workspace,
    get_workspace,
    init_db,
    latest_profile,
    save_profile,
    session,
    workspace_member_role,
)


def _remove_database(path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(f"{path}{suffix}")
        if candidate.exists():
            candidate.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="准备一个空的演示工作区；重复执行不会删除同库的其他演示场景")
    parser.add_argument("--db", default=DEMO_DB_PATH)
    parser.add_argument("--workspace", default=DEMO_WORKSPACE_ID)
    parser.add_argument("--workspace-name", default="演示观测站（合成）")
    parser.add_argument("--username", default="owner")
    parser.add_argument("--password", default=None)
    parser.add_argument("--display-name", default="演示观测员")
    parser.add_argument("--equipment", default=None)

    # 添加互斥参数。--force和--recreate-db是互斥的
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="重置指定工作区，保留同库其他工作区")
    mode.add_argument(
        "--recreate-db",
        action="store_true",
        help="删除整个演示库后重建，会清空所有演示场景",
    )

    args = parser.parse_args()

    if not args.db.strip():
        parser.error("--db 需要数据库路径")
    settings = load_settings()

    db_path = project_path(args.db)
    if db_path.resolve() == settings.db_path.resolve():
        print(f"拒绝执行：{db_path} 是当前产品库，演示准备必须使用独立数据库")
        return 1

    workspace_id = args.workspace.strip()
    if not workspace_id:
        print("拒绝执行：工作区 ID 不能为空")
        return 1
    username = args.username.strip()
    if not username:
        print("拒绝执行：账号不能为空")
        return 1

    if args.equipment is not None and not args.equipment.strip():
        parser.error("--equipment 需要设备配置文件路径")
    equipment_path = settings.equipment_path if args.equipment is None else project_path(args.equipment)
    password = args.password

    if args.recreate_db and db_path.exists():
        try:
            _remove_database(db_path)
        except OSError as exc:
            print(f"删除数据库失败：{exc}；请先停止使用该库的服务")
            return 1

    init_db(db_path)

    created_user = False
    created_workspace = False
    created_profile = False
    reset = False
    try:
        with session(db_path) as connection:
            workspace = get_workspace(connection, workspace_id)
            user = get_user_by_username(connection, username)

            if user is not None and user["role"] != "member":
                print(f"拒绝执行：账号 {username} 不是业务账号，不能作为工作区 owner")
                return 1
            if workspace is not None and not workspace["simulation"]:
                print(f"拒绝执行：工作区 {workspace_id} 不是合成工作区，未修改")
                return 1
            role = None
            if workspace is not None and user is not None:
                role = workspace_member_role(connection, workspace_id, user["id"])
                if role is not None and role != "owner":
                    print(f"拒绝执行：账号 {username} 在该工作区中的角色不是 owner")
                    return 1

            needs_profile = (
                workspace is None
                or args.force
                or latest_profile(connection, workspace_id) is None
            )
            profile = None
            if needs_profile:
                try:
                    profile = load_equipment(equipment_path)
                except (OSError, ValueError, KeyError) as exc:
                    print(f"读取设备配置失败：{exc}")
                    return 1
                # 把toml中的配置修改一下作为demo库的配置
                profile["identity"]["id"] = f"eq-{workspace_id}"
                profile["identity"]["version"] = "1"

            if user is None:
                if password is None:
                    password = secrets.token_urlsafe(12)
                user = create_user(
                    connection,
                    username,
                    password,
                    display_name=args.display_name,
                )
                created_user = True

            if args.force and workspace is not None:
                connection.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
                audit(
                    connection,
                    workspace_id,
                    "workspace",
                    workspace_id,
                    "workspace_reset",
                    user["id"],
                    "演示准备脚本重置工作区",
                )
                workspace = None
                reset = True

            if workspace is None:
                create_workspace(
                    connection,
                    workspace_id,
                    args.workspace_name,
                    simulation=True,
                )
                add_workspace_member(connection, workspace_id, user["id"], role="owner")
                created_workspace = True
                audit(
                    connection,
                    workspace_id,
                    "workspace",
                    workspace_id,
                    "workspace_created",
                    user["id"],
                    "演示准备脚本创建空工作区",
                )
            elif role is None:
                add_workspace_member(connection, workspace_id, user["id"], role="owner")
                audit(
                    connection,
                    workspace_id,
                    "member",
                    user["id"],
                    "workspace_member_added",
                    user["id"],
                    "演示准备脚本添加 owner",
                )

            if profile is not None:
                save_profile(connection, workspace_id, profile)
                created_profile = True
                audit(
                    connection,
                    workspace_id,
                    "equipment",
                    profile["identity"]["id"],
                    "equipment_created",
                    user["id"],
                    "版本 1",
                )
    except (ValueError, KeyError, OSError) as exc:
        print(f"操作失败：{exc}")
        return 1

    workspace_label = (
        args.workspace_name if workspace is None else workspace["name"]
    )
    workspace_state = "已重置" if reset else ("已创建" if created_workspace else "已存在")
    user_state = "已创建" if created_user else "已存在，未修改密码"
    profile_state = "已创建 v1" if created_profile else "已存在，跳过"

    print(f"数据库：{db_path}")
    print(f"工作区：{workspace_id}（{workspace_label}，{workspace_state}）")
    print(f"owner：{username}（{user_state}）")
    if created_user and args.password is None:
        print(f"临时密码：{password}")
    elif created_user:
        print("密码：使用命令行传入的值")
    print(f"设备配置：{profile_state}")
    print("未生成：目标、目录、事件、日程")
    print("启动命令：")
    print(f'  $env:BEAM_DB_PATH="{db_path}"')
    print("  python run.py --port 8010")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
