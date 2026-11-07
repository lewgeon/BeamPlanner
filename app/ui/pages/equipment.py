"""设备档案：显示工作区已载入的配置与年度筛选使用的几何门限。"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ...equipment_fields import FIELDS, EquipmentField, can_edit_equipment
from ..components import button, csrf_field, empty_state, field_list, hidden_fields, page_head, subnav
from ..format import MISSING, esc, fmt_text, label_of
from ..nav import page_url
from .onboarding import render_form


def _quantity(value: Any, unit: str, *, divisor: float = 1) -> str:
    if value is None or value == "":
        return MISSING
    try:
        number = float(value) / divisor
    except (TypeError, ValueError, OverflowError):
        return fmt_text(value)
    if not math.isfinite(number):
        return MISSING
    return f"{number:.8g}{'' if unit == '°' else ' '}{unit}"


def _mode_names(values: Sequence[Any] | None, labels: Any) -> str:
    if isinstance(values, str):
        values = [values]
    return "、".join(esc(label_of(labels, "mode", item)) for item in values or []) or MISSING


def _elevation_diagram(raw: Any) -> str:
    try:
        degrees = float(raw)
    except (TypeError, ValueError, OverflowError):
        degrees = math.nan
    if not 0 <= degrees <= 90:
        return '<p class="eq-chart-empty">当前配置没有可绘制的 0° 至 90° 仰角门限。</p>'

    # 正交剖面以站心为原点，SVG 的 y 轴朝下。门限两侧对称，半径只表示方向。
    cx, cy, radius = 192, 150, 115
    def on_arc(angle: float, r: float = radius) -> tuple[float, float]:
        radians = math.radians(angle)
        return cx + r * math.cos(radians), cy - r * math.sin(radians)

    right_x, top_y = on_arc(degrees)
    left_x = 2 * cx - right_x
    rings = "".join(
        f'<path d="M {cx-r} {cy} a {r} {r} 0 0 1 {2*r} 0"/>'
        for r in (radius / 3, 2 * radius / 3, radius)
    )
    spokes = []
    ticks = []
    for angle in range(0, 181, 5):
        outer_x, outer_y = on_arc(angle)
        inner_x, inner_y = on_arc(angle, radius + (6 if angle % 15 == 0 else 3))
        ticks.append(f"M{outer_x:.2f} {outer_y:.2f} L{inner_x:.2f} {inner_y:.2f}")
        if angle % 30 == 0:
            spokes.append(f"M{cx} {cy} L{outer_x:.2f} {outer_y:.2f}")

    marker = f"{degrees:g}°"
    return f"""<svg class="eq-plot" viewBox="0 0 384 178" role="img"
      aria-label="站址垂直剖面，地平线以上 {marker} 为最低仰角">
      <g class="eq-plot__grid">{rings}<path d="{' '.join(spokes)}"/></g>
      <path class="eq-plot__sky" d="M{cx} {cy} L{left_x:.2f} {top_y:.2f}
        A{radius} {radius} 0 0 1 {right_x:.2f} {top_y:.2f} Z"/>
      <path class="eq-plot__ruler" d="{' '.join(ticks)}"/>
      <path class="eq-plot__ground" d="M34 {cy} H350"/>
      <path class="eq-plot__limit" d="M{left_x:.2f} {top_y:.2f} L{cx} {cy} L{right_x:.2f} {top_y:.2f}"/>
      <circle class="eq-plot__origin" cx="{cx}" cy="{cy}" r="3"/>
      <g class="eq-plot__labels"><text x="192" y="20" text-anchor="middle">天顶 90°</text>
        <text x="346" y="166" text-anchor="end">地平线 0°</text></g></svg>"""


def _station_sheet(profile: Mapping[str, Any]) -> str:
    station = profile.get("station") or {}
    angle = station.get("min_elevation_deg")
    coords = field_list([
        ("纬度", _quantity(station.get("latitude_deg"), "°")),
        ("经度", _quantity(station.get("longitude_deg"), "°")),
        ("海拔", _quantity(station.get("altitude_m"), "m")),
        ("名义距离上限", _quantity(station.get("max_range_au"), "AU")),
    ])
    nature = profile.get("data_nature")
    profile_type = "合成设备配置" if nature == "simulation" else fmt_text(nature, "设备配置")
    return f"""<section class="eq-station" id="sec-station">
        <div class="eq-station__record"><p class="eq-record-label">{profile_type}</p>
          <h2>{fmt_text(profile.get("name"), "设备档案")}</h2>
          <p class="eq-ident">{fmt_text(profile.get("id"))} <span>/</span> {fmt_text(profile.get("version"))}</p>
          {coords}
        </div>
        <figure class="eq-figure"><figcaption><span>站址仰角剖面</span>
          <span class="eq-figure__limit">最低仰角 <b>{_quantity(angle, "°")}</b></span></figcaption>
          {_elevation_diagram(angle)}</figure>
        </section>"""


def _spec_section(anchor: str, title: str, fields: Sequence[tuple[str, str]]) -> str:
    return (
        f'<section class="eq-spec" id="{anchor}"><h2>{esc(title)}</h2>'
        f'{field_list(fields)}</section>'
    )


def _radar(radar: Mapping[str, Any]) -> str:
    return _spec_section("sec-radar", "雷达参数", [
        ("工作频率", _quantity(radar.get("frequency_hz"), "GHz", divisor=1e9)),
        ("发射功率", _quantity(radar.get("tx_power_w"), "kW", divisor=1e3)),
        ("发射增益", _quantity(radar.get("tx_gain_db"), "dB")),
        ("接收增益", _quantity(radar.get("rx_gain_db"), "dB")),
        ("系统噪声温度", _quantity(radar.get("system_temperature_k"), "K")),
        ("系统损耗", _quantity(radar.get("loss_db"), "dB")),
        ("接收带宽", _quantity(radar.get("bandwidth_hz"), "MHz", divisor=1e6)),
        ("信噪比门限", _quantity(radar.get("min_snr_db"), "dB")),
    ])


def _constraints(constraints: Mapping[str, Any], labels: Any) -> str:
    return _spec_section("sec-constraints", "观测约束", [
        ("支持方式", _mode_names(constraints.get("supported_methods"), labels)),
        ("准备时间", _quantity(constraints.get("setup_seconds"), "s")),
        ("连续观测上限", _quantity(constraints.get("max_continuous_seconds"), "s")),
        ("切换时间", _quantity(constraints.get("switch_seconds"), "s")),
        ("不支持方式", _mode_names(constraints.get("unsupported_methods"), labels)),
    ])


def _references(profile: Mapping[str, Any]) -> str:
    policy = profile.get("policy") or {}
    weights = policy.get("weights") or {}
    radar = profile.get("radar") or {}
    station = profile.get("station") or {}
    policy_weights = field_list([
        (label, fmt_text(weights.get(key)))
        for label, key in (("信息增益", "w_g"), ("紧迫性", "w_u"), ("时间成本", "w_t"),
                           ("能耗成本", "w_e"), ("费用成本", "w_c"))
    ])
    references = field_list([
        ("信息增益基准", _quantity(policy.get("g_ref_nats"), "nats")),
        ("时间基准", _quantity(policy.get("t_ref_seconds"), "s")),
        ("能耗基准", _quantity(policy.get("e_ref_kwh"), "kWh")),
        ("费用基准", fmt_text(policy.get("c_ref_money"))),
        ("整机用电假设", _quantity(radar.get("site_power_kw"), "kW")),
    ])
    sources = field_list([
        ("设备来源", fmt_text(profile.get("provenance"))),
        ("站址参考", fmt_text(station.get("reference"))),
        ("用电口径", fmt_text(radar.get("power_note"))),
    ], columns=1)
    return f"""<section class="eq-spec eq-references" id="sec-source"><h2>策略与来源</h2>
        <details><summary>效用权重与参考值 <small>{fmt_text(policy.get("version"))}</small></summary>
          <div class="eq-disclosure">{policy_weights}{references}
          <p>{fmt_text(policy.get("policy_note"), "当前配置未提供策略说明。")}</p></div></details>
        <details><summary>参数来源与配置文件</summary><div class="eq-disclosure">{sources}
        <p>演示工作区由管理员通过 <code>BEAM_EQUIPMENT_CONFIG</code> 指定 TOML 文件，在初始化工作区时运行 <code>python scripts/seed_demo.py</code> 载入配置。默认文件为 <code>configs/equipment_demo.toml</code>。</p>
        </div></details></section>"""


def _number_input(field: EquipmentField, value: str, *, error: str) -> str:
    identifier = f"eq-{field.name}"
    # Number inputs discard unparsable values on load. Keep rejected draft strings visible.
    input_type = "text" if error else "number"
    attributes = "" if error else f' min="{field.minimum}" max="{field.maximum}" step="{field.step}"'
    if error.startswith((field.label, f"请填写{field.label}")):
        attributes += ' aria-invalid="true"'
    direction = "numeric" if field.integer else "decimal"
    return f"""<div class="eq-edit-field">
      <label for="{identifier}">{esc(field.label)}</label>
      <div class="eq-edit-control"><input id="{identifier}" type="{input_type}" name="{esc(field.name)}"
        value="{esc(value)}" inputmode="{direction}" required{attributes} aria-describedby="{identifier}-unit {identifier}-hint">
        <span class="eq-edit-unit" id="{identifier}-unit">{esc(field.unit)}</span></div>
      <small id="{identifier}-hint">{field.minimum:g} 至 {field.maximum:g}</small></div>"""


def _edit_form(ctx: Mapping[str, Any], profile: Mapping[str, Any], workspace_id: str) -> str:
    url = page_url(workspace_id, "equipment")
    draft = ctx.get("equipment_draft") or {}
    error = ctx.get("equipment_error") or ""
    base = draft.get("base_version", "") if error else profile.get("version")
    stale = str(base) != str(profile.get("version"))
    original_name = profile.get("name") or "当前设备"
    version = base or MISSING
    header = page_head(kicker="", title="编辑设备参数", lede=f"{original_name} · 基于版本 {version}")
    error_html = ""
    if error or stale:
        reload = ""
        if stale:
            edit_url = page_url(workspace_id, "equipment", edit=1)
            reload = f' <a href="{edit_url}">重新载入当前配置</a>'
        error_html = (
            '<div class="flash flash--error eq-edit-error" role="alert">'
            + esc(error or "设备配置已更新，请重新载入当前配置开始编辑。") + reload + '</div>'
        )
    groups = []
    for key, title in (("station", "站址与几何"), ("radar", "雷达参数"), ("constraints", "观测约束")):
        inputs = "".join(
            _number_input(field, draft.get(field.name, "") if error else field.input_value(profile), error=error)
            for field in FIELDS if field.group == key
        )
        groups.append(
            f'<section class="eq-input-section" aria-labelledby="eq-group-{key}">'
            f'<h2 id="eq-group-{key}">{title}</h2><div class="eq-input-grid">{inputs}</div></section>'
        )
    cancel = f'<a class="btn btn--secondary" href="{url}">取消</a>'
    save = button("保存配置", disabled=stale)
    fields = csrf_field(ctx.get("csrf") or "") + hidden_fields({"workspace": workspace_id, "base_version": base})
    return (
        f'<div class="equipment-file eq-editor">{header}{error_html}'
        f'<form method="post" action="/actions/update_equipment">{fields}'
        f'<div class="eq-edit-sheet">{"".join(groups)}</div>'
        '<div class="eq-edit-bar"><p>保存后请生成新的年度目录，已有目录可按版本查看。</p>'
        f'<div class="eq-edit-actions">{cancel}{save}</div></div></form></div>'
    )


def render(ctx: Mapping[str, Any]) -> str:
    profile = ctx.get("profile") or {}
    workspace = ctx.get("workspace") or {}
    workspace_id = str(workspace.get("id") or "")
    catalog_url = page_url(workspace_id, "catalog")
    action = f'<a class="btn btn--secondary" href="{catalog_url}">查看年度目录 <span aria-hidden="true">→</span></a>'
    if can_edit_equipment(workspace, profile):
        if ctx.get("edit_equipment"):
            return _edit_form(ctx, profile, workspace_id)
        edit_url = page_url(workspace_id, "equipment", edit=1)
        action += f'<a class="btn btn--primary" href="{edit_url}">编辑参数</a>'
    header = page_head(kicker="", title="设备能力", actions=action,
                       lede="用于观测窗口筛选和任务排班的设备配置。")
    if not profile:
        create_form = render_form(
            "/actions/equipment/create",
            str(ctx.get("csrf") or ""),
            workspace_id=workspace_id,
            draft=ctx.get("equipment_draft") or {},
            error=str(ctx.get("equipment_error") or ""),
            submit_label="保存设备配置",
            title="创建设备配置",
            embedded=True,
        )
        return header + empty_state(
            "工作区尚未创建设备配置",
            "填写本站观测能力后即可生成年度目录。",
            action=create_form,
        )
    anchors = (("sec-radar", "雷达参数"), ("sec-constraints", "观测约束"), ("sec-source", "策略与来源"))
    return (
        '<div class="equipment-file">' + header + _station_sheet(profile) + subnav(anchors)
        + '<div class="eq-specs">' + _radar(profile.get("radar") or {})
        + _constraints(profile.get("constraints") or {}, ctx.get("labels"))
        + _references(profile) + "</div></div>"
    )
