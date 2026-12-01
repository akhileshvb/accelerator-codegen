"""What a measured accelerator is held to, and what its worst point is.

The points are a bench sweep's rows by write frequency (`aux_bench_summary.json`, `by_write_frequency_pct`): the
read-only point and the write-mix points, each with its speedup over the engine's SQL and the share of its reads the
accelerator served. A read that falls back to the SQL is no speedup, so a hit rate that collapses under writes means
the maintenance of some table does not keep the state valid; the per-transaction maintenance actions of the
differential say which table.
"""
from __future__ import annotations

import collections
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from accel_pipeline.config import PerformanceConfig

REBUILD = "rebuild"  # a maintenance action whose name says the state is rebuilt, not updated (RebuildPartition, RebuildAll)

Points = Mapping[str, Mapping[str, Any]]


def _freq(point: Mapping[str, Any]) -> int:
    return int(point.get("write_frequency_pct") or 0)


def read_only_points(points: Points) -> list[Mapping[str, Any]]:
    return [p for p in points.values() if _freq(p) == 0]


def write_points(points: Points) -> list[Mapping[str, Any]]:
    return sorted((p for p in points.values() if _freq(p) > 0), key=_freq)


def read_requirement(analysis: Mapping[str, Any], cfg: PerformanceConfig) -> tuple[float, float]:
    """(the read speedup the measurement must reach, the analysis's own typical estimate or 0): the share of the
    estimate in the analysis's units (`state_design.read_work_ratio.typical`), within the configured bounds."""
    ratio = ((analysis.get("correctness_facts") or {}).get("state_design") or {}).get("read_work_ratio") or {}
    typical = float(ratio.get("typical") or 0.0)
    return max(cfg.min_read_speedup, min(cfg.read_share * typical, cfg.read_floor_cap)), typical


def table_actions(reports: list[dict], profiles: Mapping[str, tuple[str, tuple[str, ...]]]) -> dict[str, dict[str, int]]:
    """{table: {maintenance action: transactions}} over the suite transactions of the differential's report (the first
    of `reports`, the N-thread run); an action the engine does not report counts as "unreported"."""
    out: dict[str, collections.Counter] = {}
    for cost in (reports[0].get("write_costs") or []) if reports else []:
        for table in profiles.get(cost["txn"], ("", ()))[1]:
            out.setdefault(table, collections.Counter())[cost.get("action") or "unreported"] += 1
    return {table: dict(counts) for table, counts in out.items()}


def answer_tables(reports: list[dict], profiles: Mapping[str, tuple[str, tuple[str, ...]]]) -> list[str]:
    """The tables written by the suite transactions that change the query's answer (the report's `txn_effects`): the writes
    the accelerator has to maintain, for an engine whose differential does not report the action each one took."""
    changing = {e["txn"] for e in (reports[0].get("txn_effects") or []) if e.get("changes_answers_of")} if reports else set()
    return sorted({t for txn in changing for t in profiles.get(txn, ("", ()))[1]})


def actions_line(actions: Mapping[str, Mapping[str, int]]) -> str:
    """The per-table action counts as one line ("" when the differential reported none)."""
    return "; ".join(f"{table}: " + ", ".join(f"{name} {n}" for name, n in sorted(counts.items()))
                     for table, counts in sorted(actions.items()))


def rebuilding_tables(actions: Mapping[str, Mapping[str, int]]) -> list[str]:
    return sorted(t for t, counts in actions.items() if any(REBUILD in name.lower() for name in counts))


def _named(tables: list[str], actions: Mapping[str, Mapping[str, int]], coverage: list[dict[str, Any]],
           written: list[str]) -> str:
    delta = {str(c.get("table", "")).lower() for c in coverage if c.get("behavior") == "supported_delta"}
    if tables:
        chosen = [t for t in tables if t.lower() in delta]
        return (f"Writes to {', '.join(tables)} are maintained by a rebuild (maintenance actions per table: "
                f"{actions_line(actions)})"
                + (f", although the analysis's mutation_coverage maintains {', '.join(chosen)} as supported_delta" if chosen else "")
                + ": give those writes their ApplyDelta / partition-local path.")
    if actions:
        return (f"The differential reports no rebuilding action (per table: {actions_line(actions)}): the fallbacks come from "
                "a state that is invalidated or declined without a rebuild action; check the maintenance request each write makes.")
    return ("This engine's differential does not report the maintenance action of each write. The writes that change the query's answer, "
            f"which the state must absorb incrementally, are to: {', '.join(written) or 'the dependent tables'}. Check, for each, the "
            "maintenance request its write makes (an incremental delta or partition-local update, not a rebuild or an invalidation) "
            "and measure with run_profile on the write path.")


def read_defect(points: Points, analysis: Mapping[str, Any], cfg: PerformanceConfig) -> str:
    """The read path's defect ("" when the read-only speedup reaches what the analysis's units predict)."""
    reads = [float(p.get("query_only_speedup") or 0.0) for p in read_only_points(points)]
    if not reads:
        return ""
    measured = min(reads)
    required, typical = read_requirement(analysis, cfg)
    if measured >= required:
        return ""
    why = (f"the analysis's own units predict ~{typical:g}x over the SQL at the target scale (read_work_ratio.typical), "
           f"of which at least {required:g}x is expected here" if typical else f"at least {required:g}x is expected")
    return (f"read path: reads are {measured:.1f}x faster than the engine's SQL, but {why}. The read does more work than "
            "the design says (it visits or scans more state than the selected design's read path): compare the visited-state "
            "counters with the analysis's units and use run_profile on the read path. Fix the read path.")


def write_defects(points: Points, analysis: Mapping[str, Any], cfg: PerformanceConfig, actions: Mapping[str, Mapping[str, int]],
                  *, speedups: bool = True, written: Sequence[str] = ()) -> list[str]:
    """The write path's defects (the first is the summary; empty when the hit rate holds and every mix point beats the SQL):
    a write point that serves fewer of its reads from the state than the read-only point, naming the tables whose
    writes rebuild, and, when `speedups`, a write-mix workload slower than the engine's SQL."""
    hits = [float(p.get("accel_hit_rate") or 0.0) for p in read_only_points(points)]
    base = min(hits) if hits else 1.0
    lines = []
    for p in write_points(points):
        hit, speedup = float(p.get("accel_hit_rate") or 0.0), float(p.get("workload_speedup") or 0.0)
        if hit < base * (1 - cfg.hit_drop):
            lines.append(f"{_freq(p)}% writes: {hit:.0%} of the reads hit the accelerator (read-only {base:.0%}), the rest fell "
                         f"back to the SQL; workload {speedup:.2f}x")
        elif speedups and 0 < speedup < cfg.min_workload_speedup:
            lines.append(f"{_freq(p)}% writes: the workload is {speedup:.2f}x of the engine's SQL (below {cfg.min_workload_speedup:g}x)")
    if not lines:
        return []
    cause = _named(rebuilding_tables(actions), actions, list((analysis.get("correctness_facts") or {}).get("mutation_coverage") or []),
                   list(written))
    return [f"write path: {lines[0]}", *lines[1:], cause, "Fix the write path (maintenance), not the read path."]


def weakest_axis(points: Points) -> tuple[str, float]:
    """(axis, speedup) of the worst of: the worst write-mix point (its workload speedup, scaled by the share of reads
    that hit), the read-only cold start, and the read-only read."""
    axes: dict[str, float] = {}
    if writes := write_points(points):
        axes["write mix"] = min(float(p.get("workload_speedup") or 0.0) * min(1.0, float(p.get("accel_hit_rate") or 0.0) or 1.0)
                                for p in writes)
    if reads := read_only_points(points):
        axes["cold start"] = min(float(p.get("cold_start_workload_speedup") or 0.0) for p in reads)
        axes["read"] = min(float(p.get("query_only_speedup") or 0.0) for p in reads)
    axes = {k: v for k, v in axes.items() if v > 0}
    return min(axes.items(), key=lambda kv: kv[1]) if axes else ("", 0.0)


def point_lines(points: Points) -> list[str]:
    """One line per point: speedup over the SQL, workload speedup, hit rate."""
    out = []
    for p in sorted(points.values(), key=_freq):
        read = f"reads {float(p.get('query_only_speedup') or 0):.1f}x, " if _freq(p) == 0 else ""
        cold = f", cold start {float(p.get('cold_start_workload_speedup') or 0):.1f}x" if _freq(p) == 0 else ""
        out.append(f"{_freq(p)}% writes: {read}workload {float(p.get('workload_speedup') or 0):.1f}x, "
                   f"{float(p.get('accel_hit_rate') or 0):.0%} of reads served by the accelerator{cold}")
    return out


def load_summary(art: Path) -> dict[str, Any]:
    """The last sweep's summary (aux_bench_summary.json); empty before the first."""
    try:
        return json.loads((art / "aux_bench_summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _read_axes(points: Points, best: bool) -> dict[str, float]:
    """The read-only point's axes that are comparable across sweeps (the write shares are drawn anew each time)."""
    pick = max if best else min
    return {name: pick((float(p.get(key) or 0.0) for p in read_only_points(points)), default=0.0)
            for name, key in (("reads", "query_only_speedup"), ("cold start", "cold_start_workload_speedup"))}


def axis_regressions(points: Points, best: Points, cfg: PerformanceConfig) -> list[str]:
    """The read-only axes (reads, cold start) on which `points` fall below `regression_share` of `best`'s."""
    now, before = _read_axes(points, False), _read_axes(best, True)
    return [f"{axis} {now[axis]:.1f}x against {before[axis]:.1f}x" for axis in now
            if before[axis] > 0 and now[axis] < cfg.regression_share * before[axis]]


def regression_defect(points: Points, best: Points, cfg: PerformanceConfig) -> str:
    """The audited version measuring well below the best version of the optimization stage on the read-only point ("" when
    it does not). Only that point is comparable across sweeps: the write shares are drawn anew, and a workload at a low share
    is noise; a write path that regressed shows as a hit rate that falls or a mix below the SQL."""
    if slow := axis_regressions(points, best, cfg):
        return ("late regression: the audited version measures below the best version of the optimization stage ("
                + "; ".join(slow) + "; saved in best_kernel_snapshot): find what regressed it, or restore that version")
    return ""

_AXIS_PATH = {
    "write mix": "the maintenance path: which table's writes make reads fall back (the hit rate at the write points) or cost more than they touch",
    "cold start": "the state build: its streaming pass, partitioned build and merge",
    "read": "the read path: the state a read visits and the instructions it spends per unit",
}


def attempt_focus(points: Points, attempt: int, cfg: PerformanceConfig) -> str:
    """Where an optimization attempt aims: the weakest point first (the worst write-mix point, then the cold start, then
    the reads), with structural moves in the first attempts of an iteration and fine tuning once they are spent."""
    axis, value = weakest_axis(points)
    if not axis:
        return ""
    moves = ("a structural move (a different state organization, partitioning, maintenance strategy or read path); tuning "
             "a loop comes after the structure is right" if attempt <= cfg.structural_attempts
             else "the move that the profile says pays most: a structural change while the profile shows the state is the problem, "
                  "fine tuning (SIMD, layout, prefetch) once the structure is right")
    return (f"Aim at the weakest point first: **{axis}** ({value:.1f}x over the engine's SQL), then the next weakest. Its path is "
            f"{_AXIS_PATH[axis]}. This attempt: {moves}. The points: " + "; ".join(point_lines(points)) + ".")
