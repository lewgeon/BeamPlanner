"""目录筛选与规划来源回跳的请求字段。"""

from typing import Any, Mapping

from .recommendation_request import RECOMMENDATION_FIELDS

CATALOG_FILTERS = ("mode", "chart_month", "month", "page", "view", "q", "target", "day")
_SOURCE_FIELDS = {
    "schedule": ("from_version", "from_day", "from_year", "from_layout"),
    "events": ("from_event",),
    "recommendations": ("from_catalog", *RECOMMENDATION_FIELDS),
}
PROPOSAL_RETURN_FIELDS = (*CATALOG_FILTERS, "from_tab", *(
    field for fields in _SOURCE_FIELDS.values() for field in fields
))


def proposal_return_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    source = fields.get("from_tab")
    if source in _SOURCE_FIELDS:
        return {key: fields[key] for key in ("from_tab", *_SOURCE_FIELDS[source]) if fields.get(key)}
    return {key: fields[key] for key in CATALOG_FILTERS if fields.get(key)}
