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
        "专业科研控制台",
        "comfortable",
        "深色标题区 + 浅色内容，克制青绿主色，数据优先",
    ),
    "dense": ThemeSpec(
        "dense",
        "高密度运维",
        "compact",
        "同色系去装饰、行高与间距收紧，用于验证主题在密度/排版上的可替换性",
    ),
}

# 显式清除语义：空值、default、reset 都表示“回到默认主题并清除本地选择”。
CLEAR_TOKENS: frozenset[str] = frozenset({"", "default", "reset"})


def resolve_theme(raw: str | None) -> str:
    """把原始 ``?theme=`` 参数归一化为注册表内的主题键。

    - 白名单内 → 自身
    - 显式清除值或未知值 → 默认主题
    """
    if raw in CLEAR_TOKENS:
        return DEFAULT_THEME
    if raw in THEMES:
        return raw
    return DEFAULT_THEME


def theme_spec(raw: str | None) -> ThemeSpec:
    """返回解析后的主题元数据（不会抛 ``KeyError``）。"""
    return THEMES[resolve_theme(raw)]


__all__ = [
    "CLEAR_TOKENS",
    "DEFAULT_THEME",
    "THEMES",
    "ThemeSpec",
    "resolve_theme",
    "theme_spec",
]