from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from beamplanner_status import (
    ACTIVE,
    DUPLICATE,
    FEASIBILITY_URGENCY,
    INFORMATION_NEEDED,
    INSERTED,
    INSUFFICIENT,
    KNOWN,
    NON_GAUSSIAN,
    RESCHEDULED,
    SUPERSEDED,
    UNKNOWN,
    UTILITY,
    WITHDRAWN,
)
from .models import supports_observation_method, target_label, target_name
from .live_event import (
    EVENT_DURATIONS_S,
    EVENT_WINDOW_EVIDENCE,
    event_window_evidence,
    parse_event_license,
    parse_event_search,
    parse_event_timestamp,
    select_event_window,
    select_event_window_from_search,
    select_real_event_window,
)
from .proposals import build_proposal, rank_proposals
from .quality import prepare_physical

from .utility import prepare_policy
from .storage import (
    audit,
    find_event,
    get_event,
    insert_event,
    insert_notification,
    insert_proposals,
    insert_snapshot,
    latest_profile_for_edit,
    latest_schedule,
    list_proposals,
    require_canonical_event_keys,
    update_event,
    update_proposal_status,
    upsert_target,
)
from .utils import json_dumps, json_loads, sha256_text, stable_id, utcnow


@dataclass
class _Assessment:
    proposals: list[dict[str, Any]]
    note: str
    window: dict[str, Any] | None = None


@dataclass
class _PreparedEvent:
    raw: dict[str, Any]
    event: dict[str, Any]
    target: dict[str, Any] | None
    key: str
    id: str
    assessment: _Assessment


@dataclass
class WorkspaceReassessment:
    rows: list[Any]
    superseded: list[str]
    assessments: list[tuple[str, dict[str, Any], dict[str, Any] | None, int, _Assessment]]


def load_fixture_events(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise ValueError(f"{path} 的 events 需要填写列表")
    return data["events"]


def _normalize_event(event: dict[str, Any]) -> dict[str, Any]:
    source = event.get("source")
    event_type = event.get("event_type")
    for value, label in ((source, "来源（source）"), (event_type, "类型（event_type）"), (event.get("key"), "标识（key）")):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"请填写事件{label}")
    version = event.get("event_version")
    if type(version) not in (int, str):
        raise ValueError("事件版本（event_version）需要整数")
    try:
        version = int(version)
    except ValueError as exc:
        raise ValueError("事件版本（event_version）需要整数") from exc
    if not -(2**63) <= version < 2**63:
        raise ValueError("事件版本（event_version）超出 SQLite 整数范围")
    return {**event, "source": source, "event_type": event_type, "event_version": version}


def _dedupe_key(event: dict[str, Any]) -> str:
    return json.dumps([event["source"], event["key"], event["event_version"]], ensure_ascii=False, separators=(",", ":"))


def _target_snapshot_is_newer(connection: Any, target_id: str, version: int, event_type: str) -> bool:
    # targets 是项目共享的天体档案。另一台站晚收到的旧发现应只写自己的事件快照。
    row = connection.execute(
        "SELECT t.source_snapshot_id, s.payload FROM targets t "
        "LEFT JOIN source_snapshots s ON s.id=t.source_snapshot_id WHERE t.id=?",
        (target_id,),
    ).fetchone()
    if row is None or row["source_snapshot_id"] is None:
        return False
    try:
        previous = _snapshot_event(row["payload"])
    except ValueError as exc:
        raise ValueError(f"目标 {target_id} 的快照 {row['source_snapshot_id']} 无法读取：{exc}") from exc
    return (previous["event_version"], previous["event_type"] == "orbit_update") > (version, event_type == "orbit_update")


def _event_target(event: dict[str, Any]) -> dict[str, Any] | None:
    raw = event.get("target")
    if not isinstance(raw, dict) or not raw:
        return None
    target = dict(raw)
    canonical_id = target.get("canonical_id")
    if canonical_id is not None and (not isinstance(canonical_id, str) or not canonical_id.strip()):
        raise ValueError("目标编号（canonical_id）需要非空文本")
    target_id = target.get("id")
    if target_id is None:
        target_id = stable_id("tgt", canonical_id if canonical_id is not None else event["key"])
    elif not isinstance(target_id, str) or not target_id.strip():
        raise ValueError("目标标识（id）需要非空文本")
    target["id"] = target_id
    target["canonical_id"] = target_id if canonical_id is None else canonical_id
    target["name"] = target_name(target.get("name"), target_id)
    target.setdefault("aliases", [])
    target.setdefault("object_type", "asteroid")
    target.setdefault("orbit_version", str(event["event_version"]))
    target.setdefault("elements", {})
    target.setdefault("physical", {})
    target.setdefault("covariance", {})
    target.setdefault("covariance_status", UNKNOWN)
    target.setdefault("source", event["source"])
    target.setdefault("is_synthetic", True)
    for key in ("object_type", "source"):
        if not isinstance(target[key], str) or not target[key].strip():
            raise ValueError(f"目标字段 {key} 需要非空文本")
    if type(target["orbit_version"]) not in (int, str) or not str(target["orbit_version"]).strip():
        raise ValueError("目标轨道版本（orbit_version）需要整数或非空文本")
    target["orbit_version"] = str(target["orbit_version"])
    if type(target["is_synthetic"]) is not bool:
        raise ValueError("目标字段 is_synthetic 需要布尔值")
    for key, expected in (("aliases", list), ("elements", dict), ("physical", dict), ("covariance", dict)):
        if not isinstance(target[key], expected):
            raise ValueError(f"目标字段 {key} 需要{'列表' if expected is list else '对象'}")
    return target


def _cad_search_days(search_payload: dict[str, Any], search: Any) -> tuple[int, int]:
    meta = search_payload.get("cad_search")
    if meta is not None:
        if (not isinstance(meta, dict) or type(meta.get("first_days")) is not int
                or type(meta.get("max_days")) is not int
                or not 0 < meta["first_days"] <= meta["max_days"]):
            raise ValueError(
                "事件 search.cad_search 需要 first_days、max_days 正整数且 first_days 不大于 max_days"
            )
        return meta["first_days"], meta["max_days"]
    span = (search.end - search.start).days
    if span <= 0 or span % 2:
        raise ValueError("真实事件搜索区间需要至少两天并在接近时刻两侧对称，请重新导入")
    days = span // 2
    return days, days


def _event_geometry(window: Any) -> dict[str, Any]:
    return {
        **window.as_dict(),
        "min_range_au": window.min_range_au,
        "max_elevation_deg": window.max_elevation_deg,
    }


def _event_proposals(*, workspace_id: str, profile: dict[str, Any], event: dict[str, Any],
                     event_id: str, target: dict[str, Any] | None, now: datetime,
                     schedule: dict[str, Any] | None) -> _Assessment:
    search = parse_event_search(event["search"]) if "search" in event else None
    if search is not None:
        event["search"] = {
            **event["search"], "start_utc": search.start.isoformat(), "end_utc": search.end.isoformat(),
        }
    if target is None:
        return _Assessment([], "缺少目标资料。")
    if search is None:
        return _Assessment([], "事件未记录本站搜索区间，请补充资料。")
    schedule_items = schedule["items"] if schedule is not None else []
    identity = profile["identity"]
    physical = prepare_physical(target["physical"])
    policy = prepare_policy(profile.get("policy"))
    real_event = event.get("source") == "jpl_cad+sbdb"

    if not real_event:
        window, note = select_event_window(
            target, profile, search, distance_first=False,
            schedule_items=[], now=now, nearest_first=False,
        )
        geometry = None if window is None else _event_geometry(window)
        if window is not None and not supports_observation_method(profile, window.method):
            return _Assessment([], "设备未配置测距/测速方式。", geometry)
        if note:
            return _Assessment([], note, geometry)
        if not physical.usable_for_event:
            return _Assessment([], "缺少有效的直径或反照率，不能估计观测质量。", geometry)
        proposals = []
        for duration in EVENT_DURATIONS_S:
            proposal = build_proposal(
                workspace_id=workspace_id, profile=profile, target=target, window=window,
                duration_s=duration, catalog_version_id=None, event_id=event_id,
                physical=physical, policy=policy, now=now, schedule_items=[],
                nearest_first=False,
            )
            if proposal is None:
                continue
            readings = (proposal["quality"]["snr_db"], proposal["g_nats"], proposal["u_value"])
            if any(not math.isfinite(v) for v in readings if v is not None):
                raise ArithmeticError("本站方案质量或收益估计产生非有限数值")
            proposal["id"] = stable_id("prop", proposal["id"], identity["id"], identity["version"])
            proposal["evidence"].append({
                "kind": EVENT_WINDOW_EVIDENCE, "window": geometry,
                "equipment_profile_id": identity["id"], "profile_version": identity["version"],
                "orbit_version": target["orbit_version"], "model": "simulation_two_body",
            })
            proposals.append(proposal)
        if not proposals:
            return _Assessment([], "准备时间、窗口长度或连续观测上限无法容纳候选时长。", geometry)
        weak = next((p["quality"] for p in proposals if p["quality"]["status"] == INSUFFICIENT), None)
        if weak is not None:
            note = (f"部分积分时长的预测信噪比低于 {weak['min_snr_db']:g} dB 门限，"
                    "相关方案按名义可行性供人工评估。")
        else:
            note = "按当前设备配置计算本站窗口。"
        return _Assessment(proposals, note, geometry)

    search_payload = event.get("search") if isinstance(event.get("search"), dict) else {}
    anchor = search_payload.get("cad_anchor")
    anchor_at = None
    first_days = max_days = 0
    if isinstance(anchor, dict) and anchor.get("utc"):
        anchor_at = parse_event_timestamp(anchor["utc"], "search.cad_anchor.utc")
        first_days, max_days = _cad_search_days(search_payload, search)
    proposals = []
    searches = []
    primary_geometry = None
    failure_note = ""
    preview_required = False
    for duration in EVENT_DURATIONS_S:
        if anchor_at is not None:
            search_d, window_d, start_d, note_d, requires_d = select_real_event_window(
                target, profile, anchor_at,
                first_days=first_days, max_days=max_days,
                coarse_step_s=search.coarse_step_s, refine_step_s=search.refine_step_s,
                schedule_items=schedule_items, now=now, duration_s=duration,
            )
        else:
            window_d, start_d, note_d, requires_d = select_event_window_from_search(
                target, profile, search, schedule_items=schedule_items, now=now,
                duration_s=duration,
            )
            search_d = search
        if window_d is None:
            failure_note = note_d or failure_note
            continue
        geometry_d = _event_geometry(window_d)
        if not supports_observation_method(profile, window_d.method):
            return _Assessment([], "设备未配置测距/测速方式。", geometry_d)
        if not physical.usable_for_event:
            return _Assessment([], "缺少有效的直径或反照率，不能估计观测质量。", geometry_d)
        if note_d:
            failure_note = note_d
            continue
        searches.append(search_d)
        if primary_geometry is None:
            primary_geometry = geometry_d
        if requires_d:
            preview_required = True
        proposal = build_proposal(
            workspace_id=workspace_id, profile=profile, target=target, window=window_d,
            duration_s=duration, catalog_version_id=None, event_id=event_id,
            physical=physical, policy=policy, now=now, schedule_items=schedule_items,
            nearest_first=True, start=start_d,
        )
        if proposal is None:
            failure_note = failure_note or "准备时间、窗口长度或连续观测上限无法容纳候选时长。"
            continue
        readings = (proposal["quality"]["snr_db"], proposal["g_nats"], proposal["u_value"])
        if any(not math.isfinite(v) for v in readings if v is not None):
            raise ArithmeticError("本站方案质量或收益估计产生非有限数值")
        proposal["id"] = stable_id(
            "prop", proposal["id"], identity["id"], identity["version"], proposal["start_utc"],
        )
        proposal["evidence"].append({
            "kind": EVENT_WINDOW_EVIDENCE, "window": geometry_d,
            "equipment_profile_id": identity["id"], "profile_version": identity["version"],
            "orbit_version": target["orbit_version"], "model": "simulation_two_body",
        })
        proposals.append(proposal)
    if searches:
        earliest = min(item.start for item in searches)
        latest = max(item.end for item in searches)
        event["search"] = {
            **event["search"], "start_utc": earliest.isoformat(), "end_utc": latest.isoformat(),
        }
    if not proposals:
        note = failure_note or "准备时间、窗口长度或连续观测上限无法容纳候选时长。"
        return _Assessment([], note, primary_geometry)
    weak = next((p["quality"] for p in proposals if p["quality"]["status"] == INSUFFICIENT), None)
    if weak is not None:
        note = (f"部分积分时长的预测信噪比低于 {weak['min_snr_db']:g} dB 门限，"
                "相关方案按名义可行性供人工评估。")
    else:
        note = "按当前设备配置计算本站窗口。"
    if preview_required:
        note = "部分积分时段可调整任务占用，生成预览时会列出移除。"
    return _Assessment(proposals, note, primary_geometry)


def _save_assessment(
    connection: Any,
    workspace: str,
    profile: dict[str, Any],
    event_id: str,
    event: dict[str, Any],
    target: dict[str, Any] | None,
    snapshot_id: int,
    assessment: _Assessment,
) -> tuple[int, dict[str, str], dict[str, Any] | None]:
    proposals, note = assessment.proposals, assessment.note
    for proposal in proposals:
        if trace := event_window_evidence(proposal):
            trace["source_snapshot_id"] = snapshot_id
        proposal["target_snapshot_id"] = snapshot_id
    grouped = rank_proposals(proposals)
    preferred = next((track[0] for track in (grouped[UTILITY], grouped[FEASIBILITY_URGENCY]) if track), None)
    if preferred is not None:
        state = {key: preferred[key] for key in ("ranking_mode", "g_status", "feasibility_status")}
    else:
        state = {"ranking_mode": INFORMATION_NEEDED, "g_status": UNKNOWN, "feasibility_status": UNKNOWN}
    insert_proposals(connection, proposals)
    update_event(connection, workspace, event_id, **state, payload={
        **event, "target": target, "source_snapshot_id": snapshot_id,
        "profile_version": profile["identity"]["version"], "equipment_profile_id": profile["identity"]["id"],
        "proposal_ids": [p["id"] for p in proposals], "assessment_note": note,
        "assessment_window": assessment.window,
    })
    return len(proposals), {**state, "assessment_note": note}, preferred


def _proposal_window_pair(proposal: dict[str, Any]) -> tuple[str, int] | None:
    trace = event_window_evidence(proposal)
    if trace is None:
        return None
    return trace["window"]["start_utc"], proposal["duration_s"]


def reconcile_event_proposals(
    *,
    connection: Any,
    workspace_id: str,
    event_id: str,
    profile: dict[str, Any],
    now: datetime | None = None,
) -> tuple[int, int, int, str]:
    """按最新日程重算真实事件候选，替换或撤回已不再可行的旧候选。"""
    event = get_event(connection, workspace_id, event_id)
    if event is None:
        raise ValueError("事件不存在或不属于当前工作区")
    payload = event.get("payload")
    if not isinstance(payload, dict) or payload.get("source") != "jpl_cad+sbdb":
        raise ValueError("仅真实 CAD/SBDB 事件支持按最新日程重算候选")
    target = payload.get("target")
    snapshot_id = payload.get("source_snapshot_id")
    if not isinstance(target, dict):
        raise ValueError("事件缺少目标资料")
    if type(snapshot_id) is not int or not 0 < snapshot_id < 2**63:
        raise ValueError("事件缺少有效的原始快照关联")
    schedule = latest_schedule(connection, workspace_id)
    assessment = _event_proposals(
        workspace_id=workspace_id, profile=profile, event=payload, event_id=event_id,
        target=target, now=now or utcnow(), schedule=schedule,
    )
    saved = [
        proposal for proposal in list_proposals(connection, workspace_id, event_id=event_id)
        if proposal.get("status") == ACTIVE
    ]
    published = {
        item.get("proposal_id") for item in (schedule["items"] if schedule else [])
        if item.get("proposal_id")
    }
    published_pairs = set()
    for proposal in saved:
        item_pair = _proposal_window_pair(proposal)
        if item_pair is not None and proposal["id"] in published:
            published_pairs.add(item_pair)
    proposals = []
    for proposal in assessment.proposals:
        item_pair = _proposal_window_pair(proposal)
        if item_pair is None or item_pair not in published_pairs:
            proposals.append(proposal)
    old_ids = {proposal["id"] for proposal in saved}
    proposals_to_save = list(proposals)
    saved_ids = {proposal["id"] for proposal in proposals_to_save}
    for proposal in saved:
        if proposal["id"] in published and proposal["id"] not in saved_ids:
            proposals_to_save.append(proposal)
    _save_assessment(
        connection, workspace_id, profile, event_id, payload, target, snapshot_id,
        _Assessment(proposals_to_save, assessment.note, assessment.window),
    )
    new_by_pair = {}
    new_by_duration = {}
    for proposal in proposals:
        item_pair = _proposal_window_pair(proposal)
        if item_pair is not None:
            new_by_pair[item_pair] = proposal
        new_by_duration[proposal["duration_s"]] = proposal
    replaced = []
    withdrawn = []
    for proposal in saved:
        if proposal["id"] in published:
            continue
        item_pair = _proposal_window_pair(proposal)
        if item_pair is None:
            continue
        new_proposal = new_by_pair.get(item_pair) or new_by_duration.get(proposal["duration_s"])
        if new_proposal is None:
            withdrawn.append(proposal["id"])
        elif new_proposal["id"] != proposal["id"]:
            replaced.append(proposal["id"])
    update_proposal_status(connection, workspace_id, replaced, RESCHEDULED)
    update_proposal_status(connection, workspace_id, withdrawn, WITHDRAWN)
    created = len([proposal for proposal in proposals if proposal["id"] not in old_ids])
    return created, len(replaced), len(withdrawn), assessment.note


def _snapshot_event(payload: str | None) -> dict[str, Any]:
    raw = json_loads(payload, None)
    event = raw.get("event") if isinstance(raw, dict) else None
    if not isinstance(event, dict):
        raise ValueError("缺少有效的原始事件对象")
    # 旧快照保存原始输入，缺失字段沿用当时确定去重键和版本的规则。
    return _normalize_event({"source": "fixture", "event_type": "new_discovery", "event_version": 1, **event})


def _reassessment_rows(connection: Any, workspace_id: str) -> list[Any]:
    return connection.execute(
        "SELECT id, target_id, status, event_type, dedupe_key, fetched_at, payload FROM events WHERE workspace_id=? "
        "ORDER BY event_version DESC, (event_type='orbit_update') DESC, rowid DESC",
        (workspace_id,),
    ).fetchall()


def prepare_workspace_reassessment(connection: Any, workspace_id: str,
                                   profile: dict[str, Any]) -> WorkspaceReassessment:
    require_canonical_event_keys(connection, workspace_id)
    rows = _reassessment_rows(connection, workspace_id)
    seen = set()
    superseded = []
    pending = []
    for row in rows:
        target_id = row["target_id"]
        if target_id and target_id in seen:
            if row["status"] == ACTIVE:
                superseded.append(row["id"])
            continue
        seen.add(target_id)
        if row["status"] != ACTIVE:
            continue
        payload = json_loads(row["payload"], None)
        if not isinstance(payload, dict):
            raise ValueError(f"事件 {row['id']} 的记录无法读取")
        if (payload.get("profile_version"), payload.get("equipment_profile_id")) == (profile["identity"]["version"], profile["identity"]["id"]):
            continue
        snapshot_id = payload.get("source_snapshot_id")
        if type(snapshot_id) is not int or not 0 < snapshot_id < 2**63:
            raise ValueError(f"事件 {row['id']} 缺少有效的原始快照关联")
        pending.append((row, snapshot_id))

    assessments = []
    if pending:
        snapshot_ids = {snapshot_id for _, snapshot_id in pending}
        slots = ", ".join("?" for _ in snapshot_ids)
        snapshots = {
            snap["id"]: snap["payload"]
            for snap in connection.execute(
                f"SELECT id, payload FROM source_snapshots WHERE workspace_id=? AND id IN ({slots})",
                (workspace_id, *snapshot_ids),
            )
        }
        now = utcnow()
        schedule = latest_schedule(connection, workspace_id)
        for row, snapshot_id in pending:
            event_id, event, target, snapshot_id = _prepare_snapshot_assessment(row, snapshot_id, snapshots)
            assessment = _event_proposals(workspace_id=workspace_id, profile=profile, event=event,
                                         event_id=event_id, target=target, now=now, schedule=schedule)
            assessments.append((event_id, event, target, snapshot_id, assessment))
    return WorkspaceReassessment(rows, superseded, assessments)


def save_workspace_reassessment(connection: Any, workspace_id: str, profile: dict[str, Any],
                                actor: str, prepared: WorkspaceReassessment) -> None:
    if _reassessment_rows(connection, workspace_id) != prepared.rows:
        raise ValueError("计算期间事件已更新，请重新保存设备配置")
    for event_id in prepared.superseded:
        update_event(connection, workspace_id, event_id, status=SUPERSEDED)
    for event_id, event, target, snapshot_id, assessment in prepared.assessments:
        proposal_count, _, _ = _save_assessment(
            connection, workspace_id, profile, event_id, event, target, snapshot_id, assessment,
        )
        audit(connection, workspace_id, "event", event_id, "equipment_reassessed", actor,
              f'{profile["identity"]["version"]} · {proposal_count} 个方案')


def reassess_workspace_events(connection: Any, workspace_id: str, profile: dict[str, Any], actor: str) -> None:
    prepared = prepare_workspace_reassessment(connection, workspace_id, profile)
    save_workspace_reassessment(connection, workspace_id, profile, actor, prepared)


def _prepare_snapshot_assessment(row: Any, snapshot_id: int, snapshots: dict[int, str]) -> (
    tuple[str, dict[str, Any], dict[str, Any] | None, int]
):
    try:
        if snapshot_id not in snapshots:
            raise ValueError("当前工作区找不到原始快照")
        event = _snapshot_event(snapshots[snapshot_id])
        event["fetched_at"] = row["fetched_at"]
        target = _event_target(event)
        target_id = target["id"] if target is not None else None
        if (_dedupe_key(event), event["event_type"], target_id) != (row["dedupe_key"], row["event_type"], row["target_id"]):
            raise ValueError("快照与事件记录不符")
    except ValueError as exc:
        raise ValueError(f"事件 {row['id']} 的快照 {snapshot_id} 无法读取：{exc}") from exc
    return row["id"], event, target, snapshot_id


def _notification_body(name: str, best: dict[str, Any] | None, note: str) -> str:
    if best is None:
        return f"{name} 暂无可用方案。{note}"
    if best["ranking_mode"] == UTILITY:
        return (
            f"收益量化轨：{name}，建议 {best['duration_s']} 秒，"
            f"G={best['g_nats']:.4f} nats，U={best['u_value']:.3f}，"
            f"窗口截止 {best['expires_at']}。"
        )
    gain = f"G 估计为 {best['g_nats']:.4f} nats" if best["g_status"] == KNOWN else "G 待补"
    if best["u_value"] is None:
        gain += "，U 不可用"
    return (
        f"可行性—紧迫性轨：{name}，{gain}。"
        f"机会截止 {best['expires_at']}，建议 {best['duration_s']} 秒。{note}"
    )


def ingest_event(
    connection: Any,
    *,
    workspace_id: str,
    profile: dict[str, Any],
    event: dict[str, Any],
    backfill: bool = False,
    actor: str = "source-sync",
) -> dict[str, Any]:
    """
    实质就是调用 _ingest_event()，只不过多了一层保障 _begin_ingest()。
    """

    prepared = _prepare_event(workspace_id, profile, event, schedule=latest_schedule(connection, workspace_id))
    _begin_ingest(connection, workspace_id, profile, [prepared])
    return _ingest_event(connection, workspace_id, profile, prepared, backfill, actor)


def _begin_ingest(connection: Any, workspace_id: str, profile: dict[str, Any],
                  prepared: list[_PreparedEvent], authorize_write: Callable[[], None] | None = None) -> None:
    """事件写入前进行检查
    1. 确保当前连接处于写事务中；
    2. 在事务内检查旧事件的去重键格式是否可比较。
    """

    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    if authorize_write is not None:
        authorize_write()
    require_canonical_event_keys(connection, workspace_id)
    current = latest_profile_for_edit(connection, workspace_id)
    if current is None and any("search" in item.event for item in prepared):
        raise ValueError("设备配置不存在")
    if current is not None and current != profile:
        raise ValueError("计算期间设备配置已更新，请重新评估事件")


def _prepare_event(workspace_id: str, profile: dict[str, Any], event: dict[str, Any],
                   *, schedule: dict[str, Any] | None) -> _PreparedEvent:
    raw = event
    event = _normalize_event(event)
    event["license"] = parse_event_license(event.get("license"))
    target = _event_target(event)
    if target is not None and "search" not in event:
        raise ValueError("请填写事件搜索区间（search）")
    now = utcnow()
    fetched = parse_event_timestamp(event["fetched_at"], "fetched_at") if "fetched_at" in event else now
    event["fetched_at"] = fetched.isoformat()
    covariance_statuses = (KNOWN, UNKNOWN, NON_GAUSSIAN)
    if target is not None and target["covariance_status"] not in covariance_statuses:
        raise ValueError(f"目标字段 covariance_status 应为 {'、'.join(covariance_statuses)}")
    key = _dedupe_key(event)
    event_id = "evt-" + stable_id("evt", workspace_id, key).split("-", 1)[1]
    assessment = _event_proposals(workspace_id=workspace_id, profile=profile, event=event,
                                  event_id=event_id, target=target, now=now, schedule=schedule)
    return _PreparedEvent(raw, event, target, key, event_id, assessment)


def _ingest_event(
    connection: Any,
    workspace_id: str,
    profile: dict[str, Any],
    prepared: _PreparedEvent,
    backfill: bool,
    actor: str,
) -> dict[str, Any]:
    """写入事件、方案和通知。调用方已开启写事务。"""
    event, target, event_id, dedupe_key = prepared.event, prepared.target, prepared.id, prepared.key
    existing = find_event(connection, workspace_id, dedupe_key)
    if existing:
        previous = json_loads(existing.get("payload"), None)
        previous_event = previous if isinstance(previous, dict) else {}
        if event.get("source") == "jpl_cad+sbdb":
            previous_search = previous_event.get("search")
            previous_refs = previous_event.get("source_refs")
            current_search = event.get("search")
            current_refs = event.get("source_refs")
            previous_input = (
                previous_search.get("cad_anchor") if isinstance(previous_search, dict) else None,
                previous_refs.get("cad_sha256") if isinstance(previous_refs, dict) else None,
                previous_refs.get("sbdb_sha256") if isinstance(previous_refs, dict) else None,
            )
            current_input = (
                current_search.get("cad_anchor") if isinstance(current_search, dict) else None,
                current_refs.get("cad_sha256") if isinstance(current_refs, dict) else None,
                current_refs.get("sbdb_sha256") if isinstance(current_refs, dict) else None,
            )
            if previous_input != current_input:
                raise ValueError(
                    f"事件 {existing['id']} 已用不同 CAD 或 SBDB 快照导入；本轮只支持固定快照重放，"
                    "请提高事件版本或重建业务数据"
                )
        return {"status": DUPLICATE, "event_id": existing["id"], "notifications": 0, "proposals": 0}

    # 2. 查同目标的最新事件，判断这条是否更旧（版本小，或同版本但不是轨道更新）。
    event["target"] = target
    version = event["event_version"]
    event_type = event["event_type"]
    previous = None
    if target:
        previous = connection.execute(
            "SELECT event_version, event_type FROM events WHERE workspace_id=? AND target_id=? "
            "ORDER BY event_version DESC, (event_type='orbit_update') DESC, rowid DESC LIMIT 1",
            (workspace_id, target["id"]),
        ).fetchone()
    stale = bool(previous and (previous["event_version"], previous["event_type"] == "orbit_update")
                 > (version, event_type == "orbit_update"))
    # 3. 原始报文先存快照；新旧事件都存，供追溯。
    fetched_at = event["fetched_at"]
    snapshot_json = json_dumps({"event": prepared.raw})
    snapshot_id = insert_snapshot(
        connection,
        workspace_id=workspace_id,
        source=event["source"],
        url=event.get("source_url", ""),
        fetched_at=fetched_at,
        http_status=200,
        sha256=sha256_text(snapshot_json),
        payload_json=snapshot_json,
        license_text=event["license"],
        notes=event.get("notes", ""),
    )
    # 4. 只有不旧、且不会覆盖更新的档案时，才更新共享的 targets 表。
    if target and not stale and not _target_snapshot_is_newer(connection, target["id"], version, event_type):
        target["source_snapshot_id"] = snapshot_id
        upsert_target(connection, target)
    # 5. 写入事件行，状态先记 ACTIVE；更旧的情况下一步再改。
    row = {
        "id": event_id,
        "workspace_id": workspace_id,
        "target_id": target["id"] if target else None,
        "event_type": event_type,
        "event_version": version,
        "discovered_at": event.get("discovered_at"),
        "published_at": event.get("published_at"),
        "fetched_at": fetched_at,
        "processed_at": utcnow().isoformat(),
        "dedupe_key": dedupe_key,
        "ranking_mode": INFORMATION_NEEDED,
        "g_status": UNKNOWN,
        "feasibility_status": UNKNOWN,
        "status": ACTIVE,
        "payload": event,
    }
    insert_event(connection, row)
    audit(connection, workspace_id, "event", event_id, "event_ingested", actor, event.get("key", ""))

    # 6. 更旧：刚写入的事件立即标为失效，只留追溯，不生成方案和通知。
    if stale:
        update_event(connection, workspace_id, event_id, status=SUPERSEDED,
                     payload={**event, "source_snapshot_id": snapshot_id, "proposal_ids": [],
                              "assessment_note": "已有更新的目标轨道，保留事件供追溯。"})
        return {"status": INSERTED, "event_id": event_id, "proposals": 0, "notifications": 0,
                "ranking_mode": INFORMATION_NEEDED, "g_status": UNKNOWN, "feasibility_status": UNKNOWN}
    # 7. 新记录生效：同目标的旧事件失效；有旧记录或本次是轨道更新时，旧方案也失效。
    if previous:
        connection.execute(f"UPDATE events SET status='{SUPERSEDED}' WHERE workspace_id=? AND target_id=? AND id<>?",
                           (workspace_id, target["id"], event_id))
    if target and (previous or event_type == "orbit_update"):
        connection.execute(
            f"UPDATE proposals SET status='{SUPERSEDED}' WHERE workspace_id=? AND target_id=? AND status='{ACTIVE}' "
            "AND (event_id IS NOT NULL OR ?='orbit_update')", (workspace_id, target["id"], event_type),
        )
    proposal_count, state, best = _save_assessment(
        connection, workspace_id, profile, event_id, event, target, snapshot_id, prepared.assessment,
    )
    notifications = 0
    # 9. 回填历史事件时不发通知，避免一次补数据把用户刷屏。
    if not backfill:
        name = target_label(target["name"], target["id"]) if target is not None else "未命名目标"
        notif_key = f"{dedupe_key}:notify"
        created = insert_notification(
            connection,
            workspace_id=workspace_id,
            event_id=event_id,
            proposal_id=best["id"] if best else None,
            type=event_type,
            dedupe_key=notif_key,
            title=f"新目标响应：{name}",
            body=_notification_body(name, best, state["assessment_note"]),
        )
        notifications = 1 if created is not None else 0
        audit(connection, workspace_id, "event", event_id, "notification_created", actor)
    # 10. 汇总本次摄入结果。
    return {
        "status": INSERTED,
        "event_id": event_id,
        "proposals": proposal_count,
        "notifications": notifications,
        **state,
    }


def ingest_fixture_events(
    connection: Any,
    *,
    workspace_id: str,
    profile: dict[str, Any],
    path: Path,
    backfill: bool = False,
    only_keys: set[str] | None = None,
    actor: str = "fixture",
    authorize_write: Callable[[], None] | None = None,
) -> dict[str, Any]:
    events = [
        event for event in load_fixture_events(path)
        if (not only_keys or event["key"] in only_keys) and (not backfill or event.get("backfill", False))
    ]
    created = []
    if events:
        schedule = latest_schedule(connection, workspace_id)
        prepared = [_prepare_event(workspace_id, profile, event, schedule=schedule) for event in events]

        _begin_ingest(connection, workspace_id, profile, prepared, authorize_write)
        created = [_ingest_event(connection, workspace_id, profile, item, backfill, actor) for item in prepared]
    return {
        "attempted": len(created),
        "inserted": sum(1 for item in created if item["status"] == INSERTED),
        "duplicate": sum(1 for item in created if item["status"] == DUPLICATE),
        "notifications": sum(item.get("notifications", 0) for item in created),
        "results": created,
    }
