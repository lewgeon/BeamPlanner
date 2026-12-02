from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Any

from .ephemeris import coarse_windows, refine_window
from .models import Window
from .proposals import setup_plan
from .utils import iso, utcnow

EVENT_DURATIONS_S = (300, 900, 1800)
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


def select_event_window(target: dict[str, Any], profile: dict[str, Any],
                        search: EventSearch) -> tuple[Window | None, str]:
    if issue := _orbit_issue(target):
        return None, issue
    windows = coarse_windows(target, profile, search.start, search.end, search.coarse_step_s)
    if not windows:
        return None, "搜索区间内无可见窗口，请核对本站最低仰角与最大测距。"
    setup_seconds, scope = setup_plan(profile, target)
    shortest = EVENT_DURATIONS_S[0]
    required = shortest + (setup_seconds if scope == "window" else 0)
    continuous = profile["constraints"]["max_continuous_seconds"]
    first = None
    for coarse in sorted(windows, key=lambda w: (-w.max_elevation_deg, w.min_range_au, w.start)):
        window = refine_window(coarse, target, profile, search.start, search.end, search.refine_step_s)
        if first is None:
            first = window
        if continuous < shortest:
            break
        if (window.end - window.start).total_seconds() >= required:
            return window, ""
    return first, "准备时间、窗口长度或连续观测上限无法容纳候选时长。"


def event_window_evidence(proposal: dict[str, Any]) -> dict[str, Any] | None:
    return next((item for item in proposal["evidence"]
                 if isinstance(item, dict) and item.get("kind") == EVENT_WINDOW_EVIDENCE), None)


def build_event_from_target(target: dict[str, Any], start: str, end: str, *,
                            coarse_step_s: int, refine_step_s: int) -> dict[str, Any]:
    """组装命令行合成事件，本站窗口由事件入库流程计算。"""
    if not target.get("id"):
        raise ValueError("目标缺少 id")
    now = iso(utcnow())
    return {
        "key": f"virtual-{target['id']}",
        "event_type": "new_discovery",
        "event_version": 1,
        "source": "virtual-demo",
        "target": {"source": "synthetic", **target, "is_synthetic": True},
        "search": {
            "start_utc": start,
            "end_utc": end,
            "coarse_step_s": coarse_step_s,
            "refine_step_s": refine_step_s,
        },
        "discovered_at": now,
        "published_at": now,
        "fetched_at": now,
        "license": "团队合成虚拟目标",
        "notes": "合成二体星历演示目标",
        "data_nature": "simulation",
    }
