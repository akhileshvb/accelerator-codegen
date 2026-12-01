#!/usr/bin/env bash
# PostgreSQL host: one Docker container per instance, source/build mounted in, the
# extension built in the container. Verbs: pipeline/prompts/engine_backend/host_contract.md.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/../.." && pwd)"
HOST_DIR="${HERE}/host"
: "${ACCEL_ENGINE_INSTANCE:?}" "${ACCEL_ENGINE_STATE_DIR:?}"
STATE="${ACCEL_ENGINE_STATE_DIR}"
ENV_FILE="${STATE}/env"
NAME="accel_pg_${ACCEL_ENGINE_INSTANCE}"
DB="accel_${ACCEL_ENGINE_INSTANCE//[^a-zA-Z0-9]/_}"
# a database name holds at most 63 bytes: a longer instance name keeps its head and a checksum of the whole
[[ ${#DB} -le 63 ]] || DB="${DB:0:52}_$(cksum <<<"${ACCEL_ENGINE_INSTANCE}" | cut -d' ' -f1)"
BASE_IMAGE="${ACCEL_PG_IMAGE:-postgres:17}"
IMAGE="accel-pg-build:$(cat "${HOST_DIR}/Dockerfile" <<<"${BASE_IMAGE}" - | cksum | cut -d' ' -f1)"
PASSWORD=postgres

psql_in() { docker exec -i -e PGOPTIONS="-c client_min_messages=warning" "${NAME}" psql -X -q -v ON_ERROR_STOP=1 -U postgres "$@"; }

ready() { docker exec "${NAME}" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; }

free_port() {
  local port
  for port in $(seq $((54100 + $(cksum <<<"${ACCEL_ENGINE_INSTANCE}" | cut -d' ' -f1) % 800)) 54999); do
    ss -ltn "sport = :${port}" | grep -q LISTEN || { echo "${port}"; return; }
  done
  return 1
}

load_env() { set -a; source "${ENV_FILE}"; set +a; }

cmd_info() {
  printf '{"engine": "postgres", "embedded": false, "verbs": ["info", "up", "down", "load", "build", "sql", "run", "slot"], "bench_multi_point": true, "mounts": {"ro": [], "rw": []}, "docker": true}\n'
}

# The instance's database (empty until `load`): `build` registers the extension in it.
ensure_db() {
  psql_in -d postgres -tAc "select 1 from pg_database where datname = '${DB}'" | grep -q 1 ||
    psql_in -d postgres -c "CREATE DATABASE \"${DB}\"" >/dev/null
}

# The instance image, built once per base image and Dockerfile and shared by every instance.
ensure_image() {
  local log
  docker image inspect "${IMAGE}" >/dev/null 2>&1 && return
  log="$(docker build -q --build-arg BASE_IMAGE="${BASE_IMAGE}" -t "${IMAGE}" "${HOST_DIR}" 2>&1)" || { echo "${log}" >&2; return 1; }
}

cmd_up() {
  ensure_image
  mkdir -p "${STATE}/data" "${STATE}/logs" "${ACCEL_BUILD_DIR:?}"
  if ! docker ps --format '{{.Names}}' | grep -qx "${NAME}"; then
    docker rm -f "${NAME}" >/dev/null 2>&1 || true
    local port
    port="$(free_port)"
    docker run -d --name "${NAME}" \
      --shm-size="${ACCEL_PG_SHM_SIZE:-2g}" \
      -e POSTGRES_PASSWORD="${PASSWORD}" \
      ${ACCEL_AUX_STORE:+-e ACCEL_AUX_STORE="${ACCEL_AUX_STORE}"} \
      -p "127.0.0.1:${port}:5432" \
      -v "${STATE}/data:/var/lib/postgresql/data" \
      -v "${ROOT}:/accel-src" \
      -v "${ACCEL_BUILD_DIR}:/accel-build" \
      -v "${ROOT}:${ROOT}" -v "${ACCEL_BUILD_DIR}:${ACCEL_BUILD_DIR}" -v "${STATE}:${STATE}" \
      "${IMAGE}" \
      -c shared_buffers="${ACCEL_PG_SHARED_BUFFERS:-256MB}" \
      -c work_mem=64MB -c maintenance_work_mem=256MB -c max_wal_size=2GB -c autovacuum=off \
      ${ACCEL_PG_EXTRA_ARGS:-} >/dev/null
    printf 'PGHOST=127.0.0.1\nPGPORT=%s\nPGUSER=postgres\nPGPASSWORD=%s\nACCEL_PG_DB=%s\nACCEL_PG_CONTAINER=%s\nACCEL_ENGINE_INSTANCE=%s\n' \
      "${port}" "${PASSWORD}" "${DB}" "${NAME}" "${ACCEL_ENGINE_INSTANCE}" >"${ENV_FILE}"
  fi
  local _
  for _ in $(seq 1 90); do
    if ready; then
      ensure_db
      return
    fi
    sleep 1
  done
  docker logs "${NAME}" 2>&1 | tail -40 >&2
  echo "timed out waiting for ${NAME}" >&2
  return 1
}

cmd_down() {
  docker rm -f "${NAME}" >/dev/null 2>&1 || true
  # The data directory is owned by the container's postgres user.
  [[ ! -d "${STATE}/data" ]] ||
    docker run --rm -v "${STATE}:/state" --entrypoint sh "${BASE_IMAGE}" -c 'rm -rf /state/data'
  rm -rf "${STATE}"
  # the templates of the state parent go with its last instance
  [[ ! -d "${TEMPLATES}" ]] || ! find "$(dirname "${STATE}")" -mindepth 2 -name env -print -quit 2>/dev/null | grep -q . ||
    return 0
  [[ ! -d "${TEMPLATES}" ]] || docker run --rm -v "${TEMPLATES}:/t" --entrypoint sh "${BASE_IMAGE}" -c 'rm -rf /t/* /t/.[!.]*' || true
  rmdir "${TEMPLATES}" 2>/dev/null || true
}

# The loaded database as a copy of the data directory of an earlier instance of the same load (per state parent):
# schema, constraints, dataset files and server image decide the key. The first instance loads and leaves its data
# directory as the template; the others (concurrent ones wait for it) start from a copy and rename its database.
TEMPLATES="$(dirname "${STATE}")/pg-templates"

load_key() { # schema.sql constraints.sql
  {
    cat "$1" ${2:+"$2"}
    docker image inspect -f '{{.Id}}' "${IMAGE}"
    (cd "${ACCEL_DATASET_DIR}" && ls -l --time-style=+%s -- *.tbl 2>/dev/null)
  } | sha1sum | cut -c1-16
}

as_root() { docker run --rm -v "${STATE}:${STATE}" -v "${TEMPLATES}:${TEMPLATES}" --entrypoint sh "${BASE_IMAGE}" -c "$1"; }

wait_ready() {
  local _
  for _ in $(seq 1 90); do ready && return; sleep 1; done
  docker logs "${NAME}" 2>&1 | tail -40 >&2
  echo "timed out waiting for ${NAME}" >&2
  return 1
}

load_tables() { # schema.sql constraints.sql
  local schema="$1" constraints="$2" tbl table columns
  psql_in -d "${DB}" -c 'DROP SCHEMA public CASCADE; CREATE SCHEMA public'
  sed -E -f "${HOST_DIR}/schema_to_pg.sed" "${schema}" | psql_in -d "${DB}" -f -
  # in the schema's table order, so a foreign key's referenced table is loaded first
  for table in $(grep -oiE 'create table +[a-z_0-9]+' "${schema}" | awk '{print $3}'); do
    tbl="${ACCEL_DATASET_DIR}/${table}.tbl"
    [[ -s "${tbl}" ]] || continue
    columns="$(psql_in -d "${DB}" -tAc "select count(*) from information_schema.columns where table_schema = 'public' and table_name = '${table}'")"
    # dbgen lines end with a delimiter, which would be one column too many: strip it. A bare empty field is NULL and "" the empty string.
    if (($(head -n1 "${tbl}" | tr -cd '|' | wc -c) >= columns)); then
      sed 's/|$//' "${tbl}"
    else
      cat "${tbl}"
    fi | psql_in -d "${DB}" -c "COPY ${table} FROM STDIN WITH (FORMAT csv, DELIMITER '|')"
  done
  [[ -z "${constraints}" ]] || psql_in -d "${DB}" -f - <"${constraints}"
  psql_in -d "${DB}" -c 'ANALYZE'
}

cmd_load() { # schema.sql [constraints.sql]
  local schema="$1" constraints="${2:-}" key template
  : "${ACCEL_DATASET_DIR:?}"
  ensure_db
  # loaded: this dataset into this database (a resumed run names its instance anew over the old data directory)
  if [[ "$(cat "${STATE}/loaded" 2>/dev/null)" == "${ACCEL_DATASET_DIR} ${DB}" ]]; then
    return 0
  fi
  key="$(load_key "${schema}" "${constraints}")"
  template="${TEMPLATES}/${key}"
  mkdir -p "${TEMPLATES}"
  exec 9>"${TEMPLATES}/${key}.lock"
  flock 9
  if [[ -d "${template}" ]]; then
    docker stop "${NAME}" >/dev/null
    as_root "rm -rf '${STATE}/data'/* '${STATE}/data'/.[!.]* ; cp -a '${template}/data/.' '${STATE}/data/'"
    docker start "${NAME}" >/dev/null
    wait_ready
    psql_in -d postgres -c "ALTER DATABASE \"$(cat "${template}/database")\" RENAME TO \"${DB}\"" >/dev/null
  else
    load_tables "${schema}" "${constraints}"
    docker stop "${NAME}" >/dev/null
    as_root "mkdir -p '${template}.partial' && cp -a '${STATE}/data' '${template}.partial/data' && echo '${DB}' >'${template}.partial/database' && mv '${template}.partial' '${template}'"
    docker start "${NAME}" >/dev/null
    wait_ready
  fi
  echo "${ACCEL_DATASET_DIR} ${DB}" >"${STATE}/loaded"
}

cmd_build() { # [target...]
  docker exec \
    -e ACCEL_PG_TARGETS="${*}" \
    -e ACCEL_BUILD_JOBS="${ACCEL_BUILD_JOBS:-}" -e ACCEL_CMAKE_ARGS="${ACCEL_CMAKE_ARGS:-}" \
    -e ACCEL_HOST_UID="$(id -u)" -e ACCEL_HOST_GID="$(id -g)" \
    -e ACCEL_VERUS_LIB_DIR="${ACCEL_VERUS_LIB_DIR:-}" \
    "${NAME}" bash /accel-src/backends/postgres/host/container_build.sh
  # A fresh LOAD of the new .so needs fresh backends; register against the loaded schema.
  psql_in -d "${DB}" -f - <"${HOST_DIR}/register.sql" >/dev/null
  psql_in -d "${DB}" -f - <"${HOST_DIR}/capture_triggers.sql"
  local table
  for table in $(psql_in -d "${DB}" -tAc "select tablename from pg_tables where schemaname = 'public'"); do
    psql_in -d "${DB}" -c "SELECT create_accel_mutation_triggers('${table}', 'accel_codegen')" >/dev/null
  done
}

# Build targets a slot scenario needs when they are not built yet.
ensure_built() {
  local target missing=()
  for target in "$@"; do
    docker exec "${NAME}" test -x "/accel-build/${target}" || missing+=("${target}")
  done
  [[ ${#missing[@]} -eq 0 ]] || cmd_build "${missing[@]}"
}

cmd_sql() { # file | -
  # SHOW_ALL_RESULTS=off: of a multi-statement script only the last result prints.
  psql_in -d "${DB}" --csv -v SHOW_ALL_RESULTS=off -c "$(cat "${1:--}")"
}

in_container() { # binary args...
  local binary="$1" var
  shift
  local flags=()
  # The build directory is mounted at its own path too, so paths under it need no translation.
  docker exec "${NAME}" test -f "/accel-build/${binary}" && binary="/accel-build/${binary}"
  while IFS= read -r var; do flags+=(-e "${var}"); done < <(env | grep -E '^(ACCEL_|VERUS_KIT_|PGOPTIONS=|TMPDIR=)' || true)
  # the server reads its own settings: a run's fallback switch reaches it as a session setting
  [[ -z "${ACCEL_AUX_FORCE_FALLBACK:-}" || "${ACCEL_AUX_FORCE_FALLBACK}" == 0 ]] ||
    flags+=(-e "PGOPTIONS=${PGOPTIONS:-} -c accel.force_fallback=on")
  docker exec -u "$(id -u):$(id -g)" "${flags[@]}" \
    -e ACCEL_PG_DOCKER=1 -e PGHOST=127.0.0.1 -e PGPORT=5432 -e PGUSER=postgres -e PGPASSWORD="${PASSWORD}" \
    -e ACCEL_PG_DB="${DB}" -e ACCEL_ENGINE_NAME=postgres -e ACCEL_WORKLOAD_KIND=aux_state \
    -e ACCEL_PG_DIFF_KIND=aux -e ACCEL_SRC=/accel-src \
    -e LD_LIBRARY_PATH=/accel-build:/usr/lib/postgresql/17/lib \
    "${NAME}" "${binary}" "$@"
}

# The run's thread caps are the server's settings, which take effect for workers that start after the reload: a cap the
# run does not set goes back to the default. Runs side by side on one instance share them.
apply_thread_caps() {
  local pair var setting flags=()
  for pair in ACCEL_AUX_THREADS:threads ACCEL_AUX_READ_THREADS:read_threads ACCEL_AUX_BUILD_THREADS:build_threads \
    ACCEL_AUX_MAINT_THREADS:maint_threads; do
    var="${pair%%:*}" setting="accel.${pair#*:}"
    if [[ -n "${!var:-}" ]]; then flags+=(-c "ALTER SYSTEM SET ${setting} = ${!var}"); else flags+=(-c "ALTER SYSTEM RESET ${setting}"); fi
  done
  psql_in -d postgres "${flags[@]}" -c "SELECT pg_reload_conf()" >/dev/null
  sleep 0.3
}

cmd_run() { # target|command [args...]: a built binary, else a PATH command (e.g. ctest), in the container
  apply_thread_caps
  in_container "$@"
}

# The shard-worker suite exits 0 for a scenario it does not know: require its PASS line.
shared_state_scenario() { # scenario seconds
  local log
  log="$(in_container test_postgres_shared_state "$1" "$2" 2>&1)" || { echo "${log}"; return 1; }
  echo "${log}"
  grep -q "^PASS $1\b" <<<"${log}" || { echo "scenario $1 did not report PASS"; return 1; }
}

# Which part of a scenario the suite does not cover:
#   hits_under_writes   only REPEATABLE READ readers
#   read_after_commit   not a read on another connection right after a slow commit
#   own_writes, ddl_events   no read inside a writing transaction; no DROP/RENAME/recreate
#                            or DDL during a build: fail closed
cmd_slot() { # scenario seconds
  local scenario="$1" seconds="$2" rc=0 s
  case "${scenario}" in
    epoch_stress)
      ensure_built test_postgres_shared_state test_shm_ring test_shard_segment
      shared_state_scenario concurrent "${seconds}" || rc=1
      for s in test_shm_ring test_shard_segment; do in_container "${s}" || rc=1; done ;;
    hits_under_writes | restart | txn_edges | read_after_commit)
      ensure_built test_postgres_shared_state
      for s in $(case "${scenario}" in
        hits_under_writes) echo hits_under_writes ;;
        read_after_commit) echo read_after_own_commit hit_across_connections ;;
        txn_edges) echo abort_and_savepoint truncate_rebuild ;;
        restart) echo restart_worker kill_backend ;;
      esac); do shared_state_scenario "${s}" "${seconds}" || rc=1; done ;;
    own_writes | ddl_events)
      echo "postgres: ${scenario} has no driver yet (needs a read inside a writing transaction / DDL racing a build)"
      rc=1 ;;
    *) echo "unknown scenario ${scenario}" >&2; return 2 ;;
  esac
  return "${rc}"
}

verb="${1:-}"
[[ $# -gt 0 ]] && shift
case "${verb}" in
  info | up | down | load | build | sql | run | slot) "cmd_${verb}" "$@" ;;
  *) echo "usage: host.sh info|up|down|load|build|sql|run|slot" >&2; exit 2 ;;
esac
