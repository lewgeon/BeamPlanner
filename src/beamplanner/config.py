from __future__ import annotations

import os
import re
import tomllib
from ipaddress import ip_address
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]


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
    return os.environ.get(name, default).strip()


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


def _resolve(value: str, default: str) -> Path:
    candidate = Path(value or default)
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    return candidate


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    db_path: Path

    environment: str
    release_id: str
    default_workspace: str
    demo_user: str
    simulation: bool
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

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_endpoint and self.llm_api_key and self.llm_model)

    @property
    def cloud_configured(self) -> bool:
        return bool(self.rds_url and self.redis_url)


def load_settings() -> Settings:
    _read_dotenv(PROJECT_ROOT / ".env")
    proxy = _env("BEAM_TRUSTED_PROXY")
    return Settings(
        host=_env("BEAM_HOST", "127.0.0.1"),
        port=int(_env("BEAM_PORT", "8000")),
        db_path=_resolve(_env("BEAM_DB_PATH"), "data/beamplanner.db"),

        environment=_env("BEAM_ENV", "local"),
        release_id=_env("BEAM_RELEASE_ID", "local-dev"),
        default_workspace=_env("BEAM_DEFAULT_WORKSPACE", "ws-demo"),
        demo_user=_env("BEAM_DEMO_USER", "user-a"),
        simulation=_env_bool("BEAM_SIMULATION", True),
        equipment_path=_resolve(_env("BEAM_EQUIPMENT_CONFIG"), "configs/equipment_demo.toml"),
        fixture_dir=_resolve(_env("BEAM_FIXTURE_DIR"), "data/fixtures"),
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
    )


def load_equipment(path: Path | None = None) -> dict[str, Any]:
    target = path or load_settings().equipment_path
    with target.open("rb") as handle:
        return tomllib.load(handle)

def equipment_profile_payload(config: dict[str, Any]) -> dict[str, Any]:
    profile = dict(config.get("profile", {}))
    for key in ("station", "radar", "constraints", "survey"):
        profile[key] = config[key]
    policy = dict(config["policy"])
    policy.update(config["policy"].get("refs", {}))
    profile["policy"] = policy
    return profile
