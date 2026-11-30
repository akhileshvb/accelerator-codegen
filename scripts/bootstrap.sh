#!/usr/bin/env bash
# From a fresh clone to a green `accel check`: prerequisites, the capture fork, the build, the iteration and test
# databases, the dataset directory. Idempotent: finished steps are skipped. Prints the environment to put in .env.
#
#   scripts/bootstrap.sh <benchmark> <engine> [--no-build]      (benchmark: tpch)
#
# Environment (all optional):
#   ACCEL_DATA_DIR          where databases and .tbl files go (default: <repo>/.data)
#   ACCEL_DUCKDB_ROOT       the capture fork checkout (default: ../duckdb-dbcapture; cloned and built when missing)
#   ACCEL_CAPTURE_FORK_URL  where to clone it from (default: git@github.com:akhileshvb/accelerator-codegen-duckdb)
#   ACCEL_BUILD_JOBS        parallel build jobs (default: all cores)
#   TPCH_SF                 TPC-H scale factor of the iteration database (default: 1)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BENCH="${1:-}" ENGINE="${2:-}"
BUILD=1
[[ "${3:-}" != "--no-build" ]] || BUILD=0
[[ -n "${BENCH}" && -n "${ENGINE}" && -f "${ROOT}/backends/${ENGINE}/host.sh" ]] ||
  { echo "usage: scripts/bootstrap.sh <benchmark> <engine> [--no-build]   (engines: $(ls "${ROOT}/backends" | xargs))" >&2; exit 2; }
[[ "${BENCH}" == tpch ]] || { echo "bootstrap: only tpch is supported (workloads/${BENCH} has no data generator)" >&2; exit 2; }

DATA="${ACCEL_DATA_DIR:-${ROOT}/.data}"
FORK="${ACCEL_DUCKDB_ROOT:-${ROOT}/../duckdb-dbcapture}"
FORK_URL="${ACCEL_CAPTURE_FORK_URL:-git@github.com:akhileshvb/accelerator-codegen-duckdb}"
SF="${TPCH_SF:-1}"
TBL_DIR="${DATA}/tpch_sf${SF}_tbl"
SF_DB="${DATA}/tpch_sf${SF}.duckdb"
TEST_DB="${DATA}/tpch_test.duckdb"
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

step "TPC-H SF${SF} database and .tbl files"
DUCKDB_BIN="${CLI}" DEST="${SF_DB}" SF="${SF}" "${ROOT}/scripts/setup_tpch_sf1_db.sh"
if [[ ! -f "${TBL_DIR}/.done" ]]; then
  mkdir -p "${TBL_DIR}"
  for table in region nation customer supplier part partsupp orders lineitem; do
    # dbgen's format: '|'-separated, a trailing '|' on every row
    echo "COPY (SELECT *, '' AS trailing FROM ${table}) TO '${TBL_DIR}/${table}.tbl' (DELIMITER '|', HEADER false, QUOTE '', ESCAPE '');"
  done | "${CLI}" -readonly "${SF_DB}"
  touch "${TBL_DIR}/.done"
fi
echo "ok: ${TBL_DIR}"

step "test database"
TPCH_SOURCE_DB="${SF_DB}" TPCH_TEST_DB="${TEST_DB}" SEC_EDGAR_PYTHON="${VENV}/bin/python" "${ROOT}/scripts/setup_tpch_test_db.sh" | tail -2

if [[ ${BUILD} == 1 ]]; then
  step "build for ${ENGINE}"
  state="${DATA}/build-state"
  export ACCEL_ENGINE_INSTANCE=bootstrap ACCEL_ENGINE_STATE_DIR="${state}" ACCEL_BUILD_DIR="${ROOT}/build-release" ACCEL_DUCKDB_ROOT="${FORK}"
  "${ROOT}/backends/${ENGINE}/host.sh" up
  "${ROOT}/backends/${ENGINE}/host.sh" build
  "${ROOT}/backends/${ENGINE}/host.sh" down
fi

step "done: put this in .env (then: accel check tpch_q3_aux --engine ${ENGINE})"
cat <<ENV | tee "${DATA}/env.sh"
ACCEL_DUCKDB_ROOT=${FORK}
ACCEL_TPCH_DB=${SF_DB}
ACCEL_TPCH_TEST_DB=${TEST_DB}
ACCEL_DATASET_DIR=${TBL_DIR}
ENV
