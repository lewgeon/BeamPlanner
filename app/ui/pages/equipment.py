"""设备能力页（契约：C-PAGE-CONTENT@1 的 equipment 清单）。

结构样板：``page_head`` → 5 项 ``subnav`` → 指标摘要（关键数字优先）→
三组字段列表（配置/站址/雷达）+ 右栏演示策略与数据边界。

只消费 ``ctx`` 与 ``app/ui`` 组件；不导入任何业务模块（C-CTX@1、C-A11Y@1）。
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from ..components import (
    badge,
    empty_state,
    field_list,
    metric,
    metrics,
    page_head,
    rules,
    section,
    subnav,
)
from ..format import MISSING, esc, fmt_num, fmt_text

_SUBNAV = (
    ("sec-summary", "配置摘要"),
    ("sec-station", "站址与几何"),
    ("sec-radar", "雷达与模式"),
    ("sec-policy", "演示策略"),
    ("sec-boundary", "数据边界"),
)

# 数据边界四条规则原文（R8.1、R8.2）：不得改写、不得删减。
_BOUNDARY_RULES = (
    "当前设备、目标轨道和日程均为合成数据。",
    "年度目录只含生成时已知目标，不预测尚未发现天体。",
    "公开可见窗口不代表设备空闲或获准使用。",
    "演示日程使用合成数据。",
)

_POLICY_REF_KEYS = ("g_ref_nats", "t_ref_seconds", "e_ref_kwh", "c_ref_money")

# 空/缺失配置的统一空状态文案：标题 + 下一步提示，避免输出裸“无”。
_EMPTY_SUMMARY = (
    "尚未生成设备能力配置",
    "当前工作区没有可用的设备能力配置；导入配置后可查看摘要、站址与雷达参数。",
)
_EMPTY_STATION = (
    "尚未配置站址与几何",
    "站址、海拔与仰角限制将在设备能力配置导入后显示。",
)
_EMPTY_RADAR = (
    "尚未配置雷达与模式",
    "频率、功率、噪声与支持方式将在设备能力配置导入后显示。",
)
_EMPTY_POLICY = (
    "尚未配置演示策略",
    "权重与基准值将在策略配置导入后显示。",
)


def _catalog_badge(catalog: Mapping[str, Any] | None) -> str:
    """当前目录标识 + 数据性质；无目录时显示“尚未生成”。"""
    if not catalog:
        return badge("尚未生成", "muted")
    coverage = catalog.get("coverage") or {}
    return (
        badge(catalog.get("id") or MISSING, "ok")
        + f' <span class="muted">{fmt_text(coverage.get("data_nature"))}</span>'
    )


def _is_missing(value: Any) -> bool:
    """配置值是否缺失；``0`` / ``False`` 属于有效值，不能按缺失处理。"""
    return value is None or value == ""


def _quantity(
    value: Any,
    unit: str,
    *,
    divisor: float | None = None,
    digits: int = 3,
) -> tuple[str, str]:
    """返回（显示文本, 单位）。

    ``divisor`` 负责 Hz→GHz/MHz 一类换算，``digits`` 为既有精度口径；
    缺值时文本为 ``—`` 且不附带单位，避免出现 “— GHz”。
    """
    if _is_missing(value):
        return MISSING, ""
    if divisor is None:
        return fmt_text(value), unit
    try:
        scaled = float(value) / divisor
    except (TypeError, ValueError):
        return fmt_text(value), unit
    return fmt_num(scaled, digits), unit


def _quantity_text(
    value: Any,
    unit: str,
    *,
    divisor: float | None = None,
    digits: int = 3,
) -> str:
    """字段列表用的“数值 + 单位”文本；缺值只输出占位符。

    角度沿用既有无空格写法（``40.0°``），其余单位保留原有空格。
    """
    text, suffix = _quantity(value, unit, divisor=divisor, digits=digits)
    if not suffix:
        return text
    return f"{text}{suffix}" if unit == "°" else f"{text} {suffix}"


def _metric(
    label: str,
    value: Any,
    unit: str,
    *,
    divisor: float | None = None,
    digits: int = 3,
) -> str:
    """单个指标卡；沿用字段列表的单位与精度。"""
    text, suffix = _quantity(value, unit, divisor=divisor, digits=digits)
    return metric(label, text, unit=suffix)


def _join_methods(values: Sequence[Any] | None) -> str:
    """把观测方式列表拼成中文顿号文本；空列表回退占位符。"""
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        return fmt_text(values)
    items = [str(item) for item in values if not _is_missing(item)]
    return esc("、".join(items)) if items else MISSING


def _seconds_span(constraints: Mapping[str, Any]) -> str:
    """准备 / 切换 / 连续上限：缺项回退占位符，全部缺失时只输出一个占位符。"""
    parts = []
    for key in ("setup_seconds", "switch_seconds", "max_continuous_seconds"):
        value = constraints.get(key)
        parts.append(MISSING if _is_missing(value) else f"{fmt_text(value)}s")
    if all(part == MISSING for part in parts):
        return MISSING
    return " / ".join(parts)


def _gain_pair(radar: Mapping[str, Any]) -> str:
    """收发增益成对显示；两侧都缺失时只输出一个占位符。"""
    tx = radar.get("tx_gain_db")
    rx = radar.get("rx_gain_db")
    if _is_missing(tx) and _is_missing(rx):
        return MISSING
    return f"{fmt_text(tx)} / {fmt_text(rx)} dB"


def _bandwidth_and_threshold(radar: Mapping[str, Any]) -> str:
    """带宽（MHz，1 位）与门限（dB）同格显示，保持既有文案。"""
    bandwidth = _quantity_text(radar.get("bandwidth_hz"), "MHz", divisor=1e6, digits=1)
    threshold = fmt_text(radar.get("min_snr_db"))
    if bandwidth == MISSING:
        return f"{MISSING} / {threshold} dB"
    return f"{bandwidth} / {threshold} dB"


def _site_power(radar: Mapping[str, Any]) -> str:
    """整机用电假设 + 口径说明；两者缺失时只输出占位符。"""
    power = _quantity_text(radar.get("site_power_kw"), "kW")
    note = fmt_text(radar.get("power_note"))
    if note == MISSING:
        return power
    if power == MISSING:
        return note
    return f"{power} · {note}"


def _summary_rows(profile: Mapping[str, Any]) -> list[tuple[str, str]]:
    return [
        (
            "配置 ID / 版本",
            f'{fmt_text(profile.get("id"))} / {fmt_text(profile.get("version"))}',
        ),
        ("名称", fmt_text(profile.get("name"))),
        ("来源性质", fmt_text(profile.get("provenance"))),
        ("数据性质", fmt_text(profile.get("data_nature"))),
    ]


def _station_rows(station: Mapping[str, Any]) -> list[tuple[str, str]]:
    return [
        ("纬度", _quantity_text(station.get("latitude_deg"), "°")),
        ("经度", _quantity_text(station.get("longitude_deg"), "°")),
        ("海拔", _quantity_text(station.get("altitude_m"), "m")),
        ("最低仰角", _quantity_text(station.get("min_elevation_deg"), "°")),
        ("名义距离上限", _quantity_text(station.get("max_range_au"), "AU")),
        ("参考", fmt_text(station.get("reference"))),
    ]


def _radar_rows(
    radar: Mapping[str, Any],
    constraints: Mapping[str, Any],
) -> list[tuple[str, str]]:
    return [
        (
            "频率",
            _quantity_text(radar.get("frequency_hz"), "GHz", divisor=1e9, digits=3),
        ),
        (
            "发射功率",
            _quantity_text(radar.get("tx_power_w"), "kW", divisor=1000, digits=0),
        ),
        ("收发增益", _gain_pair(radar)),
        ("系统噪声", _quantity_text(radar.get("system_temperature_k"), "K")),
        ("带宽 / 门限", _bandwidth_and_threshold(radar)),
        ("整机用电假设", _site_power(radar)),
        ("支持方式", _join_methods(constraints.get("supported_methods"))),
        ("不支持方式", _join_methods(constraints.get("unsupported_methods"))),
        ("准备 / 切换 / 连续上限", _seconds_span(constraints)),
    ]


def _metrics_strip(station: Mapping[str, Any], radar: Mapping[str, Any]) -> str:
    """关键数字优先：形成页面顶部的指标摘要带。"""
    return metrics(
        [
            _metric("频率", radar.get("frequency_hz"), "GHz", divisor=1e9, digits=3),
            _metric("发射功率", radar.get("tx_power_w"), "kW", divisor=1000, digits=0),
            _metric("带宽", radar.get("bandwidth_hz"), "MHz", divisor=1e6, digits=1),
            _metric("系统噪声", radar.get("system_temperature_k"), "K"),
            _metric("最低仰角", station.get("min_elevation_deg"), "°"),
            _metric("名义距离上限", station.get("max_range_au"), "AU"),
        ],
        columns=6,
    )


def _policy_block(policy: Mapping[str, Any]) -> str:
    """策略权重 JSON + 基准值字段列表；权重与基准值均原样保留。"""
    payload = {
        "weights": policy.get("weights"),
        "refs": {key: policy.get(key) for key in _POLICY_REF_KEYS},
    }
    policy_json = json.dumps(payload, ensure_ascii=False, indent=2)
    ref_rows = [(key, fmt_text(policy.get(key))) for key in _POLICY_REF_KEYS]
    return (
        field_list(ref_rows)
        + f'<pre class="source">{esc(policy_json)}</pre>'
    )


def _layout(main_col: str, side_col: str) -> str:
    return (
        f'<div class="layout"><div class="main-col">{main_col}</div>'
        f'<aside class="side-col">{side_col}</aside></div>'
    )


def render(ctx: Mapping[str, Any]) -> str:
    profile = ctx.get("profile") or {}
    station = profile.get("station") or {}
    radar = profile.get("radar") or {}
    constraints = profile.get("constraints") or {}
    policy = profile.get("policy") or {}
    catalog = ctx.get("catalog")

    page = page_head(
        kicker="OBJECT 1",
        title="设备能力与配置",
        lede="演示使用合成设备配置。",
        chips=_catalog_badge(catalog),
    )

    if not profile:
        # 无配置时仍保留五个锚点区块，用空状态说明“下一步”，不输出裸“无”。
        main_col = "".join(
            (
                section(
                    "sec-summary",
                    title="配置摘要",
                    body=empty_state(*_EMPTY_SUMMARY),
                ),
                section(
                    "sec-station",
                    title="站址与几何",
                    body=empty_state(*_EMPTY_STATION),
                ),
                section(
                    "sec-radar",
                    title="雷达与模式",
                    body=empty_state(*_EMPTY_RADAR),
                ),
            )
        )
        side_col = "".join(
            (
                section(
                    "sec-policy",
                    title="演示策略",
                    body=empty_state(*_EMPTY_POLICY),
                ),
                section(
                    "sec-boundary",
                    title="数据边界",
                    body=rules(_BOUNDARY_RULES),
                ),
            )
        )
        return page + subnav(_SUBNAV) + _layout(main_col, side_col)

    summary_body: str = field_list(_summary_rows(profile))
    station_body: str = (
        field_list(_station_rows(station))
        if station
        else empty_state(*_EMPTY_STATION)
    )
    radar_body: str = (
        field_list(_radar_rows(radar, constraints))
        if radar
        else empty_state(*_EMPTY_RADAR)
    )
    policy_body: str = (
        _policy_block(policy)
        if policy
        else empty_state(*_EMPTY_POLICY)
    )

    main_col = "".join(
        (
            section("sec-summary", title="配置摘要", body=summary_body),
            section("sec-station", title="站址与几何", body=station_body),
            section("sec-radar", title="雷达与模式", body=radar_body),
        )
    )
    side_col = "".join(
        (
            section(
                "sec-policy",
                title="演示策略",
                lead="权重展示的是团队策略，不是自然真理。合成演示只计时间成本；电费/能耗字段保留但不启用。",
                body=policy_body,
            ),
            section(
                "sec-boundary",
                title="数据边界",
                body=rules(_BOUNDARY_RULES),
            ),
        )
    )

    return (
        page
        + subnav(_SUBNAV)
        + _metrics_strip(station, radar)
        + _layout(main_col, side_col)
    )