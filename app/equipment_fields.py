"""仿真设备的可编辑字段、显示单位与输入验证。"""

from __future__ import annotations

from typing import Any, Mapping

from beamplanner.equipment_fields import EquipmentField, FIELDS


class EquipmentFormError(ValueError):
    def __init__(self, fields: dict[str, str]):
        self.fields = fields
        super().__init__(next(iter(fields.values())))


def parse_equipment_form(
    form: Mapping[str, str], *, station_name: str | None = None,
) -> dict[EquipmentField, float | int]:
    """Validate the submitted fields together before changing any station data."""
    errors = {}
    if station_name is not None:
        if not station_name:
            errors["workspace_name"] = "请填写观测站名称"
        elif len(station_name) > 60:
            errors["workspace_name"] = "观测站名称最多 60 个字符"
    values = {}
    for field in FIELDS:
        try:
            values[field] = field.parse(form)
        except ValueError as exc:
            errors[field.name] = str(exc)
    if errors:
        raise EquipmentFormError(errors)
    return values


def can_edit_equipment(workspace: Mapping[str, Any] | None, profile: Mapping[str, Any] | None) -> bool:
    identity = (profile or {}).get("identity") or {}
    return bool(workspace and profile and workspace.get("simulation") == 1
                and identity.get("is_real_facility") is False and identity.get("upload_allowed") is True
                and identity.get("data_nature") == "simulation")
