from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from beamplanner.config import DEMO_ENV_FILE, ConfigError, StartupConfig, add_env_file_option  # noqa: E402
from beamplanner.demo import DEMO_WORKSPACE_ID  # noqa: E402
from beamplanner.storage import session, write_transaction  # noqa: E402
from demo_scripts import common, inject, scenarios  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False)
    add_env_file_option(shared, default=DEMO_ENV_FILE)
    shared.add_argument("--workspace", default=DEMO_WORKSPACE_ID)
    shared.add_argument("--username", default="owner")
    shared.add_argument("--workspace-name", default=common.DEFAULT_WORKSPACE_NAME)
    shared.add_argument("--display-name", default=common.DEFAULT_DISPLAY_NAME)
    shared.add_argument("--password", default=None)
    shared.add_argument("--keep-audit", action="store_true", help="场景切换时保留审计日志")

    parser = argparse.ArgumentParser(
        description="准备、切换或检查演示库；场景切换会清空目标及其派生业务数据"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("empty", parents=[shared], help="准备空库；随后用 inject 注入一个目标")
    full = sub.add_parser("full", parents=[shared], help="准备全面库；随后用 inject 注入多个目标")
    full.add_argument("--targets", type=int, default=100)
    full.add_argument("--per-month", type=int, default=8, choices=range(2, 21), metavar="2-20")
    sub.add_parser("live", parents=[shared], help="实时数据（不可用）")
    inject_parser = sub.add_parser("inject", parents=[shared], help="向 empty 或 full 准备的场景注入目标")
    inject_parser.add_argument("--target", default="demo-xa1")
    inject_parser.add_argument("--start", default=None)
    inject_parser.add_argument("--end", default=None)
    inject_parser.add_argument("--coarse-step", type=int, default=None)
    inject_parser.add_argument("--refine-step", type=int, default=None)
    sub.add_parser("status", parents=[shared], help="只读查看当前演示库")
    return parser


def _skeleton(connection, equipment, args):
    return common.ensure_skeleton(
        connection,
        equipment,
        workspace_id=args.workspace,
        workspace_name=args.workspace_name,
        username=args.username,
        display_name=args.display_name,
        password=args.password,
    )


def main() -> int:
    args = _parser().parse_args()
    try:
        config = StartupConfig(args.env_file)
        config.target_source(expected="demo")
        db_path = config.database(purpose="demo")
        equipment = config.equipment() if args.command in {"empty", "full"} else None
    except ConfigError as exc:
        print(f"拒绝执行：{exc}")
        return 1

    if args.command == "live":
        print("当前演示库不支持实时数据。")
        return 1

    if args.command == "inject" and not db_path.is_file():
        print("演示库尚未准备。请先用 empty 或 full 建立场景。")
        return 1

    try:
        if args.command == "status":
            if not db_path.exists():
                print(f"数据库不存在：{db_path}")
                return 0
            with session(db_path) as connection:
                common.print_status(db_path, connection, args.workspace)
            return 0

        with common.open_demo(db_path) as connection:
            if args.command == "inject":
                workspace, profile = common.prepared_workspace(connection, args.workspace, args.username)
                payload = inject.inject(
                    connection,
                    args.workspace,
                    profile,
                    args.target,
                    start=args.start,
                    end=args.end,
                    coarse_step=args.coarse_step,
                    refine_step=args.refine_step,
                )
                inject.print_result(db_path, args.workspace, workspace["name"], payload)
                return 0

            with write_transaction(connection):
                common.reset_business_data(connection, args.workspace, keep_audit=args.keep_audit)
                skeleton = _skeleton(connection, equipment, args)
                if args.command == "full":
                    scenarios.full(
                        connection,
                        args.workspace,
                        skeleton["profile"],
                        target_count=args.targets,
                        per_month=args.per_month,
                    )
            common.print_status(db_path, connection, args.workspace)
            common.print_owner(skeleton, args.username)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        print(f"演示场景失败：{exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
