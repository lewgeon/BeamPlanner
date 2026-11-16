from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .models import Window
from .proposals import build_proposal, rank_proposals
from .storage import (
    audit,
    find_event,
    insert_event,
    insert_notification,
    insert_proposals,
    insert_snapshot,
    update_event,
    upsert_target,
)
from .utils import json_dumps, json_loads, parse_iso, sha256_text, stable_id, utcnow


_LEGACY_FIXTURE_SITE = {"latitude_deg": 40.0, "longitude_deg": 116.0, "altitude_m": 100.0}


def load_fixture_events(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    events = data.get("events", [])
    reference = data.get("meta", {}).get("reference_station")
    if reference is not None:
        for event in events:
            event.setdefault("reference_station", reference)
    return events


def _dedupe_key(event: dict[str, Any]) -> str:
    return f"{event.get('source', 'fixture')}:{event['key']}:{event.get('event_version', 1)}"


def _target_snapshot_is_newer(connection: Any, target_id: str, version: int, event_type: str) -> bool:
    # targets 是项目共享的天体档案。另一台站晚收到的旧发现应只写自己的事件快照。
    row = connection.execute(
        "SELECT s.payload FROM targets t JOIN source_snapshots s ON s.id=t.source_snapshot_id WHERE t.id=?",
        (target_id,),
    ).fetchone()
    if row is None:
        return False
    raw = json_loads(row["payload"], {})
    previous = raw.get("event") if isinstance(raw, dict) else None
    if not isinstance(previous, dict):
        return False
    try:
        previous_version = int(previous.get("event_version", 1))
    except (TypeError, ValueError):
        return False
    return (previous_version, previous.get("event_type") == "orbit_update") > (version, event_type == "orbit_update")


def _finite(raw: Any) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("数值无效")
    return value


def _event_window(event: dict[str, Any], profile: dict[str, Any]) -> tuple[Window | None, str]:
    nominal = event.get("nominal_window")
    if not isinstance(nominal, dict):
        return None, "缺少名义观测窗口。"
    site = event.get("reference_station")
    # 原始合成夹具的名义时段按 DEMO-1 编制，早期的快照未单列参考站址。
    if "reference_station" not in event and event.get("source", "fixture") == "fixture":
        site = _LEGACY_FIXTURE_SITE
    station = profile.get("station") or {}
    try:
        if not site or any(_finite(site[k]) != _finite(station[k]) for k in _LEGACY_FIXTURE_SITE):
            return None, "当前站址与名义窗口的参考站址不同，需要本站星历。"
        distance = _finite(nominal["distance_au"])
        elevation = _finite(nominal["max_elevation_deg"])
        start, end = parse_iso(nominal["start_utc"]), parse_iso(nominal["end_utc"])
        if end <= start or distance <= 0 or not -90 <= elevation <= 90:
            raise ValueError("窗口取值无效")
        if distance > _finite(station["max_range_au"]):
            return None, "名义窗口的距离超过设备范围。"
        if elevation < _finite(station["min_elevation_deg"]):
            return None, "窗口最大仰角低于设备最低仰角。"
        step = int(nominal.get("step_s", 3600))
        if step <= 0:
            raise ValueError("步长无效")
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return None, "名义窗口的时段、几何或参考站址资料不足。"
    return Window(start=start, end=end, max_elevation_deg=elevation, min_range_au=distance,
                  coarse_step_s=step, method="range_rate", quality={"source": "event_nominal", "is_nominal": True}), ""


def _event_target(event: dict[str, Any]) -> dict[str, Any] | None:
    raw = event.get("target")
    if not isinstance(raw, dict) or not raw:
        return None
    target = dict(raw)
    target.setdefault("id", stable_id("tgt", target.get("canonical_id", event["key"])))
    target.setdefault("name", target.get("canonical_id", "未命名目标"))
    target.setdefault("aliases", [])
    target.setdefault("object_type", "asteroid")
    target.setdefault("orbit_version", event.get("event_version", 1))
    target.setdefault("elements", {})
    target.setdefault("physical", {})
    target.setdefault("covariance", {})
    target.setdefault("covariance_status", "unknown")
    target.setdefault("source", "fixture")
    target.setdefault("is_synthetic", True)
    return target


def _event_proposals(*, workspace_id: str, profile: dict[str, Any], event: dict[str, Any],
                     event_id: str, target: dict[str, Any] | None) -> tuple[list[dict[str, Any]], str]:
    if not target:
        return [], "缺少目标资料。"
    window, note = _event_window(event, profile)
    if not window:
        return [], note
    constraints = profile.get("constraints") or {}
    if window.method not in (constraints.get("supported_methods") or []):
        return [], "设备未配置测距/测速方式。"
    physical = target.get("physical") or {}
    try:
        if not (_finite(physical["diameter_km"]) > 0 and 0 < _finite(physical["albedo"]) <= 1):
            raise ValueError("物理参数无效")
    except (KeyError, TypeError, ValueError, OverflowError):
        return [], "缺少有效的直径或反照率，不能估计观测质量。"
    max_continuous = constraints.get("max_continuous_seconds")
    if max_continuous is None:
        return [], "缺少连续观测时长上限。"
    proposals = []
    for duration in (300, 900, 1800):
        if duration > max_continuous:
            continue
        try:
            proposal = build_proposal(
                workspace_id=workspace_id, profile=profile, target=target, window=window,
                duration_s=duration, catalog_version_id=None, event_id=event_id,
                nominal=bool(event.get("nominal_only", False)), now=utcnow(),
            )
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
            return [], "事件资料或设备参数不足以计算质量与收益。"
        if proposal:
            readings = (proposal["quality"]["snr_db"], proposal["g_nats"], proposal["u_value"])
            if any(not math.isfinite(v) for v in readings if v is not None):
                return [], "事件资料无法给出有限的质量或收益估计。"
            # build_proposal 的原始 ID 刻画事件、窗口和时长；设备修订也参与新方案的身份。
            proposal["id"] = stable_id("prop", proposal["id"], profile["identity"]["id"], profile["identity"]["version"])
            proposals.append(proposal)
    if not proposals:
        return [], "准备时间、窗口长度或连续观测上限无法容纳候选时长。"
    if any(p["quality"]["status"] == "insufficient" for p in proposals):
        threshold = profile["radar"].get("min_snr_db", 12.0)
        return proposals, f"部分积分时长的预测信噪比低于 {threshold:g} dB 门限，相关方案按名义可行性供人工评估。"
    return proposals, "按本站参考站址的合成名义窗口评估。"


def _assess(connection: Any, workspace: str, profile: dict[str, Any], event_id: str,
            target_id: str | None, event: dict[str, Any], snapshot_id: int | None) -> tuple[list[dict[str, Any]], dict[str, str]]:
    target = _event_target(event) if snapshot_id else None
    if snapshot_id and target and target.get("id") != target_id:
        proposals, note = [], "快照的目标标识与事件记录不符。"
    elif snapshot_id:
        proposals, note = _event_proposals(workspace_id=workspace, profile=profile, event=event,
                                           event_id=event_id, target=target)
    else:
        proposals, note = [], "缺少可追溯的原始事件快照。"
    grouped = rank_proposals(proposals)
    preferred = (grouped["utility"] or grouped["feasibility_urgency"] or [None])[0]
    if preferred:
        state = {key: preferred[key] for key in ("ranking_mode", "g_status", "feasibility_status")}
    else:
        state = {"ranking_mode": "information_needed", "g_status": "unknown", "feasibility_status": "unknown"}
    insert_proposals(connection, proposals)
    update_event(connection, workspace, event_id, **state, payload={
        **event, "source_snapshot_id": snapshot_id, "profile_version": profile["identity"]["version"], "equipment_profile_id": profile["identity"]["id"],
        "proposal_ids": [p["id"] for p in proposals], "assessment_note": note,
    })
    return proposals, {**state, "assessment_note": note}


def reassess_workspace_events(connection: Any, workspace_id: str, profile: dict[str, Any], actor: str) -> None:
    """在设备修订事务内从租户原始快照重新生成当前事件的方案，不触发通知或写目标表。"""
    rows = connection.execute(
        "SELECT id, target_id, status, dedupe_key, payload FROM events WHERE workspace_id=? "
        "ORDER BY event_version DESC, (event_type='orbit_update') DESC, rowid DESC", (workspace_id,)
    ).fetchall()
    if not rows:
        return
    # 部分历史事件未记录 snapshot_id，以工作区内的来源、事件键与版本回查原始快照。
    snapshots_by_id = {}
    legacy_by_key = {}
    for snap in connection.execute("SELECT id, payload FROM source_snapshots WHERE workspace_id=? ORDER BY id",
                                   (workspace_id,)):
        raw = json_loads(snap["payload"], {})
        event = raw.get("event") if isinstance(raw, dict) else None
        if isinstance(event, dict) and event.get("key"):
            snapshots_by_id[snap["id"]] = event
            legacy_by_key.setdefault(_dedupe_key(event), snap["id"])
    seen = set()
    for row in rows:
        target_id = row["target_id"]
        if target_id and target_id in seen:
            if row["status"] == "active":
                update_event(connection, workspace_id, row["id"], status="superseded")
            continue
        seen.add(target_id)
        if row["status"] != "active":
            continue
        payload = json_loads(row["payload"], {})
        if not isinstance(payload, dict):
            payload = {}
        if (payload.get("profile_version"), payload.get("equipment_profile_id")) == (profile["identity"]["version"], profile["identity"]["id"]):
            continue
        snapshot_id = payload.get("source_snapshot_id", legacy_by_key.get(row["dedupe_key"]))
        event = snapshots_by_id.get(snapshot_id) if isinstance(snapshot_id, int) else None
        if not event or _dedupe_key(event) != row["dedupe_key"]:
            snapshot_id, event = None, payload
        assessed, _ = _assess(connection, workspace_id, profile, row["id"], target_id, event, snapshot_id)
        audit(connection, workspace_id, "event", row["id"], "equipment_reassessed", actor,
              f'{profile["identity"]["version"]} · {len(assessed)} 个方案')


def _notification_body(event: dict[str, Any], proposals: list[dict[str, Any]], note: str) -> str:
    grouped = rank_proposals(proposals)
    if grouped["utility"]:
        best = grouped["utility"][0]
        return (
            f"收益量化轨：{event['target_name']}，建议 {best['duration_s']} 秒，"
            f"G={best['g_nats']:.4f} nats，U={best['u_value']:.3f}，"
            f"窗口截止 {best['expires_at']}。"
        )
    if grouped["feasibility_urgency"]:
        best = grouped["feasibility_urgency"][0]
        gain = f"G 估计为 {best['g_nats']:.4f} nats" if best["g_status"] == "known" else "G 待补"
        return (
            f"可行性—紧迫性轨：{event['target_name']}，{gain}。"
            f"机会截止 {best['expires_at']}，建议 {best['duration_s']} 秒。{note}"
        )
    return f"{event['target_name']} 暂无可用方案。{note}"


def ingest_event(
    connection: Any,
    *,
    workspace_id: str,
    profile: dict[str, Any],
    event: dict[str, Any],
    backfill: bool = False,
    actor: str = "source-sync",
) -> dict[str, Any]:
    dedupe_key = _dedupe_key(event)
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    existing = find_event(connection, workspace_id, dedupe_key)
    if existing:
        return {"status": "duplicate", "event_id": existing["id"], "notifications": 0, "proposals": 0}

    target = _event_target(event)
    version = int(event.get("event_version", 1))
    event_type = event.get("event_type", "new_discovery")
    previous = None
    if target:
        previous = connection.execute(
            "SELECT event_version, event_type FROM events WHERE workspace_id=? AND target_id=? "
            "ORDER BY event_version DESC, (event_type='orbit_update') DESC, rowid DESC LIMIT 1",
            (workspace_id, target["id"]),
        ).fetchone()
    stale = bool(previous and (previous["event_version"], previous["event_type"] == "orbit_update")
                 > (version, event_type == "orbit_update"))
    fetched_at = event.get("fetched_at") or utcnow().isoformat()
    snapshot_payload = {"event": event}
    snapshot_id = insert_snapshot(
        connection,
        workspace_id=workspace_id,
        source=event.get("source", "fixture"),
        url=event.get("source_url", ""),
        fetched_at=fetched_at,
        http_status=200,
        sha256=sha256_text(json_dumps(snapshot_payload)),
        payload=snapshot_payload,
        license_text=event.get("license", "团队合成测试事件"),
        notes=event.get("notes", ""),
    )
    if target and not stale and not _target_snapshot_is_newer(connection, target["id"], version, event_type):
        target["source_snapshot_id"] = snapshot_id
        upsert_target(connection, target)
    event_id = "evt-" + stable_id("evt", workspace_id, dedupe_key).split("-", 1)[1]
    row = {
        "id": event_id,
        "workspace_id": workspace_id,
        "target_id": target["id"] if target else None,
        "event_type": event.get("event_type", "new_discovery"),
        "event_version": event.get("event_version", 1),
        "discovered_at": event.get("discovered_at"),
        "published_at": event.get("published_at"),
        "fetched_at": fetched_at,
        "processed_at": utcnow().isoformat(),
        "dedupe_key": dedupe_key,
        "ranking_mode": "information_needed",
        "g_status": "unknown",
        "feasibility_status": "unknown",
        "status": "active",
        "payload": event,
    }
    insert_event(connection, row)
    audit(connection, workspace_id, "event", event_id, "event_ingested", actor, event.get("key", ""))

    if stale:
        update_event(connection, workspace_id, event_id, status="superseded",
                     payload={**event, "source_snapshot_id": snapshot_id, "proposal_ids": [],
                              "assessment_note": "已有更新的目标轨道，保留事件供追溯。"})
        return {"status": "inserted", "event_id": event_id, "proposals": 0, "notifications": 0,
                "ranking_mode": "information_needed", "g_status": "unknown", "feasibility_status": "unknown"}
    if previous:
        connection.execute("UPDATE events SET status='superseded' WHERE workspace_id=? AND target_id=? AND id<>?",
                           (workspace_id, target["id"], event_id))
    if target and (previous or event_type == "orbit_update"):
        connection.execute(
            "UPDATE proposals SET status='superseded' WHERE workspace_id=? AND target_id=? AND status='active' "
            "AND (event_id IS NOT NULL OR ?='orbit_update')", (workspace_id, target["id"], event_type),
        )
    proposals, state = _assess(connection, workspace_id, profile, event_id, row["target_id"], event, snapshot_id)
    grouped = rank_proposals(proposals)
    notifications = 0
    if not backfill:
        target_name = target["name"] if target else event.get("key", "未知事件")
        best = (grouped["utility"] or grouped["feasibility_urgency"] or [None])[0]
        notif_key = f"{dedupe_key}:notify"
        created = insert_notification(
            connection,
            workspace_id=workspace_id,
            event_id=event_id,
            proposal_id=best["id"] if best else None,
            type=event.get("event_type", "new_discovery"),
            dedupe_key=notif_key,
            title=f"新目标响应：{target_name}",
            body=_notification_body({**event, "target_name": target_name}, proposals, state["assessment_note"]),
        )
        notifications = 1 if created is not None else 0
        audit(connection, workspace_id, "event", event_id, "notification_created", actor)
    return {
        "status": "inserted",
        "event_id": event_id,
        "proposals": len(proposals),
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
) -> dict[str, Any]:
    events = load_fixture_events(path)
    created = []
    for event in events:
        if only_keys and event["key"] not in only_keys:
            continue
        if backfill and not event.get("backfill", False):
            continue
        result = ingest_event(
            connection,
            workspace_id=workspace_id,
            profile=profile,
            event=event,
            backfill=backfill,
            actor=actor,
        )
        created.append(result)
    return {
        "attempted": len(created),
        "inserted": sum(1 for item in created if item["status"] == "inserted"),
        "duplicate": sum(1 for item in created if item["status"] == "duplicate"),
        "notifications": sum(item.get("notifications", 0) for item in created),
        "results": created,
    }
