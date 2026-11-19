from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner_status import DUPLICATE, PUBLISHED, UNKNOWN  # noqa: E402
from beamplanner.config import project_path  # noqa: E402
from beamplanner.demo import DEMO_DB_PATH, DEMO_WORKSPACE_ID, synthetic_target  # noqa: E402
from beamplanner.events import ingest_event  # noqa: E402
from beamplanner.live_event import build_event_from_target  # noqa: E402
from beamplanner.models import target_label  # noqa: E402
from beamplanner.proposals import rank_proposals  # noqa: E402
from beamplanner.schedule import validate_items  # noqa: E402
from beamplanner.storage import (  # noqa: E402
    audit,
    get_workspace,
    insert_schedule_version,
    latest_profile,
    latest_schedule,
    list_proposals,
    session,
)
from beamplanner.utils import parse_iso, stable_id, utcnow_iso  # noqa: E402


_BUILTIN_TARGETS: dict[str, tuple[int, str, list[str]]] = {
    # 轨道元素沿用 demo.synthetic_target 的确定性合成序列；索引 2 与 11
    # 在 2027 年度区间内确有可见窗口（3600 秒粗筛验证）。
    "demo-xa1": (2, "2027 XA1", ["XA1"]),
    "demo-qb2": (11, "2027 QB2", ["QB2"]),
}


def _builtin_target(name: str) -> dict[str, Any]:
    """按内置名构造一个演示用虚拟目标档案。

    轨道与物理参数取自 demo.synthetic_target 的确定性序列，再把身份字段
    覆盖成演示脚本约定的 id、名称与来源，使重复注入命中同一目标与事件。
    source 改为 synthetic，方案生成时会据此附加合成数据的假设说明。

    Args:
        name: 内置目标名，必须是 _BUILTIN_TARGETS 的键，如 demo-xa1。

    Returns:
        目标字典：轨道根数、物理参数与协方差来自生成器，id 为
        tgt-demo-<去掉 demo- 前缀的名字>，并标记 is_synthetic=True。

    Raises:
        KeyError: name 不在 _BUILTIN_TARGETS 中；正常入口会先校验。
    """
    index, canonical, aliases = _BUILTIN_TARGETS[name]
    target = dict(synthetic_target(index))
    target.update(
        {
            "id": f"tgt-demo-{name.removeprefix('demo-')}",
            "canonical_id": canonical,
            "name": canonical,
            "aliases": aliases,
            "source": "synthetic",
            "is_synthetic": True,
        }
    )
    return target


def _load_target(value: str) -> tuple[str, dict[str, Any]]:
    candidate = project_path(value)
    if candidate.is_file():
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"读取目标文件失败：{exc}") from None
        target = data.get("target", data) if isinstance(data, dict) else None
        if not isinstance(target, dict) or not target.get("id"):
            raise ValueError(f"{candidate} 未包含带 id 的 target 对象")
        return target_label(target.get("name"), target["id"]), target
    if value not in _BUILTIN_TARGETS:
        raise ValueError(f"未知目标 {value!r}；可选：" + "、".join(_BUILTIN_TARGETS))
    return value, _builtin_target(value)


def _ensure_empty_baseline(
    connection: Any, workspace_id: str, profile: dict[str, Any]
) -> dict[str, Any] | None:
    """确认工作区已有日程基准版本；没有时写入一个空基准并返回该版本。"""
    if latest_schedule(connection, workspace_id):
        return None
    version = {
        "id": stable_id("sch", workspace_id, "demo-baseline"),
        "workspace_id": workspace_id,
        "base_version_id": None,
        "status": PUBLISHED,
        "actor": "demo-inject",
        "idempotency_key": None,
        "items": [],
        "validation": validate_items([], profile),
        "diff": {"added": [], "removed": [], "kept": [], "moved": [], "unschedulable": []},
        "created_at": utcnow_iso(),
    }
    insert_schedule_version(connection, version)
    audit(
        connection,
        workspace_id,
        "schedule",
        version["id"],
        "baseline_created",
        "demo-inject",
        "演示空基线",
    )
    return version


def _format_number(value: Any) -> str:
    return UNKNOWN if value is None else f"{float(value):.4f}"


def main() -> int:
    parser = argparse.ArgumentParser(description="向演示工作区注入一个由合成星历计算的新发现事件")
    parser.add_argument("--db", default=DEMO_DB_PATH)
    parser.add_argument("--workspace", default=DEMO_WORKSPACE_ID)
    parser.add_argument("--target", default="demo-xa1", help="内置目标名，或目标 JSON 文件")
    parser.add_argument("--start", default=None, help="搜索起点（ISO 8601，默认设备配置的年度起点）")
    parser.add_argument("--end", default=None, help="搜索终点（ISO 8601，默认设备配置的年度终点）")
    parser.add_argument("--coarse-step", type=int, default=None, help="粗筛步长（秒）")
    parser.add_argument("--refine-step", type=int, default=None, help="细化步长（秒）")
    args = parser.parse_args()  # 前面都是登记规则，这里才真正读取命令行输入，读取完以后与规则匹配

    if not args.db.strip():
        parser.error("--db 需要数据库路径")
    db_path = project_path(args.db)

    try:
        label, target = _load_target(args.target)
    except ValueError as exc:
        print(f"目标无效：{exc}")
        return 1

    try:
        with session(db_path) as connection:
            profile = latest_profile(connection, args.workspace)
            if profile is None:
                print(f"工作区 {args.workspace} 没有设备配置；先运行 scripts/prepare_demo_workspace.py --db {args.db}")
                return 1
            workspace = get_workspace(connection, args.workspace)
            survey = profile.get("survey", {})
            start = parse_iso(survey["annual_start"] if args.start is None else args.start)
            end = parse_iso(survey["annual_end"] if args.end is None else args.end)
            coarse_step = survey["coarse_step_s"] if args.coarse_step is None else args.coarse_step
            refine_step = survey["refine_step_s"] if args.refine_step is None else args.refine_step
            for flag, step in (("--coarse-step", coarse_step), ("--refine-step", refine_step)):
                if type(step) is not int or step <= 0:
                    raise ValueError(f"{flag} 需要正整数秒")
            event = build_event_from_target(
                target,
                profile,
                start,
                end,
                coarse_step_s=coarse_step,
                refine_step_s=refine_step,
            )
            result = ingest_event(
                connection,
                workspace_id=args.workspace,
                profile=profile,
                event=event,
                actor="demo-inject",
            )
            baseline = _ensure_empty_baseline(connection, args.workspace, profile)
            proposals = list_proposals(connection, args.workspace, event_id=result["event_id"])
            workspace_name = workspace["name"]
    except (KeyError, TypeError, ValueError) as exc:
        print(f"注入事件失败：{exc}")
        return 1

    grouped = rank_proposals(proposals)
    best = next((items[0] for items in grouped.values() if items), None)
    window = event["nominal_window"]

    print(f"数据库：{db_path}")
    print(f"工作区：{args.workspace}（{workspace_name}）")
    print(f"目标：{label}（合成）")
    print(f"结果：{result['status']}")
    print(f"event_id={result['event_id']}")
    print(f"proposal_id={best['id'] if best else 'none'}")
    print(f"proposals={len(proposals)}")
    print(f"window={window['start_utc']} ~ {window['end_utc']}")
    print(f"max_elevation_deg={window['max_elevation_deg']:.3f}")
    print(f"distance_au={window['distance_au']:.6f}")
    print(f"g_nats={_format_number(best.get('g_nats')) if best else UNKNOWN}")
    print(f"u_value={_format_number(best.get('u_value')) if best else UNKNOWN}")
    print(f"notifications={result['notifications']}")
    print(f"schedule_baseline={'created' if baseline else 'existing'}")
    if result["status"] == DUPLICATE:
        print("说明：同一目标的事件已存在，本次没有重复创建。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
