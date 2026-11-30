#!/usr/bin/env python3
"""The small test database of a workload: its tables as schema.sql declares them (types, NOT NULL, keys), then the cut's rows.

    python3 scripts/make_test_db.py <bench> <dest.duckdb> [--source source.duckdb] [--root-rows N] [--generic]

The cut is workloads/<bench>/test_db_subset.sql when the workload has one (SQL run in a database with the source attached
read-only as `src`, creating a table per table of the schema), else the pipeline's generic join-closed sample
(accel_pipeline.data.cut_selects: the largest table by key stride, every other table the rows joined to it, joins from
the schema's foreign keys and key-named columns). Either way the rows go through the engine's own binary into tables
made from the schema, so the test database has the columns' constraints of the iteration database. Then
workloads/<bench>/schema_constraints.sql is applied when present.

The source defaults to $ACCEL_<BENCH>_DB; exit status 77 (ctest skip) when it is unset or missing.

The engine's binary: $DUCKDB_BIN, else $ACCEL_DUCKDB_ROOT/build/release/duckdb (a database written by another DuckDB
library version is not readable by the capture fork).
"""
from __future__ import annotations

import argparse
import csv
import io
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline" / "orchestrator"))


def cli() -> str:
    binary = os.environ.get("DUCKDB_BIN") or str(Path(os.environ.get("ACCEL_DUCKDB_ROOT", ROOT.parent / "duckdb-dbcapture")) / "build/release/duckdb")
    if not os.access(binary, os.X_OK):
        sys.exit(f"DuckDB CLI not found: {binary} (set DUCKDB_BIN)")
    return binary


def run(database: Path | None, sql: str, *, readonly: bool = False, rows: bool = False) -> list[list[str]]:
    cmd = [cli(), *(["-readonly"] if readonly else []), *(["-csv", "-noheader"] if rows else []), *([str(database)] if database else [])]
    proc = subprocess.run(cmd, input=sql, capture_output=True, text=True)
    if proc.returncode:
        sys.exit(f"duckdb failed: {proc.stderr.strip()}\n--- while running\n{sql[:600]}")
    return list(csv.reader(io.StringIO(proc.stdout))) if rows else []


def quote(path: Path | str) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def schema_columns(database: Path) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for table, column, dtype in run(database, "SELECT table_name, column_name, data_type FROM duckdb_columns() "
                                    "WHERE schema_name = 'main' AND NOT internal ORDER BY table_oid, column_index", rows=True):
        out.setdefault(table, []).append((column, dtype))
    return out


def subset_selects(bench: str, source: Path, columns: dict[str, list[tuple[str, str]]], work: Path) -> tuple[Path, dict[str, str]]:
    """(database the selects run in, {table: select}) for a hand-written subset."""
    staging = work / "staging.duckdb"
    run(staging, f"ATTACH {quote(source)} AS src (READ_ONLY);\n" + (ROOT / "workloads" / bench / "test_db_subset.sql").read_text(encoding="utf-8"))
    return staging, {t: f"SELECT * FROM {t}" for t in columns}


def generic_selects(bench: str, source: Path, columns: dict[str, list[tuple[str, str]]], root_rows: int) -> tuple[Path, dict[str, str]]:
    from accel_pipeline.data import cut_selects, foreign_key_links, is_integer, key_links

    schema_sql = (ROOT / "workloads" / bench / "schema.sql").read_text(encoding="utf-8")
    counts = {t: int(run(source, f"SELECT COUNT(*) FROM {t}", readonly=True, rows=True)[0][0]) for t in columns}
    schema = {t: {c: d for c, d in cols} for t, cols in columns.items()}
    integers = {t: [c for c, d in cols if is_integer(d)] for t, cols in columns.items()}
    joins = foreign_key_links(schema_sql) + key_links(schema)
    return source, cut_selects(list(columns), joins, counts, integers, root_rows)


def build(bench: str, source: Path, dest: Path, root_rows: int, generic: bool) -> None:
    workload = ROOT / "workloads" / bench
    constraints = workload / "schema_constraints.sql"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.tmp{os.getpid()}")
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as scratch:
        work = Path(scratch)
        for stale in (tmp, Path(f"{tmp}.wal")):
            stale.unlink(missing_ok=True)
        run(tmp, (workload / "schema.sql").read_text(encoding="utf-8"))
        columns = schema_columns(tmp)
        text = (workload / "schema.sql").read_text(encoding="utf-8").lower()
        columns = dict(sorted(columns.items(), key=lambda item: text.index(f"create table {item[0].lower()}")))
        if (workload / "test_db_subset.sql").is_file() and not generic:
            where, selects = subset_selects(bench, source, columns, work)
        else:
            where, selects = generic_selects(bench, source, columns, root_rows)
        for table, select in selects.items():
            names = ", ".join(c for c, _ in columns[table])
            run(where, f"COPY (SELECT {names} FROM ({select}) AS cut) TO {quote(work / (table + '.csv'))} (HEADER false);", readonly=True)
        # in the schema's table order, so a foreign key's referenced table is loaded first
        run(tmp, "".join(f"COPY {t} FROM {quote(work / (t + '.csv'))} (AUTO_DETECT false, HEADER false, ALLOW_QUOTED_NULLS false);\n" for t in columns)
            + (constraints.read_text(encoding="utf-8") if constraints.is_file() else "") + "CHECKPOINT;")
        for table in columns:
            print(f"  {table}: {run(tmp, f'SELECT COUNT(*) FROM {table}', readonly=True, rows=True)[0][0]} rows", file=sys.stderr)
    Path(f"{tmp}.wal").unlink(missing_ok=True)
    Path(f"{dest}.wal").unlink(missing_ok=True)
    shutil.move(tmp, dest)
    print(f"wrote {dest} from {source}", file=sys.stderr)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bench")
    ap.add_argument("dest", type=Path)
    ap.add_argument("--source", type=Path)
    ap.add_argument("--root-rows", type=int, default=20_000, help="rows of the largest table in a generic cut")
    ap.add_argument("--generic", action="store_true", help="the generic cut even when the workload has a test_db_subset.sql")
    args = ap.parse_args()
    source = args.source or Path(os.environ.get(f"ACCEL_{args.bench.upper()}_DB", ""))
    if not source.is_file():
        print(f"SKIP: source database {str(source)!r} not found (set ACCEL_{args.bench.upper()}_DB)", file=sys.stderr)
        sys.exit(77)
    build(args.bench, source, args.dest, args.root_rows, args.generic)


if __name__ == "__main__":
    main()
