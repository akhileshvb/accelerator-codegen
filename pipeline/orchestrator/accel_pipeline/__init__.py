"""Accelerator codegen agent pipeline orchestrator."""

import importlib.util
import sys

__version__ = "0.1.0"

_missing = [pkg for pkg in ("yaml", "jsonschema", "sqlglot", "duckdb", "mcp") if importlib.util.find_spec(pkg) is None]
if _missing:
    raise SystemExit(f"accel: Python packages missing ({', '.join(_missing)}) in {sys.prefix}: "
                     'run `pip install -e "pipeline/orchestrator[dev]"` in this environment (scripts/bootstrap.sh does it in a fresh venv)')
