from __future__ import annotations

from collections import defaultdict
import json
import sqlite3
import zlib
from typing import Any

from .catalog import CATALOG_WINDOW_RULE, build_catalog, catalog_target_revision
from .storage import latest_profile, write_transaction
from .target_library import library_details
from .utils import json_dumps, parse_iso, sha256_text


def assessment_scope(profile: dict[str, Any]) -> str:
    return sha256_text(json_dumps([CATALOG_WINDOW_RULE, profile]))


def assessment_summaries(connection: sqlite3.Connection, workspace: str, profile: dict[str, Any]) -> dict:
    return {row["target_id"]: (json.loads(row["revision"]), json.loads(row["assessment"]))
            for row in connection.execute(
                "SELECT target_id, revision, assessment FROM survey_target_assessments WHERE workspace_id=? AND scope=?",
                (workspace, assessment_scope(profile)),
            )}


def cached_windows(connection: sqlite3.Connection, workspace: str, profile: dict[str, Any],
                   targets: list[dict]) -> dict[str, tuple[dict, list[dict]]]:
    scope = assessment_scope(profile)
    result = {}
    for target in targets:
        row = connection.execute(
            "SELECT assessment, opportunities FROM survey_target_assessments "
            "WHERE workspace_id=? AND scope=? AND target_id=? AND revision=?",
            (workspace, scope, target["id"], json_dumps(catalog_target_revision(target))),
        ).fetchone()
        if row is not None:
            result[target["id"]] = json.loads(row["assessment"]), json.loads(zlib.decompress(row["opportunities"]))
    return result


def build_workspace_catalog(*, workspace: str, profile: dict, targets: list[dict], parent: dict | None,
                            change_reason: str, source: str, references: dict,
                            precomputed: dict | None = None) -> dict:
    survey = profile["survey"]
    return build_catalog(
        workspace_id=workspace, profile=profile, targets=targets, start=parse_iso(survey["annual_start"]),
        end=parse_iso(survey["annual_end"]), parent=parent, change_reason=change_reason,
        coarse_step_s=survey["coarse_step_s"], refine_step_s=survey["refine_step_s"],
        target_source=source, target_sources=references, precomputed=precomputed,
    )


def evaluate_library(connection: sqlite3.Connection, workspace: str, *, batch_size: int = 100):
    profile = latest_profile(connection, workspace)
    if profile is None:
        raise ValueError("工作区没有可用的设备配置")
    scope = assessment_scope(profile)
    targets = [entry["sbdb_target"] for entry in library_details(connection).values()
               if entry["sbdb_target"] and entry["sbdb_target"]["elements"]]
    summaries = assessment_summaries(connection, workspace, profile)
    remaining = [target for target in targets if target["id"] not in summaries
                 or summaries[target["id"]][0] != catalog_target_revision(target)]
    done = len(targets) - len(remaining)
    yield done, len(targets)
    for start in range(0, len(remaining), batch_size):
        built = build_workspace_catalog(workspace=workspace, profile=profile,
                                        targets=remaining[start:start + batch_size], parent=None,
                                        change_reason="本地目标库评估", source="real", references={})
        coverage = built["coverage"]
        windows = defaultdict(list)
        for item in built["opportunities"]:
            windows[item["target_id"]].append(item)
        rows = [(workspace, scope, target_id, json_dumps(coverage["target_revisions"][target_id]),
                 json_dumps(assessment), zlib.compress(json_dumps(windows[target_id]).encode("utf-8")))
                for target_id, assessment in coverage["target_assessments"].items()]
        with write_transaction(connection):
            current = latest_profile(connection, workspace)
            if current is None or assessment_scope(current) != scope:
                raise ValueError("设备配置已更新，请重新运行本地评估")
            connection.executemany(
                "INSERT INTO survey_target_assessments(workspace_id,scope,target_id,revision,assessment,opportunities) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(workspace_id,scope,target_id) DO UPDATE SET "
                "revision=excluded.revision,assessment=excluded.assessment,opportunities=excluded.opportunities",
                rows,
            )
        done += len(rows)
        yield done, len(targets)
