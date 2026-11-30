"""The recorded agents of the Verus smoke test: a replay directory (ACCEL_VERUS_REPLAY) made from a reference kit.

The kit's own files (tests, host glue, kernel, inputs) are what each agent step would have written; the
pipeline's gates then judge them like any agent's work. Nothing here calls a model."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

VERDICT_OK = {"verdict": "ok", "issues": []}
# one attempt that claims nothing left to try, so the optimization loop spends its attempts and stops by patience
OPTIMIZATION_REPORT = {"target": "replay", "axis": "both", "structural_considered": True, "summary": "replayed"}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_replay(source: Path, rev: str, benchmark: str, query: int, dest: Path) -> Path:
    """`dest/<agent step>/files/...` from the reference kit of `benchmark` q`query` at `rev` of `source`."""
    reference = dest / "reference"
    reference.mkdir(parents=True)
    paths = [f"accelerators/{benchmark}/q{query}", f"workloads/{benchmark}/q{query}.inputs"]
    archive = subprocess.Popen(["git", "-C", str(source), "archive", rev, *paths], stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(reference)], stdin=archive.stdout, check=True)
    if archive.wait():
        raise RuntimeError(f"git archive {rev} {paths} failed")
    kit = reference / f"accelerators/{benchmark}/q{query}/verus_kit" / f"{benchmark}_q{query}_vgen"
    steps = {
        "verus_analysis": [(reference / f"workloads/{benchmark}/q{query}.inputs", "inputs/q.inputs")],
        "verus_tests": [(reference / f"accelerators/{benchmark}/q{query}/tests/workload", "tests")],
        "verus_glue": [(kit / "glue.cpp", "glue/glue.cpp")],
        "verus_kernel": [(kit / "crate/src", "crate/src")],
    }
    for step, copies in steps.items():
        for src, rel in copies:
            target = dest / step / "files" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, target, ignore=shutil.ignore_patterns("gen_*"))
            else:
                shutil.copy2(src, target)
    shutil.copytree(dest / "verus_kernel", dest / "verus_kernel_proofs")
    for step, name, verdict in (("verus_spec_audit", "spec_audit", VERDICT_OK), ("verus_critic", "critique", {"verdict": "accept"}),
                                ("verus_obligations_audit", "obligations_audit", VERDICT_OK), ("verus_glue_audit", "glue_audit", VERDICT_OK)):
        _write(dest / step / "files/analysis" / f"{name}.json", json.dumps(verdict))
    _write(dest / "verus_analysis/files/analysis/analysis.json", json.dumps({"replayed": True}))
    _write(dest / "verus_opt_worker/final.txt", "```json\n" + json.dumps(OPTIMIZATION_REPORT) + "\n```\n")
    _write(dest / "verus_audit/files/analysis/audit_summary.md", "replayed audit\n")
    shutil.rmtree(reference)
    return dest
