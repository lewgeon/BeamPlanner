"""首次建站和既有工作区的设备建档表单。"""

from __future__ import annotations

from typing import Mapping

from ..components import button, csrf_field, hidden_fields, page_head
from ..equipment_inputs import equipment_inputs
from ..format import esc
from ..nav import BRAND_NAME, account_controls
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


def render_form(
    action: str,
    csrf: str,
    *,
    workspace_id: str = "",
    workspace_name: str = "",
    draft: Mapping[str, str] | None = None,
    error: str = "",
    create_station: bool = False,
) -> str:
    values = draft or {}
    name_field = ""
    if create_station:
        title = "建立观测站"
        lede = "填写站名与设备参数，创建本站的观测工作区。"
        invalid = ' aria-invalid="true" aria-describedby="onb-error"' if "观测站名称" in error else ""
        name_field = (
            '<div class="onb-station"><label for="station-name">观测站名称</label>'
            f'<input class="input" id="station-name" name="workspace_name" value="{esc(values.get("workspace_name", ""))}" '
            f'autocomplete="organization" required{invalid}>'
            '<p>要加入已有观测站，请联系平台管理员分配工作区。</p></div>'
        )
    else:
        title = "创建设备配置"
        lede = (f"为「{workspace_name}」录入首份设备参数，用于筛选可观测窗口。"
                if workspace_name else "录入设备参数，用于筛选本站的可观测窗口。")
    sample = button("用示例补全空项", variant="secondary", type_="button",
                    attrs='id="fill-examples" aria-controls="equipment-parameters" hidden')
    header = page_head(kicker="", title=title, lede=lede, actions=sample)
    error_block = (
        f'<p id="onb-error" class="flash flash--error" role="alert">{esc(error)}</p>' if error else ""
    )
    hidden = hidden_fields({"workspace": workspace_id}) if workspace_id else ""
    submit = "创建观测站" if create_station else "保存设备配置"
    return (
        f'<div class="equipment-file onb-record">{header}'
        '<p id="example-status" role="status" class="onb-status"></p>'
        f'{error_block}<form method="post" action="{esc(action)}">'
        f'{csrf_field(csrf)}{hidden}{name_field}'
        f'<div id="equipment-parameters" class="eq-edit-sheet">{equipment_inputs(values, error, EXAMPLES)}</div>'
        f'<div class="eq-edit-bar"><p>保存后可在设备能力页调整参数。</p>{button(submit)}</div>'
        '</form></div>'
    )


def render_document(
    csrf: str,
    *,
    error: str = "",
    draft: Mapping[str, str] | None = None,
    username: str = "",
    display_name: str = "",
    awaiting_assignment: bool = False,
) -> str:
    if awaiting_assignment:
        title = "等待分配工作区"
        body = (
            '<div class="onb-wait">'
            + page_head(kicker="", title=title, lede="当前账号尚未分配观测站。请联系平台管理员将你加入相应工作区。")
            + '<a class="btn btn--primary" href="/">检查分配结果</a></div>'
        )
    else:
        title = "建立观测站"
        body = render_form("/actions/onboarding", csrf, draft=draft, error=error, create_station=True)
    account = account_controls({"username": username, "display_name": display_name}, csrf)
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}" data-density="comfortable">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>{title} · beamplanner</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/equipment.css">
<link rel="stylesheet" href="/static/onboarding.css">
</head>
<body class="app">
<a class="skip-link" href="#content">跳到主要内容</a>
<header class="topbar">
<div class="brand"><img src="/static/mark.svg" alt="" width="24" height="24">{BRAND_NAME}</div>
<div class="shell-tools">{account}</div>
</header>
<main class="app__main" id="content" tabindex="-1"><div class="content">{body}</div></main>
<script src="/static/entry.js"></script>
</body>
</html>"""
