"""设备字段的单位、范围及边界输入转换。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


@dataclass(frozen=True)
class EquipmentField:
    group: str
    key: str
    name: str
    label: str
    unit: str
    minimum: float
    maximum: float
    integer: bool = False
    exponent: int = 0  # 展示单位的 10 进制倍率，例如 GHz 对应 10**9 Hz。

    def validate_stored(self, value: Any) -> None:
        if value is None:
            raise ValueError(f"请填写{self.label}（{self.key}）")
        expected = "整数秒" if self.integer else "有限数值"
        if type(value) not in ((int,) if self.integer else (int, float)):
            raise ValueError(f"{self.label}（{self.key}）需要{expected}")
        scale = 10 ** self.exponent
        if not self.minimum * scale <= value <= self.maximum * scale:
            raise ValueError(f"{self.label}（{self.key}）范围为 {self.minimum} 至 {self.maximum} {self.unit}")

    def input_value(self, profile: Mapping[str, Any]) -> str:
        raw = (profile.get(self.group) or {}).get(self.key)
        try:
            value = Decimal(str(raw)).scaleb(-self.exponent)
        except (InvalidOperation, ValueError):
            return ""
        if not value.is_finite():
            return ""
        result = format(value, "f")
        return result.rstrip("0").rstrip(".") if "." in result else result

    def parse(self, form: Mapping[str, str]) -> float | int:
        raw = form.get(self.name)
        if raw is None or not str(raw).strip():
            raise ValueError(f"请填写{self.label}")
        text = str(raw).strip()
        if len(text) > 100 or not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
            raise ValueError(f"{self.label}需要有限数值")
        try:
            value = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"{self.label}需要有限数值") from None
        if not (Decimal(str(self.minimum)) <= value <= Decimal(str(self.maximum))):
            raise ValueError(f"{self.label}范围为 {self.minimum} 至 {self.maximum} {self.unit}")
        if self.integer:
            if value != value.to_integral_value():
                raise ValueError(f"{self.label}需要整数秒")
            return int(value)
        stored = float(value.scaleb(self.exponent))
        if not math.isfinite(stored) or (value != 0 and stored == 0):
            raise ValueError(f"{self.label}超出支持的数值精度")
        return stored


# 范围用于本站的合成设备编辑器。调查时段、扫描预算与效用策略由配置文件管理。
FIELDS: tuple[EquipmentField, ...] = (
    EquipmentField("station", "latitude_deg", "latitude_deg", "纬度", "°", -90, 90),
    EquipmentField("station", "longitude_deg", "longitude_deg", "经度", "°", -180, 180),
    EquipmentField("station", "altitude_m", "altitude_m", "海拔", "m", -500, 9000),
    EquipmentField("station", "min_elevation_deg", "min_elevation_deg", "最低仰角", "°", 0, 90),
    EquipmentField("station", "max_range_au", "max_range_au", "名义距离上限", "AU", 0.000001, 10),
    EquipmentField("radar", "frequency_hz", "frequency_ghz", "工作频率", "GHz", 0.001, 300, exponent=9),
    EquipmentField("radar", "tx_power_w", "tx_power_kw", "发射功率", "kW", 0.001, 100000, exponent=3),
    EquipmentField("radar", "tx_gain_db", "tx_gain_db", "发射增益", "dB", 0, 100),
    EquipmentField("radar", "rx_gain_db", "rx_gain_db", "接收增益", "dB", 0, 100),
    EquipmentField("radar", "system_temperature_k", "system_temperature_k", "系统噪声温度", "K", 1, 5000),
    EquipmentField("radar", "loss_db", "loss_db", "系统损耗", "dB", 0, 100),
    EquipmentField("radar", "bandwidth_hz", "bandwidth_mhz", "接收带宽", "MHz", 0.000001, 100000, exponent=6),
    EquipmentField("radar", "min_snr_db", "min_snr_db", "信噪比门限", "dB", -100, 100),
    EquipmentField("constraints", "setup_seconds", "setup_seconds", "准备时间", "s", 0, 86400, integer=True),
    EquipmentField("constraints", "max_continuous_seconds", "max_continuous_seconds", "连续观测上限", "s", 1, 86400, integer=True),
)
