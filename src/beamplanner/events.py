from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from beamplanner_status import (
    ACTIVE,
    DUPLICATE,
    FEASIBILITY_URGENCY,
    INFORMATION_NEEDED,
    INSERTED,
    INSUFFICIENT,
    KNOWN,
    SUPERSEDED,
    UNKNOWN,
    UTILITY,
)
from .models import Window, target_label, target_name
from .proposals import build_proposal, rank_proposals
from .quality import prepare_physical
from .utility import prepare_policy
from .storage import (
    audit,
    find_event,
    insert_event,
    insert_notification,
    insert_proposals,
    insert_snapshot,
    require_canonical_event_keys,
    update_event,
    upsert_target,
)
from .utils import json_dumps, json_loads, parse_iso, sha256_text, stable_id, utcnow


_REFERENCE_COORDINATES = ("latitude_deg", "longitude_deg", "altitude_m")


def load_fixture_events(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    events = data.get("events", [])
    reference = data.get("meta", {}).get("reference_station")
    if reference is not None:
        for event in events:
            event.setdefault("reference_station", reference)
    return events


def _normalize_event(event: dict[str, Any]) -> dict[str, Any]:
    source = event.get("source", "fixture")
    event_type = event.get("event_type", "new_discovery")
    for value, label in ((source, "来源（source）"), (event_type, "类型（event_type）"), (event.get("key"), "标识（key）")):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"请填写事件{label}")
    version = event.get("event_version", 1)
    if type(version) not in (int, str):
        raise ValueError("事件版本（event_version）需要整数")
    try:
        version = int(version)
    except ValueError as exc:
        raise ValueError("事件版本（event_version）需要整数") from exc
    if not -(2**63) <= version < 2**63:
        raise ValueError("事件版本（event_version）超出 SQLite 整数范围")
    normalized = {
        **event,
        "source": source,
        "event_type": event_type,
        "event_version": version,
    }

    nominal = normalized.get("nominal_window")
    if nominal is not None:
        if not isinstance(nominal, dict):
            raise ValueError("名义观测窗口（nominal_window）需要对象")
        if type(nominal.get("step_s")) is not int or nominal["step_s"] <= 0:
            raise ValueError("名义观测窗口的步长（nominal_window.step_s）需要正整数秒")
        reference = normalized.get("reference_station")
        if not isinstance(reference, dict):
            raise ValueError("请填写名义观测窗口的参考站址（reference_station）")
        coordinates = {}
        for key in _REFERENCE_COORDINATES:
            try:
                coordinates[key] = _finite(reference[key])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"参考站址（reference_station.{key}）需要有限数值") from exc
        normalized["reference_station"] = coordinates
    return normalized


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


def _finite(raw: Any) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("数值无效")
    return value


def reference_station_matches(reference: dict[str, Any], station: dict[str, Any]) -> bool | None:
    """Compare the three coordinates that determine whether the source window can be used."""
    if any(reference.get(key) is None or station.get(key) is None for key in _REFERENCE_COORDINATES):
        return None
    return all(reference[key] == station[key] for key in _REFERENCE_COORDINATES)


def _event_window(event: dict[str, Any], profile: dict[str, Any]) -> tuple[Window | None, str]:
    nominal = event.get("nominal_window")
    if nominal is None:
        return None, "缺少名义观测窗口。"
    site = event["reference_station"]
    station = profile["station"]
    station_match = reference_station_matches(site, station)
    if station_match is None:
        return None, "站址坐标资料不足，无法核对。"
    if station_match is False:
        return None, "当前站址与名义窗口的参考站址不同，需要本站星历。"
    try:
        distance = _finite(nominal["distance_au"])
        elevation = _finite(nominal["max_elevation_deg"])
        start, end = parse_iso(nominal["start_utc"]), parse_iso(nominal["end_utc"])
        if end <= start or distance <= 0 or not -90 <= elevation <= 90:
            raise ValueError("窗口取值无效")
        if distance > station["max_range_au"]:
            return None, "名义窗口的距离超过设备范围。"
        if elevation < station["min_elevation_deg"]:
            return None, "窗口最大仰角低于设备最低仰角。"
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return None, "名义窗口的时段、几何或参考站址资料不足。"
    return Window(start=start, end=end, max_elevation_deg=elevation, min_range_au=distance,
                  coarse_step_s=nominal["step_s"], method="range_rate", quality={"source": "event_nominal", "is_nominal": True}), ""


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
    for key in ("object_type", "covariance_status", "source"):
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


def _event_proposals(*, workspace_id: str, profile: dict[str, Any], event: dict[str, Any],
                     event_id: str, target: dict[str, Any] | None) -> tuple[list[dict[str, Any]], str]:
    """为事件名义窗口生成 300 / 900 / 1800 秒三档观测方案。

    目标缺失、参考站址不匹配、设备不支持窗口方法、物理参数不足或策略无法解析时，
    返回空方案列表和原因；三档时长都容不下窗口时同样返回空列表。

    生成观测方案的核心功能由 build_proposal() 函数实现。

    Args:
        workspace_id: 工作区标识。
        profile: 当前设备配置，提供约束、雷达参数与效用策略。
        event: 规范化后的事件，提供名义窗口与名义可行性标记。
        event_id: 事件标识，写入方案的事件关联字段。
        target: 目标档案；缺失时无法生成方案。

    Returns:
        `(方案列表, 评估说明)`。方案按 300、900、1800 秒的顺序生成；
        没有可用方案时列表为空，说明给出原因。
    """
    # 1. 没有目标档案就没有方案可挂，直接结束。
    if target is None:
        return [], "缺少目标资料。"
    # 2. 取事件携带的名义窗口，并核对参考站址、距离范围和最低仰角。
    window, note = _event_window(event, profile)
    if window is None:
        return [], note
    # 3. 设备得支持这个窗口的测距/测速方式。
    constraints = profile["constraints"]
    methods = constraints.get("supported_methods")
    if methods is None or window.method not in methods:
        return [], "设备未配置测距/测速方式。"
    # 4. 直径和反照率决定 RCS 与信噪比，缺一项就不出方案。
    physical = prepare_physical(target["physical"])
    if not physical.usable_for_event:
        return [], "缺少有效的直径或反照率，不能估计观测质量。"
    # 5. 效用策略也来自设备配置；解析失败只返回原因，不向调用方抛错。
    try:
        policy = prepare_policy(profile.get("policy"))
    except ValueError as exc:
        return [], f"设备效用策略无法计算：{exc}"
    proposals = []
    # 6. 固定试 300 / 900 / 1800 秒三档；排不进窗口或超过连续上限的档位由
    #    build_proposal 返回 None，这里只收下可行的方案。
    for duration in (300, 900, 1800):
        try:
            proposal = build_proposal(
                workspace_id=workspace_id, profile=profile, target=target, window=window,
                duration_s=duration, catalog_version_id=None, event_id=event_id,
                physical=physical, policy=policy,
                nominal=bool(event.get("nominal_only", False)), now=utcnow(),
            )
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
            return [], "事件资料或设备参数不足以计算质量与收益。"
        if proposal:
            # 质量、增益或效用出现非有限值时，宁可整体返回空，也不给出不可比较的方案。
            readings = (proposal["quality"]["snr_db"], proposal["g_nats"], proposal["u_value"])
            if any(not math.isfinite(v) for v in readings if v is not None):
                return [], "事件资料无法给出有限的质量或收益估计。"
            # build_proposal 的原始 ID 刻画事件、窗口和时长；设备修订也参与新方案的身份。
            proposal["id"] = stable_id("prop", proposal["id"], profile["identity"]["id"], profile["identity"]["version"])
            proposals.append(proposal)
    # 7. 三档全部被拒：通常是窗口太短、准备时间占满或连续观测上限小于 300 秒。
    if not proposals:
        return [], "准备时间、窗口长度或连续观测上限无法容纳候选时长。"
    # 8. 有方案就返回；若某档信噪比低于门限，说明这些方案只按名义可行性供人工评估。
    insufficient = next((p["quality"] for p in proposals if p["quality"]["status"] == INSUFFICIENT), None)
    if insufficient is not None:
        return proposals, f"部分积分时长的预测信噪比低于 {insufficient['min_snr_db']:g} dB 门限，相关方案按名义可行性供人工评估。"
    return proposals, "按本站参考站址的合成名义窗口评估。"


def _assess(
    connection: Any,
    workspace: str,
    profile: dict[str, Any],
    event_id: str,
    event: dict[str, Any],
    target: dict[str, Any] | None,
    snapshot_id: int
) -> tuple[int, dict[str, str], dict[str, Any] | None]:
    """评估事件并写入方案，更新事件的评估状态。

    方案由 _event_proposals() 生成；有可用方案时，优先取效用轨或可行性—紧迫性轨
    的第一条作为事件的首选评估状态，否则回落到信息需求轨。随后把目标、快照、
    设备版本、方案 ID 与评估说明写回事件 payload。

    Args:
        connection: 已打开的 SQLite 连接，调用方须已开启写事务。
        workspace: 工作区标识。
        profile: 当前设备配置，用于生成方案。
        event_id: 事件标识。
        event: 规范化后的事件字典。
        target: 目标档案；事件缺少目标时为 None。
        snapshot_id: 原始事件快照的标识。

    Returns:
        (方案数, 事件评估状态, 首选方案)。评估状态包含 ranking_mode、g_status、
        feasibility_status 与 assessment_note；没有可用方案时首选方案为 None。
    """
    proposals, note = _event_proposals(workspace_id=workspace, profile=profile, event=event,
                                       event_id=event_id, target=target)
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
    })
    return len(proposals), {**state, "assessment_note": note}, preferred


def _snapshot_event(payload: str | None) -> dict[str, Any]:
    raw = json_loads(payload, None)
    event = raw.get("event") if isinstance(raw, dict) else None
    if not isinstance(event, dict):
        raise ValueError("缺少有效的原始事件对象")
    return _normalize_event(event)


def reassess_workspace_events(connection: Any, workspace_id: str, profile: dict[str, Any], actor: str) -> None:
    """在设备修订事务内从租户原始快照重新生成当前事件的方案，不触发通知或写目标表。"""
    require_canonical_event_keys(connection, workspace_id)
    rows = connection.execute(
        "SELECT id, target_id, status, event_type, dedupe_key, payload FROM events WHERE workspace_id=? "
        "ORDER BY event_version DESC, (event_type='orbit_update') DESC, rowid DESC",
        (workspace_id,),
    ).fetchall()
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
        for row, snapshot_id in pending:
            assessments.append(_prepare_snapshot_assessment(row, snapshot_id, snapshots))

    for event_id in superseded:
        update_event(connection, workspace_id, event_id, status=SUPERSEDED)
    for event_id, event, target, snapshot_id in assessments:
        proposal_count, _, _ = _assess(connection, workspace_id, profile, event_id, event, target, snapshot_id)
        audit(connection, workspace_id, "event", event_id, "equipment_reassessed", actor,
              f'{profile["identity"]["version"]} · {proposal_count} 个方案')


def _prepare_snapshot_assessment(row: Any, snapshot_id: int, snapshots: dict[int, str]) -> (
    tuple[str, dict[str, Any], dict[str, Any] | None, int]
):
    try:
        if snapshot_id not in snapshots:
            raise ValueError("当前工作区找不到原始快照")
        event = _snapshot_event(snapshots[snapshot_id])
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

    _begin_ingest(connection, workspace_id)
    return _ingest_event(connection, workspace_id, profile, event, backfill, actor)


def _begin_ingest(connection: Any, workspace_id: str) -> None:
    """事件写入前进行检查
    1. 确保当前连接处于写事务中；
    2. 在事务内检查旧事件的去重键格式是否可比较。
    """

    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    require_canonical_event_keys(connection, workspace_id)


def _ingest_event(
    connection: Any,
    workspace_id: str,
    profile: dict[str, Any],
    event: dict[str, Any],
    backfill: bool,
    actor: str
)-> dict[str, Any]:
    """把一条目标事件写入数据库，并为它生成候选方案（回填时不发通知）。

    “事件”是 events 表的一行，表示“这个目标被列为待观测对象”，带目标资料、
    最佳窗口和发现时间。

    生成候选方案这一核心功能由 _assess() 完成，本函数负责规范化、查重、
    新旧判定、写快照与事件、让旧记录失效、发通知和汇总结果

    三种结局：
    - 重复：同一来源、标识和版本已入库，直接返回已有事件，不再写任何东西。
    - 更旧：同目标已有更高版本；快照和事件仍写入，但事件标为失效，只留追溯，
      不生成方案、不发通知。
    - 正常：写快照、更新目标档案、写事件，让同目标的旧记录失效，再生成方案；
      非回填时发通知。

    Args:
        connection: 已打开的 SQLite 连接，调用方须已开启写事务。
        workspace_id: 工作区标识。
        profile: 当前设备配置，用于生成事件方案。
        event: 原始事件字典，写入前会规范化；原始报文另存为快照。
        backfill: True 表示历史补录，不创建通知。
        actor: 写入审计记录的操作者标识。

    Returns:
        结果字典：状态、事件 ID、方案数、通知数，正常事件还带评估状态。

    Raises:
        ValueError: 事件字段或目标资料不满足入库契约。
    """
    # 1. 规范事件、取目标、算去重键；已存在同一事件就直接返回。
    raw_event = event
    event = _normalize_event(event)
    target = _event_target(event)
    dedupe_key = _dedupe_key(event)
    existing = find_event(connection, workspace_id, dedupe_key)
    if existing:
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
    fetched_at = event.get("fetched_at") or utcnow().isoformat()
    snapshot_json = json_dumps({"event": raw_event})
    snapshot_id = insert_snapshot(
        connection,
        workspace_id=workspace_id,
        source=event["source"],
        url=event.get("source_url", ""),
        fetched_at=fetched_at,
        http_status=200,
        sha256=sha256_text(snapshot_json),
        payload_json=snapshot_json,
        license_text=event.get("license", "团队合成测试事件"),
        notes=event.get("notes", ""),
    )
    # 4. 只有不旧、且不会覆盖更新的档案时，才更新共享的 targets 表。
    if target and not stale and not _target_snapshot_is_newer(connection, target["id"], version, event_type):
        target["source_snapshot_id"] = snapshot_id
        upsert_target(connection, target)
    # 5. 写入事件行，状态先记 ACTIVE；更旧的情况下一步再改。
    event_id = "evt-" + stable_id("evt", workspace_id, dedupe_key).split("-", 1)[1]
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
    # 8. 按名义窗口生成方案并写库，同时更新事件的评估状态。
    proposal_count, state, best = _assess(connection, workspace_id, profile, event_id, event, target, snapshot_id)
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
) -> dict[str, Any]:
    events = [
        event for event in load_fixture_events(path)
        if (not only_keys or event["key"] in only_keys) and (not backfill or event.get("backfill", False))
    ]
    created = []
    if events:
        _begin_ingest(connection, workspace_id)
        created = [_ingest_event(connection, workspace_id, profile, event, backfill, actor) for event in events]
    return {
        "attempted": len(created),
        "inserted": sum(1 for item in created if item["status"] == INSERTED),
        "duplicate": sum(1 for item in created if item["status"] == DUPLICATE),
        "notifications": sum(item.get("notifications", 0) for item in created),
        "results": created,
    }
