"""主题注册表与解析规则（契约：C-THEME-MECH@1 的 tokens 部分）。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ThemeSpec:
    """一个可替换主题的元数据；具体取值由静态样式表提供。"""

    key: str
    label: str
    density: str  # "comfortable" | "compact"
    description: str


DEFAULT_THEME: str = "console"

THEMES: dict[str, ThemeSpec] = {
    "console": ThemeSpec(
        "console",
        "观测工作台",
        "comfortable",
        "灰蓝导航与白色工作区，铜橙色标记选中项",
    ),
    "dense": ThemeSpec(
        "dense",
        "紧凑工作台",
        "compact",
        "收紧页面留白与表格行距",
    ),
}

def resolve_theme(raw: str | None) -> str:
    """把原始 ``?theme=`` 参数归一化为注册表内的主题键。

    - 白名单内 → 自身
    - 显式清除值或未知值 → 默认主题
    """
    if raw in THEMES:
        return raw
    return DEFAULT_THEME


__all__ = [
    "DEFAULT_THEME",
    "THEMES",
    "ThemeSpec",
    "resolve_theme",
]
