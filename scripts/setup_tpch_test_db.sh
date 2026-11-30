#!/usr/bin/env bash
# The small TPC-H test database (workloads/tpch/test_db_subset.sql), written by the engine's own CLI so that the engine
# reads it (a database written by another DuckDB library version is not readable by the capture fork).
#   TPCH_SOURCE_DB (SF1 database), TPCH_TEST_DB (output), DUCKDB_BIN (default: the capture fork's CLI), FORCE=1 to rebuild
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="${TPCH_SOURCE_DB:-${ROOT}/../accelerator-codegen-duckdb/tpch_sf1.duckdb}"
DEST="${TPCH_TEST_DB:-${ROOT}/../accelerator-codegen-duckdb/tpch_test.duckdb}"
CLI="${DUCKDB_BIN:-${ACCEL_DUCKDB_ROOT:-${ROOT}/../duckdb-dbcapture}/build/release/duckdb}"
[[ -f "${SOURCE}" ]] || { echo "source database not found: ${SOURCE}" >&2; exit 1; }
[[ -x "${CLI}" ]] || { echo "DuckDB CLI not found: ${CLI} (set DUCKDB_BIN)" >&2; exit 1; }
if [[ ! -f "${DEST}" || "${FORCE:-0}" == 1 ]]; then
  rm -f "${DEST}" "${DEST}.wal"
  { echo "ATTACH '${SOURCE}' AS src (READ_ONLY);"; cat "${ROOT}/workloads/tpch/test_db_subset.sql"; } | "${CLI}" "${DEST}"
fi
"${CLI}" -readonly "${DEST}" -c "SELECT 'lineitem' AS t, count(*) AS n FROM lineitem UNION ALL SELECT 'orders', count(*) FROM orders;"
echo "test database: ${DEST}"
