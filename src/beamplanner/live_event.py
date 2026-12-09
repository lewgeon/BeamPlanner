from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Any


from .ephemeris import coarse_windows, refine_window, refine_windows
from .models import Window
from .proposals import integration_start, setup_plan
from beamplanner_status import KIND_TASK
from .schedule import (
    non_removable_schedule_items, proposal_schedule_status, schedule_item_timing,
)
from .utils import iso, utcnow

EVENT_DURATIONS_S = (300, 900, 1800)
REAL_FIRST_DAYS = 14
REAL_MAX_DAYS = 60
EVENT_WINDOW_EVIDENCE = "event_window"
_ORBIT_KEYS = ("a_au", "e", "i_deg", "raan_deg", "argp_deg", "mean_anomaly_deg")


@dataclass(frozen=True)
class EventSearch:
    start: datetime
    end: datetime
    coarse_step_s: int
    refine_step_s: int


def parse_event_timestamp(value: Any, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError("缺少时区")
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"事件字段 {field} 需要带时区的 ISO 日期时间") from exc


def parse_event_license(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请填写事件许可（license）")
    return value


def parse_event_search(value: Any) -> EventSearch:
    if not isinstance(value, dict):
        raise ValueError("事件搜索区间（search）需要对象")
    for key in ("start_utc", "end_utc", "coarse_step_s", "refine_step_s"):
        if key not in value:
            raise ValueError(f"请填写事件搜索区间 search.{key}")
    start = parse_event_timestamp(value["start_utc"], "search.start_utc")
    end = parse_event_timestamp(value["end_utc"], "search.end_utc")
    if end <= start:
        raise ValueError("事件搜索区间 search.end_utc 必须晚于 search.start_utc")
    for key in ("coarse_step_s", "refine_step_s"):
        if type(value[key]) is not int or value[key] <= 0:
            raise ValueError(f"事件搜索步长 search.{key} 需要正整数秒")
    return EventSearch(start, end, value["coarse_step_s"], value["refine_step_s"])


def _orbit_issue(target: dict[str, Any]) -> str:
    elements = target["elements"]
    for key in _ORBIT_KEYS:
        if key not in elements:
            return f"目标缺少轨道根数 elements.{key}。"
        try:
            value = float(elements[key])
        except (TypeError, ValueError, OverflowError):
            return f"目标轨道根数 elements.{key} 需要有限数值。"
        if not math.isfinite(value):
            return f"目标轨道根数 elements.{key} 需要有限数值。"
        if key == "a_au" and value <= 0:
            return "目标轨道根数 elements.a_au 需要大于零。"
        if key == "e" and not 0 <= value < 1:
            return "目标轨道根数 elements.e 需要在 [0, 1) 内。"
    return ""


def select_event_window(
    target: dict[str, Any],
    profile: dict[str, Any],
    search: EventSearch,
    *,
    distance_first: bool = False,
    schedule_items: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    nearest_first: bool = True,
) -> tuple[Window | None, str]:
    """按几何顺序返回第一个能放下最短积分且避开已发布日程的细化窗口。"""
    issue = _orbit_issue(target)
    if issue:
        return None, issue
    windows = coarse_windows(target, profile, search.start, search.end, search.coarse_step_s)
    if not windows:
        return None, "搜索区间内无可见窗口，请核对本站最低仰角与最大测距。"
    schedule_items = [] if schedule_items is None else schedule_items
    now = utcnow() if now is None else now
    setup_seconds, scope = setup_plan(profile, target)
    shortest = EVENT_DURATIONS_S[0]
    required = shortest + (setup_seconds if scope == "window" else 0)
    continuous = profile["constraints"]["max_continuous_seconds"]

    def order(window: Window) -> tuple[float, float, datetime]:
        if distance_first:
            return (window.min_range_au, -window.max_elevation_deg, window.start)
        return (-window.max_elevation_deg, window.min_range_au, window.start)

    first = None
    for coarse in sorted(windows, key=order):
        window = refine_window(coarse, target, profile, search.start, search.end, search.refine_step_s)
        if first is None:
            first = window
        if continuous < shortest:
            break
        if (window.end - window.start).total_seconds() < required:
            continue
        if integration_start(window, target, profile, shortest, schedule_items, now=now,
                             nearest_first=nearest_first) is None:
            continue
        return window, ""
    return first, "准备时间、窗口长度、连续观测上限或已发布日程无法容纳候选时长。"


def _event_segment_fits(window: Window, target: dict[str, Any], profile: dict[str, Any],
                        duration_s: int) -> bool:
    if duration_s > profile["constraints"]["max_continuous_seconds"]:
        return False
    setup_seconds, scope = setup_plan(profile, target)
    required = duration_s + (setup_seconds if scope == "window" else 0)
    return (window.end - window.start).total_seconds() >= required


def _preparation_blocked_starts(items: list[dict[str, Any]], setup_seconds: int,
                                duration_s: int,
                                max_duration: int) -> list[tuple[datetime, datetime]]:
    """返回普通任务只挡住准备阶段的起点区间，积分重叠时仍允许预览移除。"""
    blocks = []
    for item in items:
        if item.get("locked") or item.get("kind") != KIND_TASK:
            continue
        integration, occupied, _ = schedule_item_timing(item)
        if (integration[1] - integration[0]).total_seconds() > max_duration:
            continue
        if occupied[0] < integration[0]:
            blocks.append((
                occupied[0] - timedelta(seconds=duration_s),
                integration[0] - timedelta(seconds=duration_s) + timedelta(microseconds=1),
            ))

        blocks.append((
            integration[1] - timedelta(microseconds=1),
            integration[1] + timedelta(seconds=setup_seconds),
        ))
    return blocks


def _ordered_event_segments(search: EventSearch, target: dict[str, Any],
                            profile: dict[str, Any]) -> list[Window]:
    segments = []
    for coarse in coarse_windows(target, profile, search.start, search.end, search.coarse_step_s):
        segments.extend(refine_windows(
            coarse, target, profile, search.start, search.end, search.refine_step_s,
        ))
    return sorted(segments, key=lambda window: (
        window.min_range_au, -window.max_elevation_deg, window.start,
    ))


def select_event_window_from_search(
    target: dict[str, Any],
    profile: dict[str, Any],
    search: EventSearch,
    *,
    schedule_items: list[dict[str, Any]],
    now: datetime,
    duration_s: int = EVENT_DURATIONS_S[0],
    allow_adjustable: bool = True,
) -> tuple[Window | None, datetime | None, str, bool]:
    """在给定搜索范围内按全部细化区段的站心距离选窗。

    先找无冲突时段；allow_adjustable 为真且所有无冲突时段都排不下时，再用
    proposal_schedule_status 的预览规则判断能否移除可调整任务。返回
    (窗口, 已选积分起点, 失败原因, 是否需要预览移除)。
    """
    segments = _ordered_event_segments(search, target, profile)
    if not segments:
        return None, None, "搜索区间内无可见窗口，请核对本站最低仰角与最大测距。", False
    setup_seconds, _ = setup_plan(profile, target)
    max_duration = profile["constraints"]["max_continuous_seconds"]
    non_removable = non_removable_schedule_items(schedule_items, max_duration)
    prep_blocks = tuple(_preparation_blocked_starts(
        schedule_items, setup_seconds, duration_s, max_duration))
    for segment in segments:
        if not _event_segment_fits(segment, target, profile, duration_s):
            continue
        clear = integration_start(segment, target, profile, duration_s, schedule_items, now=now)
        if clear is not None:
            return segment, clear[0], "", False
        if not allow_adjustable or non_removable == schedule_items:
            continue
        fallback = integration_start(
            segment, target, profile, duration_s, non_removable,
            now=now, extra_blocked=prep_blocks,
        )
        if fallback is None:
            continue
        chosen = fallback[0]
        proposal_like = {
            "id": "event-candidate",
            "start_utc": chosen.isoformat(),
            "end_utc": (chosen + timedelta(seconds=duration_s)).isoformat(),
            "setup_seconds": setup_seconds,
        }
        status, _ = proposal_schedule_status(proposal_like, schedule_items, max_duration)
        if status == "adjustment":
            return segment, chosen, "", True
        if status == "clear":
            return segment, chosen, "", False
    note = "准备时间、窗口长度、连续观测上限或已发布日程无法容纳候选时长。"
    return segments[0], None, note, False


def select_real_event_window(
    target: dict[str, Any],
    profile: dict[str, Any],
    anchor: datetime,
    *,
    first_days: int,
    max_days: int,
    coarse_step_s: int,
    refine_step_s: int,
    schedule_items: list[dict[str, Any]],
    now: datetime,
    duration_s: int = EVENT_DURATIONS_S[0],
) -> tuple[EventSearch, Window | None, datetime | None, str, bool]:
    """从 CAD 锚点先搜近窗，确认近窗确实排不下再扩大到搜索上限。

    先完成全部轮次的无冲突搜索，只有都排不下时才回退到最近的可调整时段。
    """
    if first_days <= 0 or max_days < first_days:
        raise ValueError("真实事件择窗需要正的近期范围，且搜索上限不小于近期范围")
    spans = (first_days,) if max_days == first_days else (first_days, max_days)
    last_search = None
    last_window = None
    last_start = None
    last_note = "搜索区间内无可见窗口，请核对本站最低仰角与最大测距。"
    for allow_adjustable in (False, True):
        for days in spans:
            search = EventSearch(anchor - timedelta(days=days), anchor + timedelta(days=days),
                                 coarse_step_s, refine_step_s)
            last_search = search
            window, start, note, requires_preview = select_event_window_from_search(
                target, profile, search, schedule_items=schedule_items, now=now,
                duration_s=duration_s, allow_adjustable=allow_adjustable,
            )
            if window is not None and not note:
                return search, window, start, "", requires_preview
            last_window = window
            last_start = start
            last_note = note
    return last_search, last_window, last_start, last_note, False


def event_window_evidence(proposal: dict[str, Any]) -> dict[str, Any] | None:
    return next((item for item in proposal["evidence"]
                 if isinstance(item, dict) and item.get("kind") == EVENT_WINDOW_EVIDENCE), None)


def build_event_from_target(target: dict[str, Any], start: str, end: str, *,
                            coarse_step_s: int, refine_step_s: int,
                            source: str | None = None,
                            license_text: str | None = None,
                            notes: str | None = None,
                            data_nature: str | None = None,
                            is_synthetic: bool = True) -> dict[str, Any]:
    """组装事件；本站窗口由事件入库流程计算。"""
    if not target.get("id"):
        raise ValueError("目标缺少 id")
    if is_synthetic:
        source = "virtual-demo" if source is None else source
        license_text = "团队合成虚拟目标" if license_text is None else license_text
        notes = "合成二体星历演示目标" if notes is None else notes
        data_nature = "simulation" if data_nature is None else data_nature
    event = {
        "key": f"virtual-{target['id']}" if is_synthetic else f"jpl-{target['id']}",
        "event_type": "new_discovery",
        "event_version": 1,
        "source": source,
        "target": {"source": "synthetic", **target, "is_synthetic": True} if is_synthetic else {**target},
        "search": {
            "start_utc": start,
            "end_utc": end,
            "coarse_step_s": coarse_step_s,
            "refine_step_s": refine_step_s,
        },
        "license": parse_event_license(license_text),
    }
    if notes is not None:
        event["notes"] = notes
    if data_nature is not None:
        event["data_nature"] = data_nature
    if is_synthetic:
        now = iso(utcnow())
        event.update(discovered_at=now, published_at=now, fetched_at=now)
    return event
