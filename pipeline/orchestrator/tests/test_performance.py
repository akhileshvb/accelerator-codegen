"""The performance bar: what a sweep must show, which path a defect names, and which axis is weakest."""

from __future__ import annotations

import json

from accel_pipeline import gates
from accel_pipeline.config import PerformanceConfig, gates_dir_for_query, query_artifacts_dir
from accel_pipeline.performance import (
    actions_line, answer_tables, read_defect, read_requirement, regression_defect, table_actions, weakest_axis, write_defects)
from conftest import WORKLOAD

CFG = PerformanceConfig()
ANALYSIS = {"correctness_facts": {
    "state_design": {"read_work_ratio": {"typical": 8000, "worst": 6000}},
    "mutation_coverage": [{"table": "lineitem", "mutation": m, "behavior": "supported_delta"} for m in ("insert", "update", "delete")]}}


def point(freq, *, read=100.0, workload=50.0, hit=1.0, cold=20.0):
    return {"write_frequency_pct": freq, "query_only_speedup": read, "workload_speedup": workload, "accel_hit_rate": hit,
            "cold_start_workload_speedup": cold}


def sweep(*points):
    return {str(p["write_frequency_pct"]): p for p in points}


REBUILDING = {"lineitem": {"RebuildAll": 3, "ApplyDelta": 1}, "orders": {"ApplyDelta": 4}}


def test_the_read_must_reach_a_share_of_what_the_analysis_predicts_within_bounds():
    assert read_requirement(ANALYSIS, CFG) == (25.0, 8000.0)  # 10% of 8000, capped
    small = {"correctness_facts": {"state_design": {"read_work_ratio": {"typical": 100}}}}
    assert read_requirement(small, CFG) == (10.0, 100.0)
    assert read_requirement({}, CFG) == (2.0, 0.0)  # no estimate: only the always-on floor


def test_a_read_far_below_the_analysis_names_the_read_path():
    defect = read_defect(sweep(point(0, read=2.0)), ANALYSIS, CFG)
    assert defect.startswith("read path: reads are 2.0x faster") and "8000x" in defect and "Fix the read path" in defect
    assert read_defect(sweep(point(0, read=300.0)), ANALYSIS, CFG) == ""


def test_a_hit_rate_that_collapses_under_writes_names_the_path_and_the_rebuilding_table():
    points = sweep(point(0), point(3, hit=0.32, workload=0.86), point(22, hit=0.04, workload=0.7))
    first, *rest, fix = write_defects(points, ANALYSIS, CFG, REBUILDING)
    assert first.startswith("write path: 3% writes: 32% of the reads hit the accelerator (read-only 100%)")
    assert any(line.startswith("22% writes: 4%") for line in rest)
    assert any("Writes to lineitem are maintained by a rebuild" in line and "supported_delta" in line for line in rest)
    assert "orders" not in " ".join(rest).split("Writes to ")[1].split(" are")[0] and fix.startswith("Fix the write path")


def test_a_write_mix_slower_than_the_sql_fails_even_when_every_read_hits():
    points = sweep(point(0), point(10, hit=1.0, workload=0.8))
    assert write_defects(points, ANALYSIS, CFG, {})[0].startswith("write path: 10% writes: the workload is 0.80x")
    assert write_defects(points, ANALYSIS, CFG, {}, speedups=False) == []  # quick_check judges the hit rate only


def test_a_sweep_that_keeps_its_hits_and_beats_the_sql_has_no_defect():
    points = sweep(point(0), point(5, hit=0.97, workload=40.0), point(30, hit=0.9, workload=12.0))
    assert write_defects(points, ANALYSIS, CFG, REBUILDING) == []


def test_without_a_rebuilding_action_the_defect_says_what_the_differential_did_report():
    points = sweep(point(0), point(5, hit=0.1))
    text = " ".join(write_defects(points, ANALYSIS, CFG, {"orders": {"ApplyDelta": 2}}))
    assert "reports no rebuilding action (per table: orders: ApplyDelta 2)" in text


def test_the_weakest_axis_is_the_worst_write_mix_the_cold_start_or_the_read():
    assert weakest_axis(sweep(point(0, read=300, cold=80), point(10, workload=0.7))) == ("write mix", 0.7)
    assert weakest_axis(sweep(point(0, read=300, cold=15), point(10, workload=60))) == ("cold start", 15)
    assert weakest_axis(sweep(point(0, read=40, cold=90), point(10, workload=60))) == ("read", 40)
    assert weakest_axis(sweep(point(0, read=300), point(10, workload=100, hit=0.1)))[0] == "write mix"  # hits count


def test_actions_are_counted_per_table_from_the_differential_report():
    profiles = {"t1": ("point", ("lineitem",)), "t2": ("bulk", ("lineitem", "orders"))}
    report = {"write_costs": [{"txn": "t1", "action": "ApplyDelta"}, {"txn": "t2", "action": "RebuildAll"}, {"txn": "t2"}]}
    actions = table_actions([report], profiles)
    assert actions == {"lineitem": {"ApplyDelta": 1, "RebuildAll": 1, "unreported": 1}, "orders": {"RebuildAll": 1, "unreported": 1}}
    assert actions_line(actions) == "lineitem: ApplyDelta 1, RebuildAll 1, unreported 1; orders: RebuildAll 1, unreported 1"


def _sweep_summary(config, points):
    art = query_artifacts_dir(config.repo_root, 6, workload=WORKLOAD)
    art.mkdir(parents=True, exist_ok=True)
    (art / "analysis.json").write_text(json.dumps(ANALYSIS))
    (art / "aux_bench_summary.json").write_text(json.dumps({"by_write_frequency_pct": points}))
    gates_dir_for_query(art).mkdir(parents=True, exist_ok=True)


def test_the_exit_check_fails_a_passing_sweep_that_is_too_slow_and_only_for_implementation_and_audit(config):
    _sweep_summary(config, sweep(point(0, read=2.0), point(3, hit=0.3, workload=0.8)))
    failure = gates.performance_failure(config, WORKLOAD, 6, change_kind="implementation")
    assert failure.kind == "code" and failure.owner == "query" and failure.source == "performance"
    assert "read path: reads are 2.0x" in failure.summary and "write path: 3% writes" in failure.diagnosis[0]
    assert "3% writes: reads" not in failure.evidence and "0% writes: reads 2.0x" in failure.evidence
    assert gates.performance_failure(config, WORKLOAD, 6, change_kind="optimization") is None


def test_the_exit_check_passes_a_fast_sweep_and_a_run_without_a_summary(config):
    assert gates.performance_failure(config, WORKLOAD, 6, change_kind="audit") is None
    _sweep_summary(config, sweep(point(0, read=288), point(30, hit=0.99, workload=108)))
    assert gates.performance_failure(config, WORKLOAD, 6, change_kind="audit") is None


def test_a_late_regression_is_judged_on_the_read_only_point_the_only_one_comparable_across_sweeps():
    best = sweep(point(0, read=263.0), point(1, workload=257.0))
    noisy_writes = sweep(point(0, read=245.0), point(1, workload=74.0))  # one write in a hundred reads: noise, not judged
    assert regression_defect(noisy_writes, best, CFG) == ""
    text = regression_defect(sweep(point(0, read=120.0)), best, CFG)
    assert "reads 120.0x against 263.0x" in text and "best_kernel_snapshot" in text
    cold = regression_defect(sweep(point(0, read=263.0, cold=5.0)), sweep(point(0, read=263.0, cold=24.0)), CFG)
    assert "cold start 5.0x against 24.0x" in cold and "reads" not in cold
    assert regression_defect(sweep(point(0, read=250.0, cold=22.0)), sweep(point(0, read=263.0, cold=24.0)), CFG) == ""
    assert regression_defect(sweep(point(0, read=120.0)), {}, CFG) == ""  # no best sweep on record


def test_the_audit_fails_a_version_that_regressed_against_the_best_sweep_of_the_optimization(config):
    _sweep_summary(config, sweep(point(0, read=120.0), point(10, workload=60.0)))
    art = query_artifacts_dir(config.repo_root, 6, workload=WORKLOAD)
    (art / "optimization_state.json").write_text(json.dumps(
        {"best_summary": {"by_write_frequency_pct": sweep(point(0, read=263.0), point(10, workload=134.0))}}))
    failure = gates.performance_failure(config, WORKLOAD, 6, change_kind="audit")
    assert failure is not None and "late regression" in failure.summary
    assert gates.performance_failure(config, WORKLOAD, 6, change_kind="implementation") is None


def test_an_engine_that_reports_no_actions_gets_the_tables_whose_writes_change_the_answer():
    profiles = {"t1": ("point", ("lineitem",)), "t2": ("bulk", ("orders",)), "t3": ("bulk", ("customer",))}
    report = {"txn_effects": [{"txn": "t1", "changes_answers_of": 2}, {"txn": "t2", "changes_answers_of": 1},
                              {"txn": "t3", "changes_answers_of": 0}]}
    assert answer_tables([report], profiles) == ["lineitem", "orders"]
    assert answer_tables([], profiles) == []
    text = " ".join(write_defects(sweep(point(0), point(3, hit=0.2)), ANALYSIS, CFG, {}, written=["lineitem", "orders"]))
    assert "does not report the maintenance action of each write" in text and "are to: lineitem, orders" in text
