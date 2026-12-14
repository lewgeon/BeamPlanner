from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import ConfigError, StartupConfig, add_env_file_option  # noqa: E402
from beamplanner.events import ingest_event  # noqa: E402
from beamplanner_status import DUPLICATE  # noqa: E402
from beamplanner.live_event import (  # noqa: E402
    REAL_FIRST_DAYS,
    build_event_from_target,
    select_real_event_window,
)
from beamplanner.sources import fetch_cad_snapshot, fetch_sbdb_snapshot  # noqa: E402
from beamplanner.storage import (  # noqa: E402
    get_workspace,
    init_db,
    latest_profile,
    latest_schedule,
    session,
)
from beamplanner.utils import iso, utcnow  # noqa: E402

J2000_EPOCH = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
TDB_UTC_OFFSET_S = 69.184


def approach_utc(tdb_jd: float) -> datetime:
    """把 CAD 的 TDB 儒略日近似换算为 UTC；误差约 69 秒，事件备注中注明。"""
    return J2000_EPOCH + timedelta(days=float(tdb_jd) - 2451545.0) - timedelta(seconds=TDB_UTC_OFFSET_S)


def main() -> int:
    parser = argparse.ArgumentParser(description="用 JPL CAD/SBDB 小样本生成真实事件与候选方案")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--start", default="2027-01-01")
    parser.add_argument("--end", default="2027-03-31")
    parser.add_argument("--dist-max", type=float, default=0.2)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--des", default="", help="只导入这些 designation，逗号分隔")
    parser.add_argument("--first-days", type=int)
    parser.add_argument("--search-days", type=int, default=60)
    parser.add_argument("--coarse-step", type=int, default=3600)
    parser.add_argument("--refine-step", type=int, default=60)
    add_env_file_option(parser)
    args = parser.parse_args()
    if args.limit <= 0:
        parser.error("--limit 需要正整数")
    first_days = args.first_days if args.first_days is not None else min(REAL_FIRST_DAYS, args.search_days)
    if first_days <= 0 or first_days > args.search_days:
        parser.error("--first-days 需要为正整数，且不大于 --search-days")
    try:
        db_path = StartupConfig(args.env_file).database()
    except ConfigError as exc:
        parser.error(str(exc))
    init_db(db_path)
    workspace = args.workspace.strip()

    cad_started = time.perf_counter()
    with session(db_path) as connection:
        if get_workspace(connection, workspace) is None:
            parser.error(f"工作区 {workspace!r} 不存在")
        profile = latest_profile(connection, workspace)
        if profile is None:
            parser.error(f"工作区 {workspace!r} 没有设备配置")
        try:
            cad = fetch_cad_snapshot(
                connection, workspace_id=workspace, start=args.start, end=args.end,
                dist_max_au=args.dist_max)
        except ValueError as exc:
            parser.exit(1, f"CAD 查询失败：{exc}\n")
    cad_elapsed = round(time.perf_counter() - cad_started, 3)
    print({"cad_snapshot": cad["snapshot_id"], "cad_url": cad["url"],
           "cad_count": cad["count"], "candidate_rows": len(cad["rows"]),
           "cad_fetch_s": cad_elapsed})

    wanted = {item.strip() for item in args.des.split(",") if item.strip()}
    candidates = [row for row in cad["rows"] if not wanted or row["designation"] in wanted]
    results = []
    skipped = []
    duplicates = 0
    sbdb_elapsed = 0.0
    window_elapsed = 0.0
    ingest_elapsed = 0.0
    started = time.perf_counter()
    for row in candidates:
        if len(results) >= args.limit:
            break
        designation = row["designation"]
        try:
            with session(db_path) as connection:
                sbdb_started = time.perf_counter()
                sbdb = fetch_sbdb_snapshot(
                    connection, workspace_id=workspace, designation=designation)
                sbdb_elapsed += time.perf_counter() - sbdb_started
                target = sbdb["target"]
                diameter = target["physical"]["diameter_km"]
                if diameter is None:
                    diameter = row["diameter_km"]

                target["physical"]["diameter_km"] = diameter
                target["data_nature"] = "jpl_cad+sbdb"
                if row["tdb_jd"] is None:
                    raise ValueError("CAD 缺少接近时刻 jd")
                approach = approach_utc(row["tdb_jd"])
                schedule = latest_schedule(connection, workspace)
                schedule_items = schedule["items"] if schedule else []
                window_started = time.perf_counter()
                search, window, _, reason, requires_preview = select_real_event_window(
                    target, profile, approach,
                    first_days=first_days, max_days=args.search_days,
                    coarse_step_s=args.coarse_step, refine_step_s=args.refine_step,
                    schedule_items=schedule_items, now=utcnow(),
                )
                window_elapsed += time.perf_counter() - window_started
                notes = (
                    "CAD 接近事件 + SBDB 轨道；接近距离不等于本站可观测性；"
                    "CAD/SBDB 时间为 TDB，搜索区间按 UTC 近似，误差约 69 秒"
                )
                if window is None or reason:
                    notes += f"；本次未找到可用时段：{reason or '搜索区间内无可见窗口'}"
                if (search.end - search.start).days > first_days * 2:
                    notes += (f"；搜索范围由接近时刻前后 {first_days} 天"
                              f"扩大到 {args.search_days} 天")
                if requires_preview:
                    notes += "；唯一可用时段被可调整任务占用，生成预览时会列出移除"
                event = build_event_from_target(
                    target,
                    iso(search.start), iso(search.end),
                    coarse_step_s=args.coarse_step,
                    refine_step_s=args.refine_step,
                    source="jpl_cad+sbdb",
                    license_text="JPL SSD API 使用政策；仅保存响应快照，不转售",
                    notes=notes,
                    data_nature="jpl_cad+sbdb",
                    is_synthetic=False,
                )
                event["fetched_at"] = sbdb["fetched_at"]
                event["search"]["cad_anchor"] = {
                    "tdb_jd": row["tdb_jd"],
                    "utc": iso(approach),
                    "distance_au": row["distance_au"],
                }
                event["search"]["cad_search"] = {
                    "first_days": first_days,
                    "max_days": args.search_days,
                }
                event["source_refs"] = {
                    "cad_snapshot_id": cad["snapshot_id"],
                    "cad_url": cad["url"],
                    "cad_sha256": cad["sha256"],
                    "cad_fetched_at": cad["fetched_at"],
                    "sbdb_snapshot_id": sbdb["snapshot_id"],
                    "sbdb_url": sbdb["url"],
                    "sbdb_sha256": sbdb["sha256"],
                    "sbdb_fetched_at": sbdb["fetched_at"],
                    "time_scale_note": "TDB 与 UTC 近似差 69 秒",
                }
                ingest_started = time.perf_counter()
                result = ingest_event(
                    connection, workspace_id=workspace, profile=profile, event=event)
                ingest_elapsed += time.perf_counter() - ingest_started
            if result.get("status") == DUPLICATE:
                duplicates += 1
                print({"designation": designation, "status": DUPLICATE})
                continue
            results.append({
                "designation": designation, "result": result,
                "window_start": (window.start if window else search.start).isoformat(),
                "window_end": (window.end if window else search.end).isoformat(),
            })
            print({"designation": designation, "status": result.get("status"),
                   "proposals": result.get("proposals"),
                   "note": result.get("assessment_note")})
        except ValueError as exc:
            skipped.append({"designation": designation, "reason": str(exc)})
            print({"designation": designation, "skipped": str(exc)})

    elapsed = round(time.perf_counter() - started, 3)
    print({"ingested": len(results), "duplicates": duplicates, "skipped": len(skipped),
           "elapsed_s": elapsed, "limit": args.limit,
           "cad_fetch_s": cad_elapsed,
           "sbdb_fetch_s": round(sbdb_elapsed, 3),
           "window_s": round(window_elapsed, 3),
           "ingest_s": round(ingest_elapsed, 3)})
    for item in skipped:
        print({"skipped": item["designation"], "reason": item["reason"]})
    return int(bool(skipped))


if __name__ == "__main__":
    raise SystemExit(main())
