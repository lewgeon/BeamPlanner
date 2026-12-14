"""观测推荐请求的输入约束和工作区查询。"""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from math import isfinite
from typing import Any, Mapping

from beamplanner.catalog import catalog_target_coverage
from beamplanner.recommendations import Recommendation, occupied_seconds, quality_margin, recommend_day, recommendation_order
from beamplanner.storage import latest_schedule
from beamplanner.utils import parse_iso

from .target_library import catalog_target, require_catalog_target, require_plannable_catalog


DEFAULT_MARGIN_DB = 1.0
PRIORITIES = {
    "balanced": "综合效用优先",
    "earliest": "最早可观测优先",
    "least_time": "占用机时最少优先",
}
RECOMMENDATION_FIELDS = (
    "recommend", "recommend_target", "recommend_start", "recommend_end",
    "recommend_minutes", "recommend_margin", "recommend_priority",
)


@dataclass(frozen=True)
class RecommendationQuery:
    mode: str
    target: str
    start: date
    end: date
    limit_seconds: int | None
    margin_db: float
    priority: str

    def fields(self) -> dict[str, str]:
        return {
            "recommend": self.mode,
            "recommend_target": self.target,
            "recommend_start": self.start.isoformat(),
            "recommend_end": self.end.isoformat(),
            "recommend_minutes": str(self.limit_seconds // 60) if self.limit_seconds is not None else "",
            "recommend_margin": str(self.margin_db),
            "recommend_priority": self.priority,
        }


def coverage_span(catalog: dict[str, Any]) -> tuple[date, date]:
    coverage = catalog["coverage"]
    return (parse_iso(coverage["range_start"]).date(),
            (parse_iso(coverage["range_end"]) - timedelta(microseconds=1)).date())


def recommendation_query(fields: Mapping[str, str], catalog: dict[str, Any]) -> RecommendationQuery:
    mode = fields.get("recommend", "")
    if mode not in {"target", "day"}:
        raise ValueError("请选择按目标或按日期。")
    target = fields.get("recommend_target", "").strip() if mode == "target" else ""
    if mode == "target" and not target:
        raise ValueError("请选择目标。")
    first, last = coverage_span(catalog)
    raw_start = fields.get("recommend_start", "")
    raw_end = fields.get("recommend_end", "") if mode == "target" else raw_start
    try:
        start, end = date.fromisoformat(raw_start), date.fromisoformat(raw_end or last.isoformat())
    except ValueError as exc:
        raise ValueError("请输入有效的 UTC 日期。") from exc
    if (start.isoformat() != raw_start or (raw_end and end.isoformat() != raw_end)
            or not first <= start <= end <= last):
        raise ValueError(f"请输入 {first} 至 {last} 范围内的日期，结束日期须晚于或等于开始日期。")
    raw_minutes = fields.get("recommend_minutes", "").strip()
    limit = None
    if raw_minutes:
        try:
            minutes = int(raw_minutes) if raw_minutes.isascii() and raw_minutes.isdecimal() else 0
        except ValueError:
            minutes = 0
        if minutes <= 0:
            raise ValueError("总机时上限请输入正整数分钟。")
        limit = minutes * 60
    raw_margin = fields.get("recommend_margin", "").strip()
    try:
        margin = float(raw_margin) if raw_margin else DEFAULT_MARGIN_DB
    except ValueError as exc:
        raise ValueError("质量余量请输入非负数，单位为 dB。") from exc
    if not isfinite(margin) or margin < 0:
        raise ValueError("质量余量请输入非负数，单位为 dB。")
    priority = fields.get("recommend_priority", "") or "balanced"
    if priority not in PRIORITIES:
        raise ValueError("请选择有效的推荐偏好。")
    return RecommendationQuery(mode, target, start, end, limit, margin, priority)


def search_recommendations(
    connection: Any, catalog: dict[str, Any], profile: dict[str, Any] | None, source: str,
    query: RecommendationQuery, *, now: datetime,
) -> list[Recommendation]:
    require_plannable_catalog(catalog, profile, source)
    targets = catalog_target_coverage(catalog)
    if query.target and query.target not in targets:
        raise ValueError("请选择当前年度目录中的目标。")
    schedule = latest_schedule(connection, catalog["workspace_id"])
    selections = [query.target] if query.target else targets
    rows = []
    for target_id in selections:
        entry = targets[target_id]
        dates = sorted(day for day in entry["dates"] if query.start <= day <= query.end)
        if not dates:
            continue
        target = catalog_target(connection, target_id, catalog)
        try:
            require_catalog_target(catalog, target, source)
        except ValueError:
            rows.extend(Recommendation(target_id, entry["name"], day, "stale") for day in dates)
            continue
        for day in dates:
            rows.append(recommend_day(catalog, profile, target, day, schedule, now=now,
                                      requested_margin_db=query.margin_db, limit_seconds=query.limit_seconds,
                                      priority=query.priority))
    return sorted(rows, key=lambda row: recommendation_order(row, query.priority))


def recommendation_view_rows(rows: list[Recommendation]) -> list[Recommendation]:
    def option(proposal: dict[str, Any] | None) -> dict[str, Any] | None:
        if proposal is None:
            return None
        return {**proposal, "occupied_seconds": occupied_seconds(proposal), "quality_margin_db": quality_margin(proposal)}

    return [replace(row, preferred=option(row.preferred), shortest=option(row.shortest),
                    closest=option(row.closest)) for row in rows]
