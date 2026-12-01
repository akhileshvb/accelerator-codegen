#!/usr/bin/env bash
# From a fresh clone to a green `accel check`: prerequisites, the capture fork, the build, the iteration and test
# databases, the dataset directory. Idempotent: finished steps are skipped. Prints the environment to put in .env.
#
#   scripts/bootstrap.sh <benchmark> <engine> [--no-build]      (benchmark: a directory under workloads/)
#
# The data comes from workloads/<benchmark>/workload.yaml (`data:`): the files <table>.tbl (or <table>.csv with a header,
# `format: csv`) of every table of schema.sql, in ACCEL_DATASET_DIR when that holds them, else made by the workload's
# `generator`. They are loaded in schema order with the engine's own binary (backends/duckdb/host.sh load).
#
# Environment (all optional):
#   ACCEL_DATA_DIR          where databases and .tbl files go (default: <repo>/.data)
#   ACCEL_DUCKDB_ROOT       the capture fork checkout (default: ../duckdb-dbcapture; cloned and built when missing)
#   ACCEL_CAPTURE_FORK_URL  where to clone it from (default: git@github.com:akhileshvb/accelerator-codegen-duckdb)
#   ACCEL_BUILD_JOBS        parallel build jobs (default: all cores)
#   ACCEL_DATASET_DIR       your data files (default: <ACCEL_DATA_DIR>/<benchmark>_sf<scale>_tbl, made by the generator)
#   ACCEL_SCALE             scale passed to the workload's generator (default: 1)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BENCH="${1:-}" ENGINE="${2:-}"
BUILD=1
[[ "${3:-}" != "--no-build" ]] || BUILD=0
[[ -n "${BENCH}" && -n "${ENGINE}" && -f "${ROOT}/backends/${ENGINE}/host.sh" ]] ||
  { echo "usage: scripts/bootstrap.sh <benchmark> <engine> [--no-build]   (engines: $(ls "${ROOT}/backends" | xargs))" >&2; exit 2; }
[[ -f "${ROOT}/workloads/${BENCH}/workload.yaml" ]] || { echo "bootstrap: no workloads/${BENCH}/workload.yaml" >&2; exit 2; }

DATA="${ACCEL_DATA_DIR:-${ROOT}/.data}"
FORK="${ACCEL_DUCKDB_ROOT:-${ROOT}/../duckdb-dbcapture}"
FORK_URL="${ACCEL_CAPTURE_FORK_URL:-git@github.com:akhileshvb/accelerator-codegen-duckdb}"
SF="${ACCEL_SCALE:-1}"
VENV="${ROOT}/pipeline/orchestrator/.venv"
mkdir -p "${DATA}"
FORK="$(mkdir -p "$(dirname "${FORK}")" && cd "$(dirname "${FORK}")" && pwd)/$(basename "${FORK}")"

step() { printf '\n== %s\n' "$*"; }
missing=()
need() { command -v "$1" >/dev/null 2>&1 || missing+=("$1: $2"); }

step "prerequisites"
need git "install git"
need cmake "install cmake >= 3.20"
need ninja "install ninja-build"
need make "install make (builds the capture fork)"
{ command -v g++ || command -v clang++; } >/dev/null 2>&1 || missing+=("a C++20 compiler: install g++ >= 12 or clang++ >= 15")
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || missing+=("python >= 3.11")
if [[ ${#missing[@]} -gt 0 ]]; then
  printf 'missing prerequisite - %s\n' "${missing[@]}" >&2
  exit 1
fi
info="$(ACCEL_ENGINE_INSTANCE=bootstrap ACCEL_ENGINE_STATE_DIR="${DATA}/info-state" "${ROOT}/backends/${ENGINE}/host.sh" info)"
if grep -q '"docker": true' <<<"${info}"; then
  docker info >/dev/null 2>&1 || { echo "engine ${ENGINE} runs in Docker: install it and make 'docker info' work for this user" >&2; exit 1; }
  echo "docker: ok"
fi
command -v codex >/dev/null 2>&1 && echo "codex: ok" || echo "warning: codex CLI not on PATH (needed by accel run): https://github.com/openai/codex"
[[ -n "${OPENROUTER_API_KEY:-}" ]] || grep -qs '^OPENROUTER_API_KEY=sk-' "${ROOT}/.env" || echo "warning: OPENROUTER_API_KEY is not set (needed by accel run): put it in .env"
if [[ -x "${VERUS_BIN:-${ROOT}/tools/verus/verus-x86-linux/verus}" ]]; then echo "verus: ok"; else echo "note: no Verus toolchain (only --mode verus needs it): set VERUS_BIN"; fi

step "orchestrator venv"
if ! "${VENV}/bin/accel" --help >/dev/null 2>&1; then  # absent, or broken by a system Python upgrade
  python3 -m venv --clear "${VENV}"
  "${VENV}/bin/pip" install -q -e "${ROOT}/pipeline/orchestrator[dev]"
fi
echo "accel: ${VENV}/bin/accel"

step "capture fork at ${FORK}"
if [[ ! -e "${FORK}/.git" ]]; then
  git clone --branch skeleton/db-capture "${FORK_URL}" "${FORK}" ||
    { echo "cannot clone ${FORK_URL}: it is private; get access, or clone it yourself to ${FORK} (branch skeleton/db-capture)" >&2; exit 1; }
fi
CLI="${FORK}/build/release/duckdb"
if [[ ! -x "${CLI}" ]]; then
  (cd "${FORK}" && GEN=ninja CORE_EXTENSIONS=tpch make release)
fi
echo "ok: ${CLI}"

# what workload.yaml says about the data: shell assignments from its `datasets:` and `data:`
eval "$("${VENV}/bin/python" - "${ROOT}/workloads/${BENCH}/workload.yaml" "${BENCH}" <<'PY'
import shlex, sys, yaml
spec = yaml.safe_load(open(sys.argv[1])); bench = sys.argv[2].upper()
envs = {"iteration": f"ACCEL_{bench}_DB", "test": f"ACCEL_{bench}_TEST_DB", **(spec.get("datasets") or {})}
data = spec.get("data") or {}
for name, value in (("DB_ENV", envs["iteration"]), ("TEST_ENV", envs["test"]), ("DATA_FORMAT", data.get("format", "tbl")),
                    ("GENERATOR", data.get("generator", ""))):
    print(f"{name}={shlex.quote(str(value))}")
PY
)"
SF_DB="${DATA}/${BENCH}_sf${SF}.duckdb"
TEST_DB="${DATA}/${BENCH}_test.duckdb"
TBL_DIR="${ACCEL_DATASET_DIR:-${DATA}/${BENCH}_sf${SF}_tbl}"
export DUCKDB_BIN="${CLI}"

step "${BENCH} data files (${DATA_FORMAT}) in ${TBL_DIR}"
tables="$(grep -oiE 'create table +[a-z_0-9]+' "${ROOT}/workloads/${BENCH}/schema.sql" | awk '{print $3}')"
if [[ ! -f "${TBL_DIR}/.done" ]]; then
  if [[ -n "${GENERATOR}" && -z "${ACCEL_DATASET_DIR:-}" ]]; then
    gen="${GENERATOR//\{dir\}/${TBL_DIR}}"
    (cd "${ROOT}" && eval "${gen//\{scale\}/${SF}}")
  fi
  for table in ${tables}; do
    if [[ "${DATA_FORMAT}" == csv && -f "${TBL_DIR}/${table}.csv" && ! -f "${TBL_DIR}/${table}.tbl" ]]; then
      echo "COPY (SELECT *, '' AS trailing FROM read_csv('${TBL_DIR}/${table}.csv', header=true, all_varchar=true)) TO '${TBL_DIR}/${table}.tbl' (DELIMITER '|', HEADER false, QUOTE '', ESCAPE '');" | "${CLI}"
    fi
    [[ -f "${TBL_DIR}/${table}.tbl" ]] || { echo "missing ${TBL_DIR}/${table}.tbl: put one file per table of workloads/${BENCH}/schema.sql there (ACCEL_DATASET_DIR), or give the workload a data.generator" >&2; exit 1; }
  done
  [[ -n "${ACCEL_DATASET_DIR:-}" ]] || touch "${TBL_DIR}/.done"
fi
echo "ok: ${TBL_DIR}"

step "${BENCH} iteration database ${SF_DB}"
if [[ ! -f "${SF_DB}" ]]; then
  load_state="${DATA}/load-state-${BENCH}"
  rm -rf "${load_state}"
  constraints=""
  [[ ! -f "${ROOT}/workloads/${BENCH}/schema_constraints.sql" ]] || constraints="${ROOT}/workloads/${BENCH}/schema_constraints.sql"
  (
    export ACCEL_ENGINE_INSTANCE=bootstrap-load ACCEL_ENGINE_STATE_DIR="${load_state}" ACCEL_DUCKDB_ROOT="${FORK}" ACCEL_DATASET_DIR="${TBL_DIR}"
    "${ROOT}/backends/duckdb/host.sh" up
    "${ROOT}/backends/duckdb/host.sh" load "${ROOT}/workloads/${BENCH}/schema.sql" ${constraints:+"${constraints}"}
    cp "${load_state}/engine.duckdb" "${SF_DB}.tmp" && mv "${SF_DB}.tmp" "${SF_DB}"
    "${ROOT}/backends/duckdb/host.sh" down
  )
fi
echo "ok: ${SF_DB}"

step "test database"
if [[ ! -f "${TEST_DB}" ]]; then
  "${VENV}/bin/python" "${ROOT}/scripts/make_test_db.py" "${BENCH}" "${TEST_DB}" --source "${SF_DB}"
fi
echo "ok: ${TEST_DB}"

if [[ ${BUILD} == 1 ]]; then
  step "build for ${ENGINE}"
  state="${DATA}/build-state"
  export ACCEL_ENGINE_INSTANCE=bootstrap ACCEL_ENGINE_STATE_DIR="${state}" ACCEL_BUILD_DIR="${ROOT}/build-release" ACCEL_DUCKDB_ROOT="${FORK}"
  "${ROOT}/backends/${ENGINE}/host.sh" up
  "${ROOT}/backends/${ENGINE}/host.sh" build
  "${ROOT}/backends/${ENGINE}/host.sh" down
fi

step "done: put this in .env (then: accel check ${BENCH}_q<N>_aux --engine ${ENGINE})"
cat <<ENV | tee "${DATA}/env.sh"
ACCEL_DUCKDB_ROOT=${FORK}
${DB_ENV}=${SF_DB}
${TEST_ENV}=${TEST_DB}
ACCEL_DATASET_DIR=${TBL_DIR}
ENV
