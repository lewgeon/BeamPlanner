"""文本格式化与标签查表工具。

本模块只依赖 Python 标准库，语义等价于原业务模块的 ISO 解析，
但不导入任何业务实现（契约：C-CTX-LABELS@1、2.1.3）。
"""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any, Mapping

MISSING = "—"


def mapping_value(value: Any) -> Mapping[str, Any]:
    """只使用 JSON 对象的键值；旧记录中的标量按缺项展示。"""
    return value if isinstance(value, Mapping) else {}


def sequence_value(value: Any) -> list[Any]:
    """只使用 JSON 列表，不把字符串拆成单个字符。"""
    return list(value) if isinstance(value, (list, tuple)) else []


def record_list(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in sequence_value(value) if isinstance(item, Mapping)]


def esc(value: Any) -> str:
    """HTML 转义；``None`` 归一为空串，与原渲染入口语义一致。"""
    return html.escape("" if value is None else str(value), quote=True)


def parse_iso_utc(value: str | None) -> datetime:
    """解析 ISO-8601 时间并转为 UTC。

    等价于原业务工具的行为：去首尾空白、``Z`` → ``+00:00``、
    naive 时间视为 UTC、最终统一 ``astimezone(UTC)``。
    """
    text = (value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def fmt_dt(value: str | None) -> str:
    """时间显示：``%m-%d %H:%M``；缺值显示占位符，解析失败回退原文。"""
    return fmt_utc(value, "%m-%d %H:%M")


def fmt_utc(value: str | None, pattern: str = "%Y-%m-%d %H:%M") -> str:
    """显示 UTC 日期或时刻；格式由页面指定，异常值作为原文转义。"""
    if not value:
        return MISSING
    try:
        parsed = parse_iso_utc(value)
    except (ValueError, TypeError, AttributeError):
        return esc(value)
    return parsed.strftime(pattern)


def fmt_num(value: Any, digits: int = 3) -> str:
    """数值显示：固定小数位；缺值显示占位符，非数值回退转义原文。"""
    if value is None:
        return MISSING
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return esc(value)


def target_label(name: str | None, target_id: str | None) -> str:
    return name if isinstance(name, str) and name.strip() and name != target_id else "未命名目标"


def fmt_text(value: Any, placeholder: str = MISSING) -> str:
    """任意文本显示：``None``/空串统一回退占位符，避免出现字面量空值。"""
    if value is None:
        return placeholder
    text = str(value)
    if not text:
        return placeholder
    return esc(text)


def label_of(
    labels: Mapping[str, Mapping[str, str]] | None,
    group: str,
    value: Any,
) -> str:
    """从 ``ctx`` 注入的标签映射查表，查不到时回退原值。

    ``labels`` 缺失或缺少对应分组时不抛异常（C-CTX-LABELS@1）。
    """
    if labels:
        group_labels = labels.get(group)
        if group_labels:
            try:
                label = group_labels.get(value)
            except TypeError:  # 不可哈希的异常输入不应影响渲染
                label = None
            if label:
                return label
    return "" if value is None else str(value)


__all__ = [
    "MISSING",
    "esc",
    "fmt_dt",
    "fmt_num",
    "fmt_text",
    "fmt_utc",
    "label_of",
    "mapping_value",
    "parse_iso_utc",
    "record_list",
    "sequence_value",
]
