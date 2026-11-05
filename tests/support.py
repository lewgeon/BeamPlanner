from __future__ import annotations

import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import Settings, load_settings  # noqa: E402
from beamplanner.demo import seed_workspace  # noqa: E402
from beamplanner.storage import init_db, session  # noqa: E402


class TempV2:
    def __init__(self, target_count: int = 8) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-test-"))
        base = load_settings()
        self.settings: Settings = replace(
            base,
            db_path=self.directory / "test.db",
            auto_seed=False,
            llm_endpoint="",
            llm_api_key="",
            llm_model="",
        )
        init_db(self.settings.db_path)
        with session(self.settings.db_path) as connection:
            seed_workspace(connection, self.settings, target_count=target_count)

    def cleanup(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)


def profile_for(connection, settings):
    from beamplanner.storage import latest_profile

    return latest_profile(connection, settings.default_workspace)
