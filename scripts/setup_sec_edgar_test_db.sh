#!/usr/bin/env bash
# The small SEC EDGAR test database (workloads/sec_edgar/test_db_subset.sql through scripts/make_test_db.py).
#   SEC_EDGAR_SOURCE_DB (the sf3 database), SEC_EDGAR_TEST_DB (output)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="${SEC_EDGAR_SOURCE_DB:-${ROOT}/../accelerator-codegen-duckdb/sec_edgar_sf3.duckdb}"
DEST="${SEC_EDGAR_TEST_DB:-${ROOT}/../accelerator-codegen-duckdb/sec_edgar_test.duckdb}"
exec python3 "${ROOT}/scripts/make_test_db.py" sec_edgar "${DEST}" --source "${SOURCE}"
