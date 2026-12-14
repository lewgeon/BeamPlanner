from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from beamplanner_status import (
    FEASIBILITY_URGENCY,
    INFORMATION_NEEDED,
    NOMINAL,
    QUALIFIED,
    UNKNOWN,
    UNSUPPORTED,
    UTILITY,
)

RANGE_RATE_METHOD = "range_rate"


@dataclass
class Window:
    start: datetime
    end: datetime
    max_elevation_deg: float
    min_range_au: float
    coarse_step_s: int
    refined_step_s: int | None = None
    method: str = RANGE_RATE_METHOD
    quality: dict[str, Any] = field(default_factory=dict)
    min_range_at: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "start_utc": self.start.isoformat(),
            "end_utc": self.end.isoformat(),
            "max_elevation_deg": round(self.max_elevation_deg, 3),
            "min_range_au": round(self.min_range_au, 6),
            "min_range_at_utc": (
                None if self.min_range_at is None
                else self.min_range_at.astimezone(timezone.utc).isoformat()
            ),
            "coarse_step_s": self.coarse_step_s,
            "refined_step_s": self.refined_step_s,
            "method": self.method,
            "quality": self.quality,
        }


@dataclass
class GainResult:
    g_nats: float | None
    status: str
    dimension: int
    reason: str
    area_ratio: float | None = None


@dataclass
class UtilityResult:
    value: float | None
    status: str
    components: dict[str, float]
    unknown: list[str] = field(default_factory=list)
    policy_version: str = ""


def preparation_start(integration_start: datetime, setup_seconds: int) -> datetime:
    return integration_start - timedelta(seconds=setup_seconds)


def supports_observation_method(profile: dict[str, Any], method: str) -> bool:
    methods = profile["constraints"].get("supported_methods")
    return methods is not None and method in methods


def target_name(name: str | None, target_id: str | None) -> str | None:
    return name if isinstance(name, str) and name.strip() and name != target_id else None


def target_label(name: str | None, target_id: str | None, *, fallback: str = "未命名目标") -> str:
    label = target_name(name, target_id)
    return fallback if label is None else label


MODE_LABELS = {
    RANGE_RATE_METHOD: "测距/测速定轨",
    "imaging": "雷达成像",
    "speckle": "散斑观测",
    "period": "自转周期测量",
}

RANKING_LABELS = {
    UTILITY: "收益量化轨",
    FEASIBILITY_URGENCY: "可行性—紧迫性轨",
    INFORMATION_NEEDED: "待补信息",
}

FEASIBILITY_LABELS = {
    QUALIFIED: "有依据满足能力条件",
    NOMINAL: "需按假设条件观测",
    UNKNOWN: "几何或关键参数不足",
    UNSUPPORTED: "不支持",
}
