#!/usr/bin/env python3
"""The substitution parameters of a workload's queries, drawn from the domains declared in workloads/<bench>/workload.yaml
(the one sampler: pipeline/orchestrator/accel_pipeline/params.py).

    python3 eval/harness/gen_params.py <bench> [sets=8] [seed=1] [--sf SCALE_FACTOR] [--query N ...]

prints {"seed", "queries": {"<N>": {"sets": [{"params": {name: value}, "args": "<SQL literals in $n order>"}]}}}.
`args` is the one argument list every engine, accelerator and Verus kit takes. A seed gives the same sets everywhere.

    python3 eval/harness/gen_params.py <bench> --reference N

prints query N's template at its reference binding (declared defaults, the other parameters drawn once).
"""
import argparse
import importlib.util
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("workload_params", ROOT / "pipeline/orchestrator/accel_pipeline/params.py")
params = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(params)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bench")
    ap.add_argument("sets", nargs="?", type=int, default=8)
    ap.add_argument("seed", nargs="?", default="1")
    ap.add_argument("--sf", type=float, help="the data's scale factor (the workload's variables: sf)")
    ap.add_argument("--query", type=int, nargs="*", help="only these queries")
    ap.add_argument("--reference", type=int, metavar="N", help="print query N at its reference binding")
    args = ap.parse_args()
    workload = yaml.safe_load((ROOT / "workloads" / args.bench / "workload.yaml").read_text(encoding="utf-8"))
    if args.reference is not None:
        entry = workload["queries"][args.reference]
        sampler = params.Sampler(entry.get("parameters") or [], workload.get("domains"), workload.get("variables"))
        template = (ROOT / "workloads" / args.bench / "queries" / f"q{args.reference}.sql").read_text(encoding="utf-8")
        sys.stdout.write(params.reference_sql(template, sampler))
        return
    seed = int(args.seed) if args.seed.lstrip("-").isdigit() else args.seed
    doc = params.draw_document(workload, args.sets, seed, {"sf": args.sf} if args.sf else None, args.query)
    json.dump(doc, sys.stdout, indent=1)
    print()


main()
