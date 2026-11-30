#!/usr/bin/env bash
# Install the Verus toolchain the kits are verified with: the pinned release unpacked under tools/verus/
# (where VERUS_BIN defaults to) and the Rust toolchain it names, through rustup (https://rustup.rs).
#
#   scripts/install_verus.sh [dest]      dest default: <repo>/tools/verus
#
# Verus binary afterwards: <dest>/verus-x86-linux/verus (export VERUS_BIN to use another install).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RELEASE="0.2026.09.27.3cf1832"   # the release every kit in this repository is verified with
DEST="${1:-${ROOT}/tools/verus}"
BIN="${DEST}/verus-x86-linux/verus"

command -v rustup >/dev/null || { echo "rustup is not installed: https://rustup.rs" >&2; exit 1; }
command -v curl >/dev/null && command -v unzip >/dev/null || { echo "curl and unzip are needed" >&2; exit 1; }
if [[ ! -x "${BIN}" ]]; then
  mkdir -p "${DEST}"
  zip="$(mktemp -d)/verus.zip"
  curl -fL --retry 3 -o "${zip}" "https://github.com/verus-lang/verus/releases/download/release/${RELEASE}/verus-${RELEASE}-x86-linux.zip"
  unzip -q "${zip}" -d "${DEST}"
  rm -rf "$(dirname "${zip}")"
fi
toolchain="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['verus']['toolchain'].split()[0])" "${DEST}/verus-x86-linux/version.json")"
rustup toolchain install "${toolchain}" --profile minimal
"${BIN}" --version
echo "installed: export VERUS_BIN=${BIN}"
