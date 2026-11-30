#!/usr/bin/env bash
# Runs inside the instance container: build the extension (+ requested targets) and
# install it into the server's libdir. Mounts: /accel-src (repo), /accel-build (ACCEL_BUILD_DIR). Env: ACCEL_PG_TARGETS,
# ACCEL_BUILD_JOBS, ACCEL_CMAKE_ARGS, ACCEL_VERUS_LIB_DIR (the Verus kit libraries, relative to the repo), ACCEL_HOST_UID/GID (owner of
# /accel-build), ACCEL_CMAKE_EXTRA (more cmake options).
set -euo pipefail

JOBS="${ACCEL_BUILD_JOBS:-$(nproc)}"
PG_LIB=/usr/lib/postgresql/17/lib
TARGETS="${ACCEL_PG_TARGETS//[;,]/ }"

PG_CONFIG="$(command -v pg_config)"
mkdir -p /accel-build/accel
cd /accel-build/accel
rm -f CMakeCache.txt
cmake /accel-src ${ACCEL_CMAKE_ARGS:--G Ninja -DCMAKE_BUILD_TYPE=Release -DACCELERATOR_CODEGEN_BUILD_POSTGRES=ON -DACCEL_CODEGEN_ENGINE=postgres} \
  -DACCEL_CALIBRATE_AT_BUILD=OFF \
  ${ACCEL_VERUS_LIB_DIR:+-DACCEL_VERUS_LIB_DIR=/accel-src/${ACCEL_VERUS_LIB_DIR}} \
  -DPG_CONFIG="${PG_CONFIG}" \
  -DACCEL_PG_BINDIR="$(pg_config --bindir)" \
  ${ACCEL_CMAKE_EXTRA:-}

ninja accelerator_codegen accelerator_codegen_pg -j"${JOBS}"

for target in ${TARGETS}; do
  ninja -t query "${target}" >/dev/null 2>&1 || { echo "required ninja target missing: ${target}" >&2; exit 1; }
  ninja "${target}" -j"${JOBS}"
done

cp -f accelerator_codegen_pg.so libaccelerator_codegen.so "${PG_LIB}/"
# Test-only modules, when a requested target depends on them.
for module in accelerator_codegen_pg_writer_test accelerator_codegen_pg_scan_test; do
  for target in ${TARGETS}; do
    if ninja -t query "${target}" | grep -q "${module}\.so"; then
      ninja "${module}" -j"${JOBS}"
      cp -f "${module}.so" "${PG_LIB}/"
      patchelf --set-rpath "${PG_LIB}" "${PG_LIB}/${module}.so"
      break
    fi
  done
done
patchelf --set-rpath "${PG_LIB}" "${PG_LIB}/accelerator_codegen_pg.so" "${PG_LIB}/libaccelerator_codegen.so"
ldconfig
chown -R "${ACCEL_HOST_UID}:${ACCEL_HOST_GID}" /accel-build
echo "installed accelerator_codegen_pg.so into ${PG_LIB}"
