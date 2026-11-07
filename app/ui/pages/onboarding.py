"""首次引导表单：独立页面，与设备页空态共用同一组输入。"""

from __future__ import annotations

from typing import Any, Mapping

from ...equipment_fields import FIELDS
from ..components import button, csrf_field, hidden_fields
from ..format import esc
from ..tokens import DEFAULT_THEME

EXAMPLES = {
    "latitude_deg": "40",
    "longitude_deg": "116",
    "altitude_m": "100",
    "min_elevation_deg": "15",
    "max_range_au": "0.6",
    "frequency_ghz": "8.56",
    "tx_power_kw": "1000",
    "tx_gain_db": "78",
    "rx_gain_db": "78",
    "system_temperature_k": "150",
    "loss_db": "3",
    "bandwidth_mhz": "1000",
    "min_snr_db": "10",
    "setup_seconds": "480",
    "max_continuous_seconds": "1800",
}

GROUPS = (("station", "站址与几何"), ("radar", "雷达参数"), ("constraints", "观测约束"))


def _input(field: Any, draft: Mapping[str, str] | None) -> str:
    value = draft.get(field.name, "") if draft else EXAMPLES.get(field.name, "")
    return (
        f'<label class="onb-field"><span>{esc(field.label)}'
        f'<em>{esc(field.unit)}</em></span>'
        f'<input name="{esc(field.name)}" value="{esc(value)}" inputmode="decimal" '
        f'step="{field.step}" autocomplete="off" required></label>'
    )


def render_form(
    action: str,
    csrf: str,
    *,
    workspace_id: str = "",
    draft: Mapping[str, str] | None = None,
    error: str = "",
    submit_label: str = "创建观测站",
    include_name: bool = False,
    name_value: str = "",
    title: str = "建立观测站",
    embedded: bool = False,
) -> str:
    error_block = f'<p class="onb-error" role="alert">{esc(error)}</p>' if error else ""
    name_field = ""
    if include_name:
        name_field = (
            '<label class="onb-field onb-field--wide"><span>观测站名称'
            '<em>必填</em></span>'
            f'<input name="workspace_name" value="{esc(name_value)}" maxlength="60" '
            'autocomplete="organization" required></label>'
        )
    hidden = {"workspace": workspace_id} if workspace_id else {}
    groups = "".join(
        f'<fieldset class="onb-group"><legend>{esc(label)}</legend><div class="onb-grid">'
        + "".join(_input(field, draft) for field in FIELDS if field.group == key)
        + "</div></fieldset>"
        for key, label in GROUPS
    )
    panel = "onb-inline" if embedded else "onb-panel"
    heading = ""
    if not embedded:
        heading = (
            f'<h1 class="onb-title">{esc(title)}</h1>'
            '<p class="onb-lede">填写本站观测能力。保存后即可生成年度机会目录；示例值请按本站实际情况修改。</p>'
        )
    return (
        f'<section class="{panel}">{heading}{error_block}'
        f'<form class="onb-form" method="post" action="{esc(action)}">'
        f'{csrf_field(csrf)}{hidden_fields(hidden)}{name_field}{groups}'
        '<p class="onb-note">用电功率与电费未要求填写；未填写时相关能耗显示为未知。</p>'
        f'<div class="onb-actions">{button(submit_label)}</div>'
        "</form></section>"
    )


def render_document(
    csrf: str,
    *,
    error: str = "",
    draft: Mapping[str, str] | None = None,
    username: str = "",
) -> str:
    form = render_form(
        "/actions/onboarding",
        csrf,
        draft=draft,
        error=error,
        include_name=True,
        name_value=(draft or {}).get("workspace_name", ""),
    )
    account = f'<span class="onb-account">当前账号：{esc(username)}</span>' if username else ""
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}" data-density="comfortable">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>建立观测站 · beamplanner</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/onboarding.css">
</head>
<body class="onb">
<main class="onb-shell"><div class="onb-brand">beamplanner{account}</div>{form}</main>
</body>
</html>"""