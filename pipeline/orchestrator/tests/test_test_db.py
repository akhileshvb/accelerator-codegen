from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from accel_pipeline.config import find_repo_root

REPO_ROOT = find_repo_root()
SCRIPT = REPO_ROOT / "scripts" / "make_test_db.py"
CLI = Path(os.environ.get("DUCKDB_BIN") or Path(os.environ.get("ACCEL_DUCKDB_ROOT", REPO_ROOT.parent / "duckdb-dbcapture")) / "build/release/duckdb")


def columns(database: Path) -> dict[tuple[str, str], tuple[str, bool]]:
    out = subprocess.run([str(CLI), "-readonly", "-csv", "-noheader", "-separator", "|", str(database), "-c",
                          "SELECT table_name, column_name, data_type, is_nullable FROM duckdb_columns() "
                          "WHERE schema_name = 'main' AND NOT internal"], capture_output=True, text=True, check=True).stdout
    rows = [line.split("|") for line in out.strip().splitlines()]
    return {(t, c): (d, n == "true") for t, c, d, n in rows}


@pytest.mark.skipif(not CLI.is_file(), reason="no DuckDB CLI (DUCKDB_BIN or ACCEL_DUCKDB_ROOT)")
@pytest.mark.parametrize("bench, source_env, generic", [
    ("tpch", "ACCEL_TPCH_DB", False), ("tpch", "ACCEL_TPCH_DB", True), ("kestrel", "ACCEL_KESTREL_DB", False), ("kestrel", "ACCEL_KESTREL_DB", True),
])
def test_test_database_has_the_iteration_databases_columns(tmp_path: Path, bench: str, source_env: str, generic: bool) -> None:
    """Types and NOT NULL come from schema.sql, not from the cut's SELECTs (a CREATE TABLE AS makes every column nullable)."""
    source = Path(os.environ.get(source_env, ""))
    if not source.is_file():
        pytest.skip(f"{source_env} is not set")
    dest = tmp_path / "test.duckdb"
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    subprocess.run([sys.executable, str(SCRIPT), bench, str(dest), "--source", str(source), *(["--generic"] if generic else [])], check=True, env=env, capture_output=True)
    assert columns(dest) == columns(source)


def contents(database: Path) -> dict[str, str]:
    tables = sorted({t for t, _ in columns(database)})
    return {t: subprocess.run([str(CLI), "-readonly", "-csv", "-noheader", str(database), "-c",
                               f"SELECT count(*), sum(hash(x)) FROM {t} AS x"], capture_output=True, text=True, check=True).stdout
            for t in tables}


@pytest.mark.skipif(not CLI.is_file(), reason="no DuckDB CLI (DUCKDB_BIN or ACCEL_DUCKDB_ROOT)")
@pytest.mark.parametrize("bench, source_env, generic", [("tpch", "ACCEL_TPCH_DB", False), ("tpch", "ACCEL_TPCH_DB", True)])
def test_test_database_is_reproducible(tmp_path: Path, bench: str, source_env: str, generic: bool) -> None:
    """Two builds from one source hold the same rows: every limited or sampled selection is ordered."""
    source = Path(os.environ.get(source_env, ""))
    if not source.is_file():
        pytest.skip(f"{source_env} is not set")
    builds = []
    for name in ("a", "b"):
        dest = tmp_path / f"{name}.duckdb"
        subprocess.run([sys.executable, str(SCRIPT), bench, str(dest), "--source", str(source), *(["--generic"] if generic else [])],
                       check=True, env={**os.environ, "TMPDIR": str(tmp_path)}, capture_output=True)
        builds.append(contents(dest))
    assert builds[0] == builds[1]
