from __future__ import annotations

import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.auth import create_user  # noqa: E402
from beamplanner.catalog import build_day_proposals  # noqa: E402
from beamplanner.config import DEMO_ENV_FILE, Settings, StartupConfig  # noqa: E402
from beamplanner.demo import seed_workspace, synthetic_target  # noqa: E402
from beamplanner.storage import init_db, insert_proposals, latest_catalog, latest_profile, session  # noqa: E402


PLANNING_FIXTURE_TIME = datetime(2026, 12, 1, tzinfo=timezone.utc)


DEMO_CONFIG = StartupConfig(DEMO_ENV_FILE)
EQUIPMENT_FIXTURE = DEMO_CONFIG.path_value("BEAM_EQUIPMENT_CONFIG")
FIXTURE_DIR = DEMO_CONFIG.path_value("BEAM_FIXTURE_DIR")


def fixture_settings() -> Settings:
    return DEMO_CONFIG.settings()


def write_config(path: Path, **values: str | Path | int) -> Path:
    path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    return path


def write_service_config(path: Path, **overrides: str | Path | int) -> Path:
    values = {
        "BEAM_HOST": "127.0.0.1", "BEAM_PORT": 8010, "BEAM_ENV": "local",
        "BEAM_RELEASE_ID": "test-release", "BEAM_DB_PATH": path.with_suffix(".db"),
        "BEAM_TARGET_SOURCE": "demo", "BEAM_FIXTURE_DIR": FIXTURE_DIR,
        "BEAM_EQUIPMENT_CONFIG": EQUIPMENT_FIXTURE,
    }
    return write_config(path, **{**values, **overrides})


class TempV2:
    workspace = "ws-demo"
    user_id = "user-a"
    password = "demo123456"

    def __init__(self, target_count: int = 8, *, directory: Path | None = None) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-test-", dir=directory))
        base = fixture_settings()
        self.settings: Settings = replace(
            base,
            db_path=self.directory / "test.db",

            llm_endpoint="",
            llm_api_key="",
            llm_model="",
        )
        init_db(self.settings.db_path)
        with session(self.settings.db_path) as connection:
            seed_workspace(
                connection,
                profile=DEMO_CONFIG.equipment(),
                fixture_dir=self.settings.fixture_dir,
                workspace_id=self.workspace,
                user_id=self.user_id,
                target_count=target_count,
                schedule_at=PLANNING_FIXTURE_TIME,
            )
            self.user = create_user(
                connection,
                self.user_id,
                self.password,
                display_name=self.user_id,
                user_id=self.user_id,
            )

    def cleanup(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def plan_demo_day(self):
        with session(self.settings.db_path) as connection:
            catalog = latest_catalog(connection, self.workspace)
            profile = latest_profile(connection, self.workspace)
            proposals = build_day_proposals(catalog, profile, synthetic_target(2), date(2027, 1, 1),
                                            now=PLANNING_FIXTURE_TIME)
            insert_proposals(connection, proposals)
        return proposals
