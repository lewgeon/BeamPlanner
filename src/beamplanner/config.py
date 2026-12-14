from __future__ import annotations

import re
import tomllib
from argparse import ArgumentParser
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from typing import Any

from .equipment_fields import FIELDS
from .models import MODE_LABELS
from .utils import parse_iso

PROJECT_ROOT = Path(__file__).resolve().parents[2]

EQUIPMENT_SCHEMA_VERSION = 3
TARGET_SOURCES = ("demo", "real")
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"
DEMO_ENV_FILE = PROJECT_ROOT / "configs/demo.env"
DEMO_DB_PATH = PROJECT_ROOT / "data/demo.db"
DEMO_DB_DIR = PROJECT_ROOT / "tmp/demo"
SMOKE_DB_DIR = PROJECT_ROOT / "tmp/smoke"
LLM_TIMEOUT_SECONDS = 60


class ConfigError(ValueError):
    """启动配置文件或字段错误。"""


def add_env_file_option(parser: ArgumentParser, *, default: Path = DEFAULT_ENV_FILE) -> None:
    parser.add_argument("--env-file", type=Path, default=default,
                        help=f"启动配置文件（默认 {default.relative_to(PROJECT_ROOT)}）")


def _read_dotenv(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"无法读取启动配置文件 {path}：{exc}") from exc
    values = {}
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ConfigError(f"{path} 第 {number} 行需要 KEY=VALUE")
        if key in values:
            raise ConfigError(f"{path} 第 {number} 行重复设置 {key}")
        value = value.strip()
        if value.startswith(('"', "'")):
            if len(value) == 1 or value[-1] != value[0]:
                raise ConfigError(f"{path} 第 {number} 行的 {key} 引号未闭合")
            value = value[1:-1].strip()
        values[key] = value
    return values


def _single_mailbox(address: str) -> bool:
    local, _, domain = address.partition("@")
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    return (len(address) <= 254 and len(local) <= 64
            and re.fullmatch(r"[A-Za-z0-9_+!&'-]+(?:\.[A-Za-z0-9_+!&'-]+)*", local) is not None
            and all(re.fullmatch(label, part) for part in domain.split(".")))


def project_path(value: str | Path) -> Path:
    """相对路径按项目根展开为绝对路径，绝对路径原样返回。"""
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class WorkspaceSettings:
    db_path: Path
    target_source: str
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

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_endpoint and self.llm_api_key and self.llm_model)

    @property
    def cloud_configured(self) -> bool:
        return bool(self.rds_url and self.redis_url)

    @property
    def database_target(self) -> Path | str:
        return self.rds_url or self.db_path


@dataclass(frozen=True, kw_only=True)
class Settings(WorkspaceSettings):
    host: str
    port: int
    environment: str
    release_id: str


class StartupConfig:
    def __init__(self, path: str | Path = DEFAULT_ENV_FILE):
        self.path = project_path(path).resolve()
        self._values = _read_dotenv(self.path)

    def _error(self, field: str, message: str) -> ConfigError:
        return ConfigError(f"{self.path} 中的 {field} {message}")

    def required(self, field: str) -> str:
        value = self._values.get(field)
        if value is None:
            raise self._error(field, "未设置")
        if not value:
            raise self._error(field, "不能为空")
        return value

    def path_value(self, field: str) -> Path:
        return project_path(self.required(field))

    def equipment(self) -> dict[str, Any]:
        field = "BEAM_EQUIPMENT_CONFIG"
        path = self.path_value(field)
        try:
            return load_equipment(path)
        except (OSError, UnicodeError, ValueError) as exc:
            raise self._error(field, f"无法读取设备配置 {path}：{exc}") from exc

    def _positive_int(self, field: str, value: str) -> int:
        try:
            number = int(value)
        except ValueError as exc:
            raise self._error(field, "需要填写正整数") from exc
        if number <= 0:
            raise self._error(field, "需要填写正整数")
        return number

    def port(self) -> int:
        port = self._positive_int("BEAM_PORT", self.required("BEAM_PORT"))
        if port > 65535:
            raise self._error("BEAM_PORT", "需要填写 1–65535 之间的端口")
        return port

    def target_source(self, *, expected: str | None = None) -> str:
        source = self.required("BEAM_TARGET_SOURCE")
        if source not in TARGET_SOURCES:
            raise self._error("BEAM_TARGET_SOURCE", "需要填写 demo 或 real")
        if expected is not None and source != expected:
            raise self._error("BEAM_TARGET_SOURCE", f"需要填写 {expected}")
        return source

    def database(self, *, purpose: str | None = None) -> Path:
        path = self.path_value("BEAM_DB_PATH").resolve()
        demo = path == DEMO_DB_PATH.resolve() or path.is_relative_to(DEMO_DB_DIR.resolve())
        smoke = path.is_relative_to(SMOKE_DB_DIR.resolve())
        if purpose == "demo" and not demo:
            raise self._error("BEAM_DB_PATH", "必须指向 data/demo.db 或 tmp/demo/ 下的演示库")
        if purpose == "real" and (demo or smoke):
            raise self._error("BEAM_DB_PATH", "真实目标库必须位于演示与冒烟位置之外")
        if purpose == "smoke" and (not smoke or path.exists() or path == SMOKE_DB_DIR.resolve()):
            raise self._error("BEAM_DB_PATH", "必须指向 tmp/smoke/ 下尚未创建的数据库")
        if path.is_dir() or path == DEMO_DB_DIR.resolve():
            raise self._error("BEAM_DB_PATH", "需要填写数据库文件路径")
        return path

    def _optional(self, field: str) -> str:
        return self._values.get(field, "")

    def _service_url(self, field: str, schemes: tuple[str, ...]) -> str:
        value = self._optional(field)
        if value and not value.startswith(schemes):
            raise self._error(field, "的连接地址协议无效")
        return value

    def database_target(self) -> Path | str:
        return self._service_url("BEAM_RDS_URL", ("postgresql://", "postgres://")) or self.database()

    def _contact(self, field: str) -> str:
        address = self._optional(field)
        if address and not _single_mailbox(address):
            raise self._error(field, "需要填写单个邮箱地址")
        return address

    def _proxy(self) -> str:
        field = "BEAM_TRUSTED_PROXY"
        value = self._optional(field)
        if not value:
            return ""
        try:
            return str(ip_address(value))
        except ValueError as exc:
            raise self._error(field, "需要填写 IP 地址") from exc

    def _live_sources(self) -> bool:
        field = "BEAM_ALLOW_LIVE_SOURCES"
        value = self._optional(field).lower()
        if value in {"", "0", "false", "no", "off"}:
            return False
        if value in {"1", "true", "yes", "on"}:
            return True
        raise self._error(field, "需要填写 0 或 1")

    def smoke_settings(self) -> WorkspaceSettings:
        source = self.target_source(expected="demo")
        settings = WorkspaceSettings(**self._workspace_fields(source, purpose="smoke"))
        fixture = settings.fixture_dir / "events.json"
        if not fixture.is_file():
            raise self._error("BEAM_FIXTURE_DIR", f"缺少事件夹具：{fixture}")
        return settings

    def settings(self) -> Settings:
        source = self.target_source()
        purpose = "real" if source == "real" else None
        return Settings(host=self.required("BEAM_HOST"), port=self.port(),
                        environment=self.required("BEAM_ENV"), release_id=self.required("BEAM_RELEASE_ID"),
                        **self._workspace_fields(source, purpose=purpose))

    def _workspace_fields(self, source: str, *, purpose: str | None) -> dict[str, Any]:
        timeout = self._optional("BEAM_LLM_TIMEOUT")
        return dict(
            db_path=self.database(purpose=purpose),
            target_source=source,
            fixture_dir=self.path_value("BEAM_FIXTURE_DIR"),
            llm_endpoint=self._optional("BEAM_LLM_ENDPOINT"),
            llm_api_key=self._optional("BEAM_LLM_API_KEY"),
            llm_model=self._optional("BEAM_LLM_MODEL"),
            llm_timeout=self._positive_int("BEAM_LLM_TIMEOUT", timeout) if timeout else LLM_TIMEOUT_SECONDS,
            rds_url=self._service_url("BEAM_RDS_URL", ("postgresql://", "postgres://")),
            redis_url=self._service_url("BEAM_REDIS_URL", ("redis://", "rediss://")),
            obs_bucket=self._optional("BEAM_OBS_BUCKET"),
            live_sources=self._live_sources(),
            trusted_proxy=self._proxy(),
            account_contact=self._contact("BEAM_ACCOUNT_CONTACT"),
            recovery_contact=self._contact("BEAM_RECOVERY_CONTACT"),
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

    constraints = profile["constraints"]
    if "setup_scope" in constraints and constraints["setup_scope"] not in ("pre", "window"):
        raise EquipmentProfileError("准备口径（setup_scope）需要填写 pre 或 window")
    if "supported_methods" in constraints:
        methods = constraints["supported_methods"]
        if not isinstance(methods, list) or not methods or any(
            not isinstance(method, str) or method not in MODE_LABELS for method in methods
        ):
            raise EquipmentProfileError(
                f"支持方式（supported_methods）需要非空列表，可填写 {'、'.join(MODE_LABELS)}"
            )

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
