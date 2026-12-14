"""将 SQLite 一致性快照导入一个独立、空的 BeamPlanner PostgreSQL 数据库。"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from beamplanner.config import ConfigError, StartupConfig, add_env_file_option
from beamplanner.postgres import ORDERED_TABLES
from beamplanner.storage import SCHEMA, init_db, session, write_transaction

TABLES = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \(", SCHEMA)
IDENTITIES = {table: "rowid" for table in ORDERED_TABLES} | {
    table: "id" for table in re.findall(
        r"CREATE TABLE IF NOT EXISTS (\w+) \(\s*id INTEGER PRIMARY KEY AUTOINCREMENT", SCHEMA,
    )
}


def copy_database(source: Path, destination: str) -> dict[str, int]:
    with TemporaryDirectory() as directory:
        snapshot = Path(directory) / "snapshot.db"
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
            tables = {row[0] for row in original.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"meta", "workspaces"} <= tables:
                raise ValueError("源文件缺少 BeamPlanner schema")
            with closing(sqlite3.connect(snapshot)) as backup:
                original.backup(backup)
        init_db(snapshot)
        with session(snapshot, read_snapshot=True) as data:
            if data.execute(
                "SELECT 1 FROM schedule_versions JOIN workspaces ON workspaces.id=schedule_versions.workspace_id "
                "WHERE workspaces.simulation<>1 LIMIT 1"
            ).fetchone():
                raise ValueError("源库含真实工作区日程，请改用独立的合成演示库")
            init_db(destination)
            with session(destination) as db, write_transaction(db):
                return _copy_tables(data, db)


def _copy_tables(data, db) -> dict[str, int]:
    counts = {}
    for table in TABLES:
        where = " WHERE key <> 'schema_version'" if table == "meta" else ""
        if db.execute(f"SELECT 1 FROM {table}{where} LIMIT 1").fetchone():
            raise ValueError(f"目标数据库的 {table} 已有数据；请选择空的验证数据库")
    for table in TABLES:
        where = " WHERE key <> 'schema_version'" if table == "meta" else ""
        columns = [row["name"] for row in data.execute(f"PRAGMA table_info({table})")]
        if table in ORDERED_TABLES:
            columns.insert(0, "rowid")
        # Quote the SQLite column names before using them in either database.
        fields = ",".join('"' + col.replace('"', '""') + '"' for col in columns)
        values = ",".join("?" for _ in columns)
        rows = data.execute(f"SELECT {fields} FROM {table}{where}")
        inserted = 0
        while batch := rows.fetchmany(100):
            db.executemany(f"INSERT INTO {table} ({fields}) VALUES ({values})", map(tuple, batch))
            inserted += len(batch)
        if db.execute(f"SELECT count(*) FROM {table}{where}").fetchone()[0] != inserted:
            raise RuntimeError(f"{table} 导入数量核对失败")
        counts[table] = inserted
        if column := IDENTITIES.get(table):
            db.execute(
                f"SELECT setval(pg_get_serial_sequence(?, ?), COALESCE(MAX({column}), 1), "
                f"MAX({column}) IS NOT NULL) FROM {table}", (table, column),
            )
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", type=Path, required=True)
    add_env_file_option(parser)
    args = parser.parse_args()
    try:
        destination = StartupConfig(args.env_file).database_target()
        if isinstance(destination, Path):
            raise ValueError("数据库配置必须填写 BEAM_RDS_URL")
        if not args.sqlite.is_file():
            raise ValueError("SQLite 源文件不存在")
        counts = copy_database(args.sqlite, destination)
    except (ConfigError, ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"导入失败：{exc}\n")
    for table, count in counts.items():
        print(f"{table}: {count}")


if __name__ == "__main__":
    main()
