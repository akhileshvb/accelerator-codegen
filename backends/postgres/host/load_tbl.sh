#!/usr/bin/env bash
# Load <table>.tbl files (one '|'-separated row per line, no escaping, a trailing empty field kept) into the instance's
# Postgres database: the workload's DDL through schema_to_pg.sed, the rows through COPY ... csv with quoting off.
# As in load_duckdb.sh, an empty field is NULL.
#   ACCEL_ENGINE_INSTANCE=... ACCEL_ENGINE_STATE_DIR=... load_tbl.sh <tbl_dir> <schema.sql> [constraints.sql]
# Tables load in the schema's order (a foreign key's referenced table first); a table without a file stays empty.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${ACCEL_ENGINE_INSTANCE:?}" "${ACCEL_ENGINE_STATE_DIR:?}"
TBL_DIR="$1" SCHEMA="$2" CONSTRAINTS="${3:-}"
NAME="accel_pg_${ACCEL_ENGINE_INSTANCE}"
DB="accel_${ACCEL_ENGINE_INSTANCE//[^a-zA-Z0-9]/_}"
psql_in() { docker exec -i -e PGOPTIONS="-c client_min_messages=warning" "${NAME}" psql -X -q -v ON_ERROR_STOP=1 -U postgres -d "${DB}" "$@"; }

psql_in -c 'DROP SCHEMA public CASCADE; CREATE SCHEMA public'
sed -E -f "${HERE}/schema_to_pg.sed" "${SCHEMA}" | psql_in -f -
for table in $(grep -oiE 'create table +[a-z_0-9]+' "${SCHEMA}" | awk '{print $3}'); do
  [[ -f "${TBL_DIR}/${table}.tbl" ]] || continue
  psql_in -c "COPY ${table} FROM STDIN WITH (FORMAT csv, DELIMITER '|', QUOTE E'\\x01', ESCAPE E'\\x01', NULL '')" <"${TBL_DIR}/${table}.tbl"
done
[[ -z "${CONSTRAINTS}" ]] || psql_in -f - <"${CONSTRAINTS}"
psql_in -c 'ANALYZE'
