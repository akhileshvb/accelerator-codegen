"""The run's closing summary: speedups, proof statistics, time per stage, cost.

Built from what the run left (the audit report, the proof progress log, the state), so a stopped run
summarizes what it got to."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from accel_pipeline.runlog import usage_table
from accel_pipeline.verus import watch
from accel_pipeline.verus.context import VerusContext


def _speedups(bench: dict[str, Any] | None) -> str:
    if not bench or not bench.get("read_speedup"):
        return "not measured"
    mixes = ", ".join(f"{m['write_fraction']:.0%} writes {m['speedup']:.2f}x" for m in bench.get("mixes") or [])
    return f"reads {float(bench['read_speedup']):.2f}x" + (f"; {mixes}" if mixes else "")


def _json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _proofs(ctx: VerusContext, proof: dict[str, int]) -> list[str]:
    records = watch._records(ctx)
    runs = [r for r in records if r["kind"] == "verify"]
    last = runs[-1] if runs else None
    lines = []
    if last:
        lines.append(f"- last verification: {last['verified']} verified, {max(last['errors'], 0)} errors; "
                     f"{len(runs)} whole-crate verifications, {sum(r.get('seconds', 0.0) for r in runs):.0f} s of Verus in all "
                     f"(last {last.get('seconds', 0.0):.0f} s)")
    lines.append(f"- fix rounds {proof.get('fix_rounds', 0)}, advisor consults {proof.get('advisor_consults', 0)}, "
                 f"turns ended by the watchdog {proof.get('stall_escalations', 0)}")
    lines.append(f"- proof library: {proof.get('published_lines', 0)} lines published")
    return lines


def _seconds(s: float) -> str:
    return f"{int(s // 60)}m{int(s % 60):02d}s"


def build(ctx: VerusContext, state: Any, wall: float, since: float) -> str:
    audit = _json(ctx.art / "audit_report.json")
    opt = state.opt or {}
    history = opt.get("history") or []
    accepted = [h for h in history if h.get("outcome") == "accepted"]
    out = [f"# {ctx.workload_name} q{ctx.query}: Verus accelerator run", "",
           f"Verdict: {audit.get('verdict', 'no audit')}; wall {_seconds(wall)}", "", "## Speedup over the plain query", "",
           f"- final (audit, fresh parameter draw): {_speedups(audit.get('bench_verus'))}",
           f"- before optimization: {_speedups(opt.get('baseline_bench'))}",
           f"- optimization: {len(history)} attempts, {len(accepted)} accepted"
           + (f"; stopped: {opt['stopped']}" if opt.get("stopped") else ""), "", "## Proofs", "", *_proofs(ctx, state.proof), "",
           "## Time per stage", ""]
    out += [f"- {name}: {_seconds(sec)}" for name, sec in state.stage_seconds.items()]
    if table := usage_table(ctx.root, ctx.query, {"benchmark_name": ctx.benchmark, "engine_name": ctx.engine}, since):
        out += ["", "## Agent usage and cost (estimated from per-token prices)", "", "```", table, "```"]
    return "\n".join(out) + "\n"
