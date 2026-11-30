"""Accelerator codegen agent pipeline orchestrator."""

import re
import sys
from importlib import metadata

__version__ = "0.1.0"

try:
    _requirements = metadata.requires("accel-pipeline") or []
except metadata.PackageNotFoundError:  # run from a source tree that is not installed: nothing to check against
    _requirements = []
_missing = []
for _requirement in _requirements:
    _name = re.split(r"[<>=!~;\[ ]", _requirement)[0]
    if "extra ==" not in _requirement:
        try:
            metadata.version(_name)
        except metadata.PackageNotFoundError:
            _missing.append(_name)
if _missing:
    raise SystemExit(f"accel: Python packages missing in {sys.prefix} ({', '.join(_missing)}): run "
                     '`pip install -e "pipeline/orchestrator[dev]"` in this environment (scripts/bootstrap.sh does it in a fresh venv)')
