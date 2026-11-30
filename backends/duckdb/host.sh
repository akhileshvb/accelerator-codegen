#!/usr/bin/env bash
# DuckDB host (embedded): the database is one file under ACCEL_ENGINE_STATE_DIR.
# Verbs: backends/{engine}/host contract (pipeline/prompts/engine_backend/host_contract.md).
# `run` replaces the literal argument {db} with the database path; a target that is not a file
# in the build directory runs as a PATH command (e.g. ctest). Both see the `env` file.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/../.." && pwd)"
: "${ACCEL_ENGINE_STATE_DIR:?}"
STATE="${ACCEL_ENGINE_STATE_DIR}"
DB="${STATE}/engine.duckdb"
ENV_FILE="${STATE}/env"
BUILD="${ACCEL_BUILD_DIR:-${ROOT}/build-release}"
DUCKDB_ROOT="${ACCEL_DUCKDB_ROOT:-${ACCEL_PIPELINE_PRIMARY_REPO:-${ROOT}}/../duckdb-dbcapture}"
CLI="${ACCEL_DUCKDB_CLI:-${DUCKDB_ROOT}/build/release/duckdb}"

duckdb_cli() { "${CLI}" "$@"; }

load_env() { set -a; source "${ENV_FILE}"; set +a; }

# JSON array of the existing directories among the arguments (the `info` verb's mounts).
json_dirs() {
  local out="" d
  for d in "$@"; do
    [[ -n "${d}" && -d "${d}" ]] || continue
    d="$(cd "${d}" && pwd -P)"
    out+="${out:+, }\"${d}\""
  done
  printf '[%s]' "${out}"
}

cmd_info() {
  # mounts: the external checkouts the verbs need at runtime (absolute, existing); docker: they need the daemon
  printf '{"engine": "duckdb", "embedded": true, "verbs": ["info", "up", "down", "load", "build", "sql", "run", "slot"], "hit_contract": true, "db_file": {"magic": "DUCK", "versions": [64, 65, 66, 67, 68]}, "bench_multi_point": true, "mounts": {"ro": %s, "rw": []}, "docker": false}\n' \
    "$(json_dirs "${DUCKDB_ROOT}")"
}

cmd_up() {
  mkdir -p "${STATE}/logs"
  printf 'ACCEL_DB=%s\n' "${DB}" >"${ENV_FILE}"
}

cmd_down() { rm -rf "${STATE}"; }

# The loaded database of one (schema, constraints, dataset) is built once per state parent directory and copied (a
# reflink where the filesystem has them) into each instance's state: a run's instances all hold the same data.
load_key() { # schema.sql [constraints.sql]
  {
    cat "$@"
    realpath "${ACCEL_DATASET_DIR}"
    stat -c '%s %Y' "$(realpath "${CLI}")"  # the binary that writes the file: its storage version must match the reader's
    find "${ACCEL_DATASET_DIR}" -maxdepth 1 -type f -printf '%f %s %T@\n' | sort
  } | sha256sum | cut -c1-24
}

build_loaded_db() { # target schema.sql [constraints.sql]
  local target="$1" schema="$2" constraints="${3:-}" tbl table
  rm -f "${target}" "${target}.wal"
  {
    cat "${schema}"
    # in the schema's table order, so a foreign key's referenced table is loaded first
    for table in $(grep -oiE 'create table +[a-z_0-9]+' "${schema}" | awk '{print $3}'); do
      tbl="${ACCEL_DATASET_DIR}/${table}.tbl"
      [[ ! -s "${tbl}" ]] || echo "COPY ${table} FROM '${tbl}' (DELIMITER '|', HEADER false, ALLOW_QUOTED_NULLS false);"  # an empty table loads as empty
    done
    [[ -z "${constraints}" ]] || cat "${constraints}"
  } | duckdb_cli "${target}"
}

cmd_load() { # schema.sql [constraints.sql]
  local schema="$1" constraints="${2:-}" cache key
  : "${ACCEL_DATASET_DIR:?}"
  if [[ -f "${STATE}/loaded" && "$(cat "${STATE}/loaded")" == "${ACCEL_DATASET_DIR}" ]]; then
    return 0
  fi
  cache="$(dirname "${STATE}")/load-cache"
  key="$(load_key "${schema}" ${constraints:+"${constraints}"})"
  mkdir -p "${cache}"
  (
    flock 9
    [[ -s "${cache}/${key}.duckdb" ]] || {
      build_loaded_db "${cache}/${key}.tmp" "${schema}" "${constraints}"
      mv "${cache}/${key}.tmp" "${cache}/${key}.duckdb"
    }
  ) 9>"${cache}/${key}.lock"
  rm -f "${DB}" "${DB}.wal"
  cp --reflink=auto "${cache}/${key}.duckdb" "${DB}"
  echo "${ACCEL_DATASET_DIR}" >"${STATE}/loaded"
}

cmd_build() { # [target...]
  # configured again when an interrupted configure left only the cache, or when the dir was configured against
  # another DuckDB (CMake finds it at configure time only)
  if [[ ! -f "${BUILD}/CMakeCache.txt" || ! -f "${BUILD}/build.ninja" ||
    "$(cat "${BUILD}/duckdb_root" 2>/dev/null)" != "${DUCKDB_ROOT}" ]]; then
    ACCEL_DUCKDB_ROOT="${DUCKDB_ROOT}" cmake -S "${ROOT}" -B "${BUILD}" -G Ninja -DCMAKE_BUILD_TYPE=Release \
      -DACCEL_CODEGEN_ENGINE=duckdb ${ACCEL_CMAKE_ARGS:-}
    echo "${DUCKDB_ROOT}" >"${BUILD}/duckdb_root"
  fi
  cmake --build "${BUILD}" --target "${@:-accelerator_codegen}" -j"${ACCEL_BUILD_JOBS:-$(nproc)}"
}

cmd_sql() { # file | -
  local head tail
  head="$(mktemp)" tail="$(mktemp)"
  python3 -I "${HERE}/host/split_last.py" "${head}" "${tail}" < <(cat "${1:--}")
  duckdb_cli "${DB}" <"${head}" >/dev/null
  duckdb_cli -csv -nullvalue '' "${DB}" <"${tail}"
  rm -f "${head}" "${tail}"
}

cmd_run() { # target [args...]
  local target="$1" args=() arg
  shift
  for arg in "$@"; do args+=("${arg//\{db\}/${DB}}"); done
  [[ ! -f "${BUILD}/${target}" ]] || target="${BUILD}/${target}"
  load_env
  LD_LIBRARY_PATH="${DUCKDB_ROOT}/build/release/src:${BUILD}:${LD_LIBRARY_PATH:-}" "${target}" "${args[@]}"
}

cmd_slot() { # scenario seconds
  cmd_run test_slot_gates_duckdb "$1" "$2"
}

verb="${1:-}"
[[ $# -gt 0 ]] && shift
case "${verb}" in
  info | up | down | build | sql | run | slot | load) "cmd_${verb}" "$@" ;;
  *) echo "usage: host.sh info|up|down|load|build|sql|run|slot" >&2; exit 2 ;;
esac
