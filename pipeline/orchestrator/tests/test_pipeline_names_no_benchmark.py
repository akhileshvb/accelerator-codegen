"""Kept pipeline code names no benchmark: what a benchmark is comes from workloads/<bench>/workload.yaml."""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PIPELINE = REPO / "pipeline"
BENCHMARKS = sorted(p.name for p in (REPO / "workloads").iterdir() if p.is_dir())
BANNED = re.compile(rf"tpc-?h|lineitem|\b(?:{'|'.join(map(re.escape, BENCHMARKS))})(?:_q\d+|\b)", re.I)
# named workload files (config/workloads/) are workload facts; the catalog's examples point at real accelerators
EXEMPT = ("config/workloads/", "catalog/aux_transformations.yaml", "orchestrator/tests/", "gates/tests/", "orchestrator/accel_pipeline.egg-info/")


def scoped() -> list[Path]:
    code = [*(PIPELINE / "orchestrator" / "accel_pipeline").rglob("*.py"), *(PIPELINE / "gates").glob("*.py"),
            *(PIPELINE / "gates").glob("*.sh"), *(PIPELINE / "config").glob("*.yaml")]
    return [p for p in sorted(code) if not any(e in str(p.relative_to(PIPELINE)) for e in EXEMPT)]


def test_the_benchmark_names_are_the_workload_directories() -> None:
    assert {"tpch", "kestrel", "sec_edgar"} <= set(BENCHMARKS)


def test_pipeline_code_and_policy_name_no_benchmark() -> None:
    hits = [f"{p.relative_to(PIPELINE)}:{n}: {m.group(0)}" for p in scoped()
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) for m in BANNED.finditer(line)]
    assert not hits, "\n".join(hits)
