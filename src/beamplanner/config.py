from __future__ import annotations

import os
import re
import tomllib
from ipaddress import ip_address
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .equipment_fields import FIELDS
from .utils import parse_iso

PROJECT_ROOT = Path(__file__).resolve().parents[2]

EQUIPMENT_SCHEMA_VERSION = 3
TARGET_SOURCES = ("demo", "real")
DEFAULT_TARGET_SOURCE = "demo"


def _read_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def _env_bool(name: str, default: bool) -> bool:
    value = _env(name, "1" if default else "0").lower()
    return value in {"1", "true", "yes", "on"}


def _contact_email(name: str) -> str:
    address = _env(name)
    if not address:
        return ""
    local, _, domain = address.partition("@")
    # Accept a single bare mailbox. Exclude mailto headers, escapes and address lists.
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if (len(address) > 254 or len(local) > 64
            or not re.fullmatch(r"[A-Za-z0-9_+!&'-]+(?:\.[A-Za-z0-9_+!&'-]+)*", local)
            or not all(re.fullmatch(label, part) for part in domain.split("."))):
        raise ValueError(f"{name} 需要填写单个邮箱地址")
    return address


def project_path(value: str | Path) -> Path:
    """相对路径按项目根展开为绝对路径，绝对路径原样返回。"""
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    db_path: Path

    environment: str
    release_id: str
    equipment_path: Path
    fixture_dir: Path
    llm_endpoint: str
    llm_api_key: str
    llm_model: str
    llm_timeout: int
    rds_url: str
    redis_url: str
    obs_bucket: str
    live_sources: bool
    trusted_proxy: str = ""
    account_contact: str = ""
    recovery_contact: str = ""
    target_source: str = DEFAULT_TARGET_SOURCE

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_endpoint and self.llm_api_key and self.llm_model)

    @property
    def cloud_configured(self) -> bool:
        return bool(self.rds_url and self.redis_url)


def load_settings() -> Settings:
    _read_dotenv(PROJECT_ROOT / ".env")
    proxy = _env("BEAM_TRUSTED_PROXY")
    target_source = os.environ.get("BEAM_TARGET_SOURCE", DEFAULT_TARGET_SOURCE).strip()
    if target_source not in TARGET_SOURCES:
        raise ValueError("BEAM_TARGET_SOURCE 需要填写 demo 或 real")
    return Settings(
        host=_env("BEAM_HOST", "127.0.0.1"),
        port=int(_env("BEAM_PORT", "8000")),
        db_path=project_path(_env("BEAM_DB_PATH", "data/beamplanner.db")),

        environment=_env("BEAM_ENV", "local"),
        release_id=_env("BEAM_RELEASE_ID", "local-dev"),
        equipment_path=project_path(_env("BEAM_EQUIPMENT_CONFIG", "configs/equipment_demo.toml")),
        fixture_dir=project_path(_env("BEAM_FIXTURE_DIR", "data/fixtures")),
        llm_endpoint=_env("BEAM_LLM_ENDPOINT"),
        llm_api_key=_env("BEAM_LLM_API_KEY"),
        llm_model=_env("BEAM_LLM_MODEL"),
        llm_timeout=int(_env("BEAM_LLM_TIMEOUT", "60")),
        rds_url=_env("BEAM_RDS_URL"),
        redis_url=_env("BEAM_REDIS_URL"),
        obs_bucket=_env("BEAM_OBS_BUCKET"),
        live_sources=_env_bool("BEAM_ALLOW_LIVE_SOURCES", False),
        trusted_proxy=str(ip_address(proxy)) if proxy else "",
        account_contact=_contact_email("BEAM_ACCOUNT_CONTACT"),
        recovery_contact=_contact_email("BEAM_RECOVERY_CONTACT"),
        target_source=target_source,
    )


class EquipmentProfileError(ValueError):
    """设备配置在进入计算前须满足的输入契约。"""


def validate_equipment(profile: object) -> None:
    """校验 profile 是否存在问题，无返回值。发现问题时直接报错

    1. profile 必须是 dict
    2. station, radar, constraints 中的元素必须合法
    3. survey 中的元素必须合法
    """
    if not isinstance(profile, dict):
        raise EquipmentProfileError("设备配置需要是一个对象")
    for field in FIELDS:
        section = profile.get(field.group)
        if not isinstance(section, dict):
            raise EquipmentProfileError(f"请填写设备配置节 [{field.group}]")
        try:
            field.validate_stored(section.get(field.key))
        except ValueError as exc:
            raise EquipmentProfileError(str(exc)) from exc

    survey = profile.get("survey")
    if not isinstance(survey, dict):
        raise EquipmentProfileError("请填写年度目录配置（survey）")
    for key, label in (
        ("coarse_step_s", "粗筛步长"), ("refine_step_s", "细化步长"),
        ("max_targets", "目标配额"),
    ):
        value = survey.get(key)
        if type(value) is not int or value <= 0:
            raise EquipmentProfileError(f"{label}（{key}）需要大于零的整数")
    dates = []
    for key, label in (("annual_start", "年度扫描开始"), ("annual_end", "年度扫描结束")):
        value = survey.get(key)
        if not isinstance(value, str):
            raise EquipmentProfileError(f"{label}（{key}）需要 ISO 日期时间文本")
        try:
            dates.append(parse_iso(value))
        except (ValueError, OverflowError) as exc:
            raise EquipmentProfileError(f"{label}（{key}）需要有效的 ISO 日期时间") from exc
    if dates[0] >= dates[1]:
        raise EquipmentProfileError("年度扫描结束（annual_end）必须晚于开始（annual_start）")


def load_equipment(path: Path) -> dict[str, Any]:
    """读取并校验 TOML 设备配置。"""
    with path.open("rb") as handle:
        profile = tomllib.load(handle)
    validate_equipment(profile)
    return profile
