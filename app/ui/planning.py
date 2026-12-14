"""观测规划面板的共同结构。"""

from typing import Any, Mapping

from ..recommendation_request import RECOMMENDATION_FIELDS
from .components import flash
from .format import esc
from .nav import page_url


def proposal_source(workspace: str, origin: Mapping[str, Any], event: str | None) -> tuple[str, str] | None:
    if origin.get("from_tab") == "recommendations":
        return "返回观测推荐", page_url(
            workspace, "catalog", catalog=origin.get("from_catalog"), search_recommendations="1",
            **{key: origin[key] for key in RECOMMENDATION_FIELDS if key in origin},
        ) + "#catalog-recommendations"
    if origin.get("from_tab") == "schedule":
        return "返回设备日程", page_url(
            workspace, "schedule", version=origin.get("from_version"), agenda_day=origin.get("from_day"),
            agenda_year=origin.get("from_year"), agenda_layout=origin.get("from_layout"),
        ) + "#sec-items"
    if event or origin.get("from_tab") == "events":
        return "返回巡天事件", page_url(workspace, "events", event=origin.get("from_event") or event)
    return None


def query_url(workspace: str, catalog: str, mode: str, target: str, day: str, *, chart_month: str, q: str) -> str:
    return page_url(workspace, "catalog", catalog=catalog, mode=mode, chart_month=chart_month or None,
                    target=target if mode == "target" else None, day=day if mode == "day" else None, q=q or None)


def panel(body: str, *, stage: str, context: str, back: str = "",
          back_label: str = "", close: str = "", close_label: str = "关闭规划",
          message: str = "", level: str = "info") -> str:
    previous = f'<a class="planning-back" data-planning-step href="{back}">← {esc(back_label)}</a>' if back else ""
    exit_link = f'<a class="planning-close" href="{close}">{esc(close_label)}</a>' if close else ""
    notice = flash(message, level) if message else ""
    return (
        '<dialog open class="planning-panel" aria-labelledby="planning-title">'
        '<header class="planning-head">'
        f'<h1 id="planning-title" tabindex="-1" autofocus>{esc(stage)}</h1>'
        + (f'<p>{esc(context)}</p>' if context else "")
        + f'<div class="planning-navigation">{previous}{exit_link}</div></header>'
        f'<div class="planning-body">{notice}{body}<p class="planning-feedback" role="status" hidden></p></div></dialog>'
    )


def with_background(background: str, dialog: str) -> str:
    return f'<div class="planning-background" inert>{background}</div>{dialog}'
