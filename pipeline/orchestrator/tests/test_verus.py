"""Verus pipeline (--mode verus): stopping logic, trust gates, prompts, MCP tools, random parameters, routing."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
import yaml

from accel_pipeline.data import split_tuple
from accel_pipeline.verus import actions, checks, context, watch
from accel_pipeline.verus.actions import TOOLS
from accel_pipeline.verus.context import VerusContext
from accel_pipeline.verus.stages import Attempt, StopConfig, StopState, json_block, render, should_stop, uncovered

REPO = Path(__file__).resolve().parents[3]


def _ctx(tmp: Path) -> VerusContext:
    ws = tmp / "ws"
    (ws / "crate" / "src").mkdir(parents=True)
    return VerusContext(
        query=21, workload_name="w", benchmark="tpch", engine="engine", runner_target="runner", runner_modes=[],
        primary_keys_sql="", work_db_suffix=".db", repo_root=str(tmp / "root"), pipeline_root=str(REPO / "pipeline"),
        build_dir=str(tmp / "build"), lib_dir=str(tmp / "lib"), crate="tpch_q21_vgen", accel_id="tpch_q21_vgen",
        ffi_prefix="tpchq21vgen", query_sql="", schema_sql="", test_db="", bench_db="", run_dir=str(tmp / "run"),
        workspace=str(ws), artifacts=str(tmp / "art"), settings={})


def _attempt(n: int, *, target: str = "kernel::f", axis: str = "read", accepted: bool = False, gain: float = 0.0,
             structural: bool = False) -> Attempt:
    return Attempt(n, target, axis, structural, accepted, gain, "accepted" if accepted else "rejected")


def test_the_analysis_is_revised_with_json_patch_not_restated(tmp_path, monkeypatch) -> None:
    from accel_pipeline.verus import actions

    ctx = _ctx(tmp_path)
    path = Path(ctx.workspace) / "analysis" / "analysis.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"aux_state": "old", "maintenance": {"orders": "old", "customer": "kept"}}))
    monkeypatch.setattr(actions, "_ctx", lambda: ctx)
    ops = [{"op": "replace", "path": "/maintenance/orders", "value": "new"}]
    assert json.loads(TOOLS["verus_update_analysis"](ops))["applied"]
    assert json.loads(path.read_text()) == {"aux_state": "old", "maintenance": {"orders": "new", "customer": "kept"}}
    bad = json.loads(TOOLS["verus_update_analysis"]([{"op": "replace", "path": "/nowhere/x", "value": 1}]))
    assert not bad["applied"] and json.loads(path.read_text())["maintenance"]["orders"] == "new"
    assert "verus_update_analysis" in actions.enabled_tools("verus_analysis")


def test_only_blocking_failures_send_the_analysis_back_and_the_rest_become_notes(tmp_path) -> None:
    from accel_pipeline.verus import stages

    ctx = _ctx(tmp_path)
    (Path(ctx.workspace) / "analysis").mkdir()
    review = {"verdict": "revise", "checks": [
        {"id": "C2", "ok": False, "blocking": True, "case": "a write rescans a table"},
        {"id": "C3", "ok": False, "blocking": False, "case": "5% over the byte budget"},
        {"id": "C4", "ok": False, "case": "no flag: blocking"}, {"id": "C1", "ok": True}]}
    assert [c["id"] for c in stages._failed_checks(review)] == ["C2", "C4"]
    stages._write_critic_notes(ctx, review, left=[])
    notes = (Path(ctx.workspace) / "analysis" / "critic_notes.md").read_text()
    assert "C3: 5% over the byte budget" in notes and "C2" not in notes
    stages._write_critic_notes(ctx, {"checks": [{"id": "C1", "ok": True}]}, left=[])
    assert not (Path(ctx.workspace) / "analysis" / "critic_notes.md").exists()


# ---- stopping ----

def test_budget_always_stops() -> None:
    st = StopState(started_at=time.time() - 100)
    stop, why = should_stop(st, StopConfig(stage_budget_sec=50))
    assert stop and "budget" in why


def test_progress_stop_waits_for_exploration() -> None:
    cfg = StopConfig(patience=2, min_attempts=3)
    st = StopState(hotspots=["kernel::execute"])
    st.record(_attempt(1, axis="read"))
    st.record(_attempt(2, axis="read"))
    stop, why = should_stop(st, cfg)
    # two attempts without an accept, but the hotspot, maintenance and a third attempt are owed
    assert not stop and "exploration is owed" in why
    owed = uncovered(st, cfg)
    assert any("kernel::execute" in o for o in owed) and any("maintenance" in o for o in owed)
    st.record(_attempt(3, target="kernel::execute", axis="maintenance", structural=True))
    stop, why = should_stop(st, cfg)
    assert stop and "without an accepted improvement" in why


def test_infeasible_hotspot_counts_as_covered() -> None:
    cfg = StopConfig(patience=1, min_attempts=1)
    st = StopState(hotspots=["engine"], infeasible={"engine": "DuckDB internals"}, structural_considered=True)
    st.record(_attempt(1, axis="both"))
    assert should_stop(st, cfg)[0]


def test_diminishing_returns_stop() -> None:
    cfg = StopConfig(patience=10, diminishing_window=3, diminishing_min_gain_pct=5.0, min_attempts=1)
    st = StopState(structural_considered=True)
    for i in range(3):
        st.record(_attempt(i + 1, axis="both", accepted=True, gain=1.0))
    st.record(_attempt(4, axis="both"))
    stop, why = should_stop(st, cfg)
    assert stop and "together" in why


def test_saturation_claim_needs_exploration() -> None:
    cfg = StopConfig(min_attempts=2)
    st = StopState()
    stop, why = should_stop(st, cfg, saturated_claim=True)
    assert not stop and "owed" in why


def test_accepts_keep_the_loop_going() -> None:
    cfg = StopConfig(patience=2, diminishing_window=3, diminishing_min_gain_pct=5.0, min_attempts=1)
    st = StopState(structural_considered=True)
    st.record(_attempt(1, axis="read", accepted=True, gain=20.0))
    st.record(_attempt(2, axis="maintenance"))
    assert not should_stop(st, cfg)[0]


# ---- trusted base / leaks ----

def test_trusted_base_flags_escape_hatches(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src = ctx.ws / "crate" / "src"
    (src / "lib.rs").write_text("pub mod gen_spec;\npub mod gen_obligations;\npub mod kernel;\npub mod gen_world;\n")
    (src / "kernel.rs").write_text(
        "fn f() { proof { assume(false); } }\n#[verifier::external_body]\nfn g() {}\n// assume(x) in a comment is fine\n")
    (src / "gen_ffi.rs").write_text("#[no_mangle] pub unsafe extern \"C\" fn x() {}\n")  # generated: exempt
    res = actions.trusted_base(ctx)
    assert not res["ok"]
    text = "\n".join(res["violations"])
    assert "assume" in text and "external_body" in text and "gen_ffi" in text  # lib.rs lacks gen_ffi
    assert "comment" not in text
    assert not any(v.startswith("gen_ffi.rs") for v in res["violations"])


def test_trusted_base_accepts_plain_kernel(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src = ctx.ws / "crate" / "src"
    (src / "lib.rs").write_text("".join(f"pub mod {m};\n" for m in actions.LIB_RS_REQUIRED))
    (src / "kernel.rs").write_text("use vstd::prelude::*;\nverus! { pub fn f(x: u64) -> u64 { x } }\n")
    assert actions.trusted_base(ctx)["ok"]


def test_leak_check_flags_copied_kernel(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    root = Path(ctx.repo_root)
    ctx.settings["leak"] = {"excluded_glob": "excluded_kernels/q*/src"}
    excluded = root / "excluded_kernels" / "q99" / "src"
    excluded.mkdir(parents=True)
    body = "\n".join(f"    let distinctive_name_{i} = compute_something_special_{i}(argument_value);" for i in range(40))
    (excluded / "maint.rs").write_text(body)
    for d in ("substrate/verus/common", "substrate/verus/store", "accelerators/prooflib"):
        (root / d / "src").mkdir(parents=True)
    (ctx.ws / "crate" / "src" / "kernel.rs").write_text(body)
    res = actions.leak_check(ctx)
    assert not res["ok"] and res["shared_identifiers"] > 25
    (ctx.ws / "crate" / "src" / "kernel.rs").write_text("fn independent_work() {}\n")
    assert actions.leak_check(ctx)["ok"]


# ---- prompts, tools, agent output ----

def test_prompts_render_without_holes(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    extra = {k: "x" for k in ("feedback", "missed", "failure", "phase", "request", "verify_cmd", "best_score", "noise_pct", "history", "profile", "weakest",
                              "owed", "message", "mixes", "structural_left")}
    for p in sorted((REPO / "pipeline" / "prompts" / "verus").glob("*.md")):
        text = render(ctx, p.name, extra)
        assert "{{" not in text, p.name
        assert "Ground rules" in text, p.name


def test_json_block_takes_the_last_fence() -> None:
    text = 'x\n```json\n{"a": 1}\n```\nmore\n```json\n{"target": "t", "axis": "read"}\n```\n'
    assert json_block(text) == {"target": "t", "axis": "read"}
    assert json_block('done {"axis": "both"}\n') is None or json_block('{"axis": "both"}') == {"axis": "both"}


# ---- front end ----


def test_codex_session_id_from_banner_or_log(tmp_path: Path) -> None:
    import time as _time

    from accel_pipeline.agent import CodexExecBackend

    sid = "01a0fdce-14e4-71c1-acd6-2e3ad015fbd8"
    assert CodexExecBackend._session_id(f"workdir: /x\nsession id: {sid}\n", None, 0) == sid
    d = tmp_path / "sessions" / "2026" / "10" / "02"
    d.mkdir(parents=True)
    (d / f"rollout-2026-10-02T14-08-56-{sid}.jsonl").write_text("{}")
    assert CodexExecBackend._session_id("no banner", str(tmp_path), _time.time() - 60) == sid
    assert CodexExecBackend._session_id("no banner", str(tmp_path), _time.time() + 60) == ""


def test_spec_audit_is_reused_only_for_the_same_inputs(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from accel_pipeline.verus import stages

    ws = tmp_path / "ws"
    for rel, body in (("query/query.sql", "SELECT 1"), ("query/schema.sql", "CREATE TABLE t (a INT)"),
                      ("spec/gen_spec.rs", "spec")):
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(body)
    ctx = SimpleNamespace(ws=ws, pipeline_root=str(tmp_path / "pipeline"), workload_name="w", query=1)
    key = stages._spec_audit_key(ctx)
    assert stages._reused_spec_audit(ctx, key) is None
    stages._record_spec_audit(ctx, key, {"verdict": "ok", "issues": []})
    assert stages._reused_spec_audit(ctx, key)["verdict"] == "ok"
    (ws / "spec/gen_spec.rs").write_text("a different spec")
    assert stages._reused_spec_audit(ctx, stages._spec_audit_key(ctx)) is None


def test_parallel_jobs_overlap_and_failures_stop_the_run(tmp_path: Path) -> None:
    import time as _time

    from accel_pipeline.verus import stages

    ctx = _ctx(tmp_path)
    ctx.art.mkdir(parents=True, exist_ok=True)
    run = stages.Run(ctx, stages.VerusState(), {}, None, None, {}, False)
    seen = []

    def slow(name):
        def job(r):
            _time.sleep(0.5)
            seen.append(name)
        return job

    t0 = _time.monotonic()
    run.parallel({"a": slow("a"), "b": slow("b"), "c": slow("c")})
    assert sorted(seen) == ["a", "b", "c"] and _time.monotonic() - t0 < 1.2  # overlapped, not 1.5 s

    def bad(r):
        raise stages.PipelineStop("the obligations are wrong")

    seen.clear()
    with pytest.raises(stages.PipelineStop, match="obligations are wrong"):
        run.parallel({"audit": bad, "tests": slow("tests")})
    assert seen == ["tests"]  # the other job still finished before the stop


def test_the_tests_are_written_while_the_analysis_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from accel_pipeline.verus import actions, stages

    ctx = _ctx(tmp_path)
    ctx.art.mkdir(parents=True, exist_ok=True)
    state = stages.VerusState()
    run = stages.Run(ctx, state, {}, None, None, {}, False)
    seen = []
    monkeypatch.setattr(actions, "freeze_spec", lambda c: {"ok": True})
    monkeypatch.setattr(stages, "_spec_audit_key", lambda c: "key")
    monkeypatch.setattr(stages, "_reused_spec_audit", lambda c, key: {"verdict": "ok"})
    monkeypatch.setattr(stages, "_analysis", lambda r: seen.append("analysis"))
    monkeypatch.setattr(stages, "_tests", lambda r: seen.append("tests"))
    stages.spec(run)
    assert sorted(seen) == ["analysis", "tests"] and set(state.done) == {"analysis", "tests"} and run.tests_settled.is_set()
    seen.clear()
    stages.spec(run)  # a resume skips what finished
    assert seen == []


def _delta_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, validations: list[bool]):
    from types import SimpleNamespace

    from accel_pipeline.verus import actions, stages

    ctx = _ctx(tmp_path)
    ctx.art.mkdir(parents=True, exist_ok=True)
    tests = Path(ctx.workspace) / "tests"
    (tests / "txns").mkdir(parents=True)
    (tests / "txns" / "001.sql").write_text("original")
    state = stages.VerusState(tests_session="S1", done=["tests"])
    run = stages.Run(ctx, state, {}, None, None, {}, False)
    calls = []

    def agent(stage, prompt, task, extra=None, resume="", **kw):
        calls.append((stage, prompt, resume))
        (tests / "txns" / "001.sql").write_text("weakened")  # an agent must not edit what exists
        (tests / "txns" / f"{100 + len(calls)}.sql").write_text("rescan case")
        return SimpleNamespace(session_id="S1", final_text="")

    monkeypatch.setattr(run, "agent", agent)
    monkeypatch.setattr(run, "gate", lambda name, data: data)
    outcomes = iter(validations)
    monkeypatch.setattr(actions, "validate_tests", lambda c: {"ok": next(outcomes), "params": 3, "txns": 2})
    return run, tests, calls, stages


def test_the_design_targeted_tests_resume_the_tests_session_and_only_add(tmp_path, monkeypatch) -> None:
    run, tests, calls, stages = _delta_run(tmp_path, monkeypatch, [True])
    stages._tests_delta(run)
    assert calls == [("verus_tests", "", "S1")]
    assert (tests / "txns" / "001.sql").read_text() == "original" and (tests / "txns" / "101.sql").exists()
    assert run.state.tests_hash


def test_a_delta_that_never_validates_is_dropped(tmp_path, monkeypatch) -> None:
    run, tests, calls, stages = _delta_run(tmp_path, monkeypatch, [False, False])
    stages._tests_delta(run)
    assert len(calls) == 2 and sorted(p.name for p in (tests / "txns").iterdir()) == ["001.sql"]
    assert (tests / "txns" / "001.sql").read_text() == "original"


def test_mcp_registration_serves_every_tool_with_its_own_parameters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every tool is registered under its name with its body's parameters (without the run context); a failing
    call answers the agent with JSON, not an exception."""
    import inspect

    registered = {}

    def tool(*, read_only):
        return lambda fn: registered.setdefault(fn.__name__, fn)

    actions.register(tool, None)
    assert set(registered) == set(TOOLS) and "prooflib_publish" in registered
    assert list(inspect.signature(registered["verus_test"]).parameters) == ["snapshots", "proofs"]
    assert list(inspect.signature(registered["playbook_append"]).parameters) == ["section", "title", "body", "evidence"]
    monkeypatch.delenv("ACCEL_VERUS_CONTEXT", raising=False)
    assert json.loads(registered["verus_sql"]("select 1"))["tool"] == "verus_sql"
    ctx = _ctx(tmp_path)
    monkeypatch.setenv("ACCEL_VERUS_CONTEXT", str(ctx.save()))
    monkeypatch.setattr(actions, "sql", lambda c, q, n, it: {"rows": [q, n]})
    assert json.loads(registered["verus_sql"]("select 1", 3)) == {"rows": ["select 1", 3]}


def test_stalled_fix_rounds_get_a_second_opinion(monkeypatch: pytest.MonkeyPatch) -> None:
    """No progress for `escalate_after_stalled_rounds` rounds: the advisor (a different model)
    diagnoses once, its advice goes to the same session (same stage, same model), with extra
    rounds; progress (more verified) resets the count."""
    from types import SimpleNamespace

    from accel_pipeline.verus import stages

    calls, advised = [], []

    class FakeRun:
        ctx = SimpleNamespace(setting=lambda key, default=None: default)
        model_config = SimpleNamespace(stages={})

        def note(self, msg): pass

        def gate(self, name, data): return data

        def count(self, key): pass

        def agent(self, stage, prompt, task, extra=None, timeout_sec=None, resume="", tolerate_timeout=False,
                  watch_proofs=False):
            calls.append((stage, resume, "ADVICE-TEXT" in task))
            return SimpleNamespace(session_id=resume, final_text="", stalled="")

    stuck = {"ok": False, "stage": "verify", "errors": 3, "verified": 100}
    outcomes = iter([{**stuck, "verified": 104}, stuck, stuck, {**stuck, "errors": 1}, {"ok": True}])
    monkeypatch.setattr(stages, "_kernel_gates", lambda r, **kw: next(outcomes))
    monkeypatch.setattr(stages, "_advice", lambda r, g, why, proofs, stuck="": advised.append(g) or "ADVICE-TEXT")
    g = stages._fix_loop(FakeRun(), stuck, 4, snapshots_too=False, why="proofs", session=("verus_kernel", "S1"))
    assert g["ok"]
    assert len(advised) == 1
    # round 1 progressed; rounds 2-3 stalled; round 4 carries the advice (same stage and session); round 5 plain
    assert calls == [("verus_kernel", "S1", False)] * 3 + [("verus_kernel", "S1", True), ("verus_kernel", "S1", False)]
    assert "verus_verify" in actions.enabled_tools("verus_kernel_advisor")


def test_a_turn_ended_by_the_proof_watchdog_goes_to_the_advisor_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from accel_pipeline.verus import stages

    advised, calls = [], []

    class FakeRun:
        ctx = SimpleNamespace(setting=lambda key, default=None: default)

        def note(self, msg): pass

        def count(self, key): pass

        def gate(self, name, data): return data

        def agent(self, stage, prompt, task, extra=None, timeout_sec=None, resume="", tolerate_timeout=False,
                  watch_proofs=False):
            calls.append((watch_proofs, "ADVICE-TEXT" in task))
            return SimpleNamespace(session_id=resume, final_text="", stalled="")

    failing = {"ok": False, "stage": "verify", "errors": 4, "verified": 100}
    monkeypatch.setattr(stages, "_kernel_gates", lambda r, **kw: {"ok": True})
    monkeypatch.setattr(stages, "_advice", lambda r, g, why, proofs, stuck="": advised.append(stuck) or "ADVICE-TEXT")
    stages._fix_loop(FakeRun(), failing, 4, snapshots_too=False, why="proofs", session=("verus_kernel_proofs", "S"),
                     watched=True, stuck="read.rs: postcondition not satisfied, 25 min")
    assert advised == ["read.rs: postcondition not satisfied, 25 min"]
    assert calls == [(True, True)]  # the first fix round already carries the advice, and its turn is watched


# ───────────────────────────── proof watchdog ─────────────────────────────


def _watch_ctx(tmp: Path) -> VerusContext:
    ctx = _ctx(tmp)
    ctx.settings = {"stages": {"proof_stall_nudge_sec": 600, "proof_stall_escalate_sec": 1200}}
    return ctx


def _log(ctx: VerusContext, *records: dict) -> None:
    ctx.art.mkdir(parents=True, exist_ok=True)
    (ctx.art / watch.PROGRESS_FILE).write_text("".join(json.dumps(r) + "\n" for r in records))


def _verify_rec(ts: float, errors: int, *failing: str) -> dict:
    return {"kind": "verify", "ts": ts, "errors": errors, "verified": 100, "failing": list(failing)}


def test_the_watchdog_measures_minutes_since_the_error_count_last_hit_a_minimum(tmp_path) -> None:
    ctx = _watch_ctx(tmp_path)
    t = 10_000.0
    _log(ctx, {"kind": "turn", "ts": t, "baseline": 4}, _verify_rec(t + 60, 4, "read.rs: postcondition"),
         _verify_rec(t + 300, 5, "read.rs: postcondition", "kernel.rs: overflow"), _verify_rec(t + 700, 4, "read.rs: postcondition"))
    s = watch.stall(watch._records(ctx), t + 900)
    assert (s.best, s.latest, round(s.minutes)) == (4, 4, 15) and s.stuck == ("read.rs: postcondition",)
    _log(ctx, {"kind": "turn", "ts": t, "baseline": 4}, _verify_rec(t + 60, 4, "a: x"), _verify_rec(t + 500, 3, "a: x"))
    assert round(watch.stall(watch._records(ctx), t + 560).minutes) == 1  # a drop restarts the clock


def test_the_watchdog_waits_for_a_first_measurement_and_ends_with_the_turn_or_a_proof(tmp_path) -> None:
    ctx = _watch_ctx(tmp_path)
    t = 10_000.0
    _log(ctx, {"kind": "turn", "ts": t, "baseline": None})
    assert watch.stall(watch._records(ctx), t + 5000) is None  # nothing verified yet: nothing to measure
    _log(ctx, {"kind": "turn", "ts": t, "baseline": None}, _verify_rec(t + 30, 6, "a: x"))
    assert round(watch.stall(watch._records(ctx), t + 930).minutes) == 15
    _log(ctx, {"kind": "turn", "ts": t, "baseline": None}, _verify_rec(t + 30, 6, "a: x"), _verify_rec(t + 90, 0))
    assert watch.stall(watch._records(ctx), t + 5000) is None  # verified
    _log(ctx, {"kind": "turn", "ts": t, "baseline": 3}, _verify_rec(t + 30, 3, "a: x"), {"kind": "end", "ts": t + 40})
    assert watch.stall(watch._records(ctx), t + 5000) is None  # an optimization attempt's verify is not a proof turn
    _log(ctx, {"kind": "turn", "ts": t, "baseline": 3}, {"kind": "reset", "ts": t + 10}, _verify_rec(t + 30, 9, "a: x"))
    assert watch.stall(watch._records(ctx), t + 5000) is None  # after a reset the turn marker is gone: next turn restarts


def test_a_new_turn_starts_from_the_last_verification_and_a_reset_forgets_it(tmp_path) -> None:
    ctx = _watch_ctx(tmp_path)
    watch.record_verify(ctx, {"errors": 4, "verified": 90, "seconds": 5.0, "error_list": ["- read.rs:12:3: error: postcondition not satisfied"]})
    watch.begin_turn(ctx)
    assert watch._records(ctx)[-1]["baseline"] == 4
    assert watch._records(ctx)[-2]["failing"] == ["read.rs: postcondition not satisfied"]
    watch.end_turn(ctx)
    watch.reset(ctx)
    watch.begin_turn(ctx)
    assert watch._records(ctx)[-1]["baseline"] is None


def test_the_clock_escalates_past_the_limit_and_the_verify_tool_nudges_before(tmp_path) -> None:
    ctx = _watch_ctx(tmp_path)
    now = time.time()
    _log(ctx, {"kind": "turn", "ts": now - 700, "baseline": 4}, _verify_rec(now - 690, 4, "read.rs: postcondition"))
    assert "read.rs: postcondition" in watch.notice(ctx) and "reviewer" in watch.notice(ctx)
    clock = watch.ProofStallClock.__new__(watch.ProofStallClock)
    clock.ctx, clock.nudge_sec, clock.escalate_sec, clock._last = ctx, 600, 1200, None
    assert clock.poll() == ""
    _log(ctx, {"kind": "turn", "ts": now - 1300, "baseline": 4}, _verify_rec(now - 1290, 4, "read.rs: postcondition"))
    assert clock.poll() == "redirect" and "read.rs: postcondition" in clock.redirect_report()
    _log(ctx, {"kind": "turn", "ts": now - 100, "baseline": 4}, _verify_rec(now - 90, 4, "x: y"))
    assert watch.notice(ctx) == ""


def test_an_analysis_pass_commits_once_the_design_and_accepted_inputs_exist(tmp_path) -> None:
    ctx = _watch_ctx(tmp_path)
    analysis = Path(ctx.workspace) / "analysis" / "analysis.json"
    analysis.parent.mkdir(parents=True)
    t = 10_000.0
    turn = {"kind": "commit_turn", "ts": t}
    assert watch.committed_minutes([turn], analysis, t + 3000) is None  # nothing written
    analysis.write_text("{}")
    assert watch.committed_minutes([turn], analysis, t + 3000) is None  # sql2verus has not accepted the inputs
    ok = {"kind": "inputs_ok", "ts": t + 500}
    assert round(watch.committed_minutes([turn, ok], analysis, t + 900)) == 15
    assert watch.committed_minutes([turn, ok, {"kind": "end", "ts": t + 950}], analysis, t + 3000) is None
    # the revision pass (the stage's second turn) is committed from its start, with its own, shorter limits
    rev = {"kind": "commit_turn", "ts": t + 2000}
    assert round(watch.committed_minutes([turn, ok, {"kind": "end", "ts": t + 1900}, rev], analysis, t + 2300)) == 5
    assert watch.commit_thresholds(ctx, [turn]) == (600, 900) and watch.commit_thresholds(ctx, [turn, rev]) == (270, 360)


def test_the_commit_clock_ends_the_turn_at_its_limit_and_the_tools_nudge_before(tmp_path) -> None:
    ctx = _watch_ctx(tmp_path)
    analysis = Path(ctx.workspace) / "analysis" / "analysis.json"
    analysis.parent.mkdir(parents=True)
    analysis.write_text("{}")
    now = time.time()
    _log(ctx, {"kind": "commit_turn", "ts": now - 700}, {"kind": "inputs_ok", "ts": now - 650})
    assert "commit it" in watch.commit_notice(ctx)
    clock = watch.CommitClock.__new__(watch.CommitClock)
    clock.ctx, clock.end_sec, clock._minutes = ctx, 900, None
    assert clock.poll() == "" and clock.idle_sec() > 600
    _log(ctx, {"kind": "commit_turn", "ts": now - 1000}, {"kind": "inputs_ok", "ts": now - 950})
    assert clock.poll() == "redirect" and "15-minute" in clock.redirect_report()
    _log(ctx, {"kind": "commit_turn", "ts": now - 100}, {"kind": "inputs_ok", "ts": now - 90})
    assert watch.commit_notice(ctx) == ""


def test_a_focused_verify_names_its_module_and_never_counts_as_the_crate_verifying(tmp_path, monkeypatch) -> None:
    ctx = _watch_ctx(tmp_path)
    src = Path(ctx.workspace) / "crate" / "src"
    (src / "lib.rs").write_text("pub mod gen_spec;\npub mod kernel;\n")
    (src / "kernel.rs").write_text('#[path = "read.rs"]\nmod read;\n')
    for f in ("gen_spec.rs", "read.rs"):
        (src / f).write_text("")
    assert actions.crate_modules(Path(ctx.workspace) / "crate") == {"gen_spec.rs": "gen_spec", "kernel.rs": "kernel", "read.rs": "kernel::read"}
    seen = []
    monkeypatch.setattr(actions, "sync_crate", lambda c: None)
    monkeypatch.setattr(VerusContext, "crate_dir", property(lambda self: Path(self.workspace) / "crate"))
    monkeypatch.setattr(actions, "_verify", lambda c, **kw: seen.append(kw) or {"ok": True, "verified": 3, "errors": 0})
    res = actions.verify_part(ctx, "read.rs", "execute")
    assert seen == [{"extra_args": "--verify-only-module kernel::read --verify-function execute"}] and "partial" in res
    assert not actions.verify_part(ctx, "nowhere.rs")["ok"] and not actions.verify_part(ctx, "read.rs", "a b")["ok"]
    assert not (ctx.art / watch.PROGRESS_FILE).exists()  # a partial run is not progress


# ───────────────────────────── random parameters ─────────────────────────────


def _pctx(tmp: Path, query: int = 21, sql: str = "SELECT 1 WHERE x = $1", benchmark: str = "tpch") -> VerusContext:
    ctx = _ctx(tmp)
    ctx.query = query
    ctx.benchmark = benchmark
    ctx.repo_root = str(REPO)
    ctx.settings = {"params": {}}
    q = tmp / "q.sql"
    q.write_text(sql)
    ctx.query_sql = str(q)
    return ctx


def test_draw_seeds_differ_and_are_recorded(tmp_path):
    ctx = _pctx(tmp_path)
    draws = [context.new_draw(ctx, "bench") for _ in range(4)]
    assert len({d.seed for d in draws}) == 4
    for d in draws:
        rec = json.loads(d.record.read_text())
        assert rec["seed"] == d.seed and rec["sets"] == d.sets
        assert d.path.read_text().strip().splitlines() == d.sets


def test_draw_replays_with_its_seed_and_stays_in_domain(tmp_path):
    ctx = _pctx(tmp_path)
    a = context.new_draw(ctx, "a", seed=123)
    b = context.new_draw(ctx, "b", seed=123)
    assert a.sets == b.sets
    nations = {"ALGERIA", "ARGENTINA", "BRAZIL", "CANADA", "EGYPT", "ETHIOPIA", "FRANCE", "GERMANY", "INDIA",
               "INDONESIA", "IRAN", "IRAQ", "JAPAN", "JORDAN", "KENYA", "MOROCCO", "MOZAMBIQUE", "PERU", "CHINA",
               "ROMANIA", "SAUDI ARABIA", "VIETNAM", "RUSSIA", "UNITED KINGDOM", "UNITED STATES"}
    for _ in range(5):
        for t in context.new_draw(ctx, "c").sets:
            assert split_tuple(t)[0].strip("'") in nations  # q21: one nation


def test_draw_arity_matches_the_query(tmp_path):
    ctx = _pctx(tmp_path, query=12, sql="... $1 $2 $3 $4")
    for t in context.new_draw(ctx, "x").sets:
        assert len(split_tuple(t)) == 4
    assert split_tuple("'A, B', DATE '1995-01-01', 0.05") == ["'A, B'", "DATE '1995-01-01'", "0.05"]
    assert split_tuple("'it''s, ok', 3") == ["'it''s, ok'", "3"]


def test_no_parameters_no_draw(tmp_path):
    assert context.new_draw(_pctx(tmp_path, sql="SELECT 1"), "x") is None


def test_check_query_rejects_literal_like(tmp_path):
    # q2's type pattern left as a literal: fewer $n than its domain
    ctx = _pctx(tmp_path / "a", query=2, sql="SELECT 1 WHERE p_type LIKE '%BRASS' AND s = $1 AND r = $2")
    assert "literal" in context.check_query(ctx)
    # a literal the benchmark fixes (q16's complaints pattern) is not a substitution parameter
    q16 = ("SELECT 1 WHERE p_brand <> $1 AND p_type NOT LIKE $2 AND p_size IN ($3, $4, $5, $6, $7, $8, $9, $10) "
           "AND s_comment LIKE '%Customer%Complaints%'")
    assert context.check_query(_pctx(tmp_path / "d", query=16, sql=q16)) == ""
    ctx = _pctx(tmp_path / "b", query=21, sql="SELECT 1 WHERE n = $1 AND p LIKE $2")
    assert "parameters" in context.check_query(ctx)  # q21's domain has one parameter
    assert context.check_query(_pctx(tmp_path / "c", query=21)) == ""


def test_any_benchmark_draws_from_its_declared_domains(tmp_path):
    sql = (REPO / "workloads" / "sec_edgar" / "queries" / "q4.sql").read_text()
    ctx = _pctx(tmp_path / "a", query=4, sql=sql, benchmark="sec_edgar")
    assert context.check_query(ctx) == ""
    for t in context.new_draw(ctx, "bench").sets:
        lo, hi, stmt, uom = context.split_tuple(t)
        assert int(lo) <= int(hi) and stmt.strip("'") in {"BS", "IS", "CF", "EQ", "CI"} and uom.startswith("'")
    # a query with parameters and no domain stops at preflight, not at its first benchmark
    ctx = _pctx(tmp_path / "b", query=99, sql="SELECT 1 WHERE x = $1", benchmark="sec_edgar")
    assert "no parameter domain" in context.check_query(ctx)


def test_paired_bench_shares_one_draw_and_new_decisions_differ(tmp_path, monkeypatch):
    from accel_pipeline.verus import stages

    ctx = _pctx(tmp_path)
    seen = []

    def fake_bench(c, mixes, tag="", runner=None, draw=None, **kw):
        seen.append((tag, runner, draw.seed))
        return {"ok": True, "read_speedup": 1.01 if runner == "cand" else 1.0, "mixes": []}

    monkeypatch.setattr(stages.actions, "bench", fake_bench)

    class R:  # the parts of Run that _paired_bench uses
        pass

    r = R()
    r.ctx = ctx
    r.opt_deadline = 0.0
    first = stages._paired_bench(r, "attempt_1", "best", "cand", 2.0, 0.0)
    second = stages._paired_bench(r, "attempt_2", "best", "cand", 2.0, 0.0)
    seeds1 = {s for t, _, s in seen if t.startswith("attempt_1")}
    seeds2 = {s for t, _, s in seen if t.startswith("attempt_2")}
    assert len(seen) == 12 and len(seeds1) == 1 and len(seeds2) == 1 and seeds1 != seeds2
    assert first["param_seed"] in seeds1 and second["param_seed"] in seeds2
    assert (Path(ctx.art) / "param_draws").is_dir()


def _paired(tmp_path, monkeypatch, cand_speedups):
    from accel_pipeline.verus import stages

    ctx = _pctx(tmp_path)
    cand_rounds = iter(cand_speedups)
    benched = []

    def fake_bench(c, mixes, tag="", runner=None, draw=None, **kw):
        if runner == "cand":
            benched.append(next(cand_rounds))
        return {"ok": True, "read_speedup": benched[-1] if runner == "cand" else 1.0, "mixes": []}

    monkeypatch.setattr(stages.actions, "bench", fake_bench)
    r = type("R", (), {})()
    r.ctx = ctx
    r.opt_deadline = 0.0
    return stages._paired_bench(r, "attempt_1", "best", "cand", 2.0, 1.0), benched


def test_a_clear_loss_in_the_first_pair_rejects_without_the_other_rounds(tmp_path, monkeypatch):
    pb, benched = _paired(tmp_path, monkeypatch, [0.8, 1.5, 1.5])
    assert pb["early"] == "reject" and pb["rounds"] == 1 and len(benched) == 1


def test_two_clear_wins_accept_without_the_third_round(tmp_path, monkeypatch):
    pb, benched = _paired(tmp_path, monkeypatch, [1.3, 1.3, 1.3])
    assert pb["early"] == "accept" and pb["rounds"] == 2 and pb["wins"] == 2


def test_a_close_call_runs_every_round(tmp_path, monkeypatch):
    pb, benched = _paired(tmp_path, monkeypatch, [1.03, 1.2, 1.03])
    assert pb["early"] == "" and pb["rounds"] == 3 and len(benched) == 3


def test_a_spent_stage_budget_stops_measuring_and_bounds_the_bench_timeout(tmp_path, monkeypatch):
    from accel_pipeline.verus import stages

    ctx = _pctx(tmp_path)
    seen = []
    monkeypatch.setattr(stages.actions, "bench", lambda c, mixes, **kw: seen.append(kw["timeout"]) or {"ok": True, "read_speedup": 2.0, "mixes": []})
    r = type("R", (), {})()
    r.ctx = ctx
    r.opt_deadline = time.time() + 300
    score, _ = stages._full_bench(r, "x")
    assert score and 250 < seen[0] <= 300  # the stage's remaining time caps the configured 1200 s
    r.opt_deadline = time.time() - 1
    assert stages._full_bench(r, "y") == (0.0, {"ok": False, "error": "the optimization stage's budget is spent"}) and len(seen) == 1


def test_the_optimization_starts_from_the_cost_checks_measurement_of_this_kernel(tmp_path):
    ctx = _ctx(tmp_path)
    (Path(ctx.workspace) / "crate" / "src" / "kernel.rs").write_text("")
    gates = ctx.art / "gates"
    gates.mkdir(parents=True)
    (gates / "cost_check.json").write_text(json.dumps(
        {"ok": True, "read_speedup": 91.7, "write_mix": 0.05, "mix_speedup": 1.74}))
    base = actions.cost_check_baseline(ctx)
    assert base["read_speedup"] == 91.7 and base["mixes"] == [{"write_fraction": 0.05, "speedup": 1.74}]
    import os
    os.utime(Path(ctx.workspace) / "crate" / "src" / "kernel.rs", (time.time() + 60, time.time() + 60))  # edited since
    assert actions.cost_check_baseline(ctx) is None
    (gates / "cost_check.json").write_text(json.dumps({"ok": False}))
    assert actions.cost_check_baseline(ctx) is None


def test_a_failed_size_probe_is_remembered_and_the_probe_waits_for_the_state_build(tmp_path, monkeypatch):
    ctx = _pctx(tmp_path)
    ctx.settings = {"optimization": {"bench": {"reps": 5, "ops": 200}}, "cost_check": {"build_timeout_sec": 1200}}
    (Path(ctx.run_dir) / "dbs").mkdir(parents=True)
    timeouts = []
    monkeypatch.setattr(actions, "db_copy", lambda *a, **k: Path(ctx.run_dir) / "dbs" / "p.db")
    monkeypatch.setattr(actions, "_runner", lambda c, args, **kw: timeouts.append(kw["timeout"]) or {"exit": 124, "error": "timeout"})
    assert actions.bench_size(ctx, [0.05]) == (5, 200) and timeouts == [2100]
    assert actions.bench_size(ctx, [0.05]) == (5, 200) and len(timeouts) == 1  # not probed again


def test_the_background_profile_lands_in_the_stop_state_when_done(tmp_path, monkeypatch):
    from accel_pipeline.verus import stages

    ctx = _ctx(tmp_path)
    notes = []
    r = type("R", (), {"ctx": ctx, "note": lambda self, m: notes.append(m), "state": stages.VerusState()})()
    monkeypatch.setattr(stages, "_best_runner_frozen", lambda c: Path("best"))
    monkeypatch.setattr(stages, "_hotspots", lambda c, p: ["reads:f"])
    monkeypatch.setattr(stages.actions, "profile", lambda c, runner=None: {"ok": True, "reads": {}})
    monkeypatch.setattr(r.state, "save", lambda c: None)
    st, o = stages.StopState(), {}
    bg = stages._BackgroundProfile(r, st, o)
    bg.start()
    bg.finish()
    assert st.hotspots == ["reads:f"] and o["profile"]["ok"] and any("profiled" in n for n in notes)


def test_the_weakest_axis_is_named_and_a_collapse_on_one_axis_blocks_an_accept():
    from accel_pipeline.verus import stages

    best = {"read_speedup": 8.6, "mixes": [{"write_fraction": 0.01, "speedup": 3.1}, {"write_fraction": 0.1, "speedup": 0.9}]}
    assert stages.weakest_point(best).startswith("the 10% write mix at 0.9x")
    assert stages.weakest_point({"read_speedup": 1.2, "mixes": [{"write_fraction": 0.05, "speedup": 4.0}]}).startswith("reads at 1.2x")
    assert stages.weakest_point({}) == "(no measurement yet)"
    faster_reads = {"read_speedup": 12.0, "mixes": [{"write_fraction": 0.01, "speedup": 3.0}, {"write_fraction": 0.1, "speedup": 0.6}]}
    assert "10% write mix fell from 0.90x to 0.60x" in stages.regressed_axis(best, faster_reads, 15)
    assert stages.regressed_axis(best, {**faster_reads, "mixes": best["mixes"]}, 15) == ""


def test_the_proof_library_counts_what_this_workload_published_since(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.pipeline_root = str(tmp_path)
    log = tmp_path / "verus" / "prooflib_provenance.jsonl"
    log.parent.mkdir()
    rows = [{"ts": 10, "query": 21, "workload": "w", "added_lines": 30}, {"ts": 90, "query": 21, "workload": "w", "added_lines": 12},
            {"ts": 95, "query": 21, "workload": "w", "added_lines": 8}, {"ts": 95, "query": 3, "workload": "w", "added_lines": 99}]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert actions.published_lines(ctx, 50) == 20 and actions.published_lines(ctx, 100) == 0


def test_the_closing_summary_reports_speedups_proofs_stage_times_and_the_stop(tmp_path):
    from accel_pipeline.verus import stages, summary

    ctx = _watch_ctx(tmp_path)
    state = stages.VerusState(
        opt={"history": [{"outcome": "accepted"}, {"outcome": "rejected: x"}], "stopped": "4 attempts without an accepted improvement",
             "baseline_bench": {"read_speedup": 8.6, "mixes": [{"write_fraction": 0.05, "speedup": 4.3}]}},
        proof={"fix_rounds": 3, "advisor_consults": 1, "stall_escalations": 1, "published_lines": 40},
        stage_seconds={"kernel_code": 600.0, "kernel_proofs": 1500.0})
    ctx.art.mkdir(parents=True, exist_ok=True)
    (ctx.art / "audit_report.json").write_text(json.dumps(
        {"verdict": "pass", "bench_verus": {"read_speedup": 13.1, "mixes": [{"write_fraction": 0.05, "speedup": 6.2}]}}))
    watch.record_verify(ctx, {"errors": 0, "verified": 154, "seconds": 13.0})
    text = summary.build(ctx, state, 3725.0, 0.0)
    for want in ("Verdict: pass; wall 62m05s", "reads 13.10x; 5% writes 6.20x", "reads 8.60x; 5% writes 4.30x", "2 attempts, 1 accepted",
                 "stopped: 4 attempts", "154 verified, 0 errors", "advisor consults 1", "40 lines published", "kernel_proofs: 25m00s"):
        assert want in text, want


def test_random_params_added_once_to_frozen_tests(tmp_path):
    ctx = _pctx(tmp_path)
    (Path(ctx.ws) / "tests").mkdir(parents=True)
    (Path(ctx.ws) / "tests" / "params.sql").write_text("'FRANCE'\n")
    r1 = actions.add_random_params(ctx)
    text = (Path(ctx.ws) / "tests" / "params.sql").read_text()
    assert r1["added"] > 0 and text.startswith("'FRANCE'\n") and actions.RANDOM_PARAMS_MARK in text
    assert actions.add_random_params(ctx) == {"added": 0}
    assert (Path(ctx.ws) / "tests" / "params.sql").read_text() == text


def test_runner_env_modes(tmp_path):
    d = context.new_draw(_pctx(tmp_path), "x")
    assert "VERUS_KIT_PARAMS_FILE" in context.draw_env(d, "replace")
    assert "VERUS_KIT_EXTRA_PARAMS_FILE" in context.draw_env(d, "extra")
    assert context.draw_env(None, "replace") == {}


def test_sql2verus_gets_the_engine_division_and_nullable_parameters(tmp_path, monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(actions, "sql2verus_bin", lambda ctx: Path("sql2verus"))
    monkeypatch.setattr(actions, "_run", lambda cmd, **kw: seen.append(cmd))
    ctx = _ctx(tmp_path)
    actions._sql2verus(ctx, tmp_path / "o", inputs=None)
    assert "--div-zero" not in seen[-1] and "--nullable-params" not in seen[-1]  # engine profile, non-NULL parameters
    ctx.settings.update(div_zero="error")
    ctx.settings.update(nullable_params=[1, 3])
    actions._sql2verus(ctx, tmp_path / "o", inputs=None)
    cmd = seen[-1]
    assert cmd[cmd.index("--div-zero") + 1] == "error" and cmd[cmd.index("--nullable-params") + 1] == "1,3"


def test_sanitize_reserves_what_sql2verus_reserves():
    rust = (REPO / "substrate" / "verus" / "sql2verus" / "src" / "main.rs").read_text(encoding="utf-8")
    block = re.search(r"const RESERVED: &\[&str\] = &\[(.*?)\];", rust, re.S).group(1)
    assert actions.RESERVED == set(re.findall(r'"([^"]+)"', block))
    assert actions.sanitize("abstract") == "abstract_"


def test_a_proved_spec_counterexample_stops_the_kernel(tmp_path):
    from types import SimpleNamespace

    from accel_pipeline.verus.stages import _spec_counterexample

    src = tmp_path / "crate" / "src"
    src.mkdir(parents=True)
    (src / "spec_diagnostics.rs").write_text("proof fn lemma_no_answer() {}", encoding="utf-8")
    run = SimpleNamespace(ctx=SimpleNamespace(ws=tmp_path))
    assert _spec_counterexample(run, {"error_list": []}) == ""
    (tmp_path / "analysis").mkdir()
    (tmp_path / "analysis" / "spec_counterexample.md").write_text("lemma_no_answer in spec_diagnostics.rs", "utf-8")
    assert _spec_counterexample(run, {"error_list": ["- kernel.rs:3:1: error: postcondition not satisfied"]})
    assert not _spec_counterexample(run, {"error_list": ["- spec_diagnostics.rs:1:1: error: assertion failed"]})


@pytest.mark.parametrize("profile", sorted((REPO / "pipeline/config/workloads").glob("engine_*.yaml")), ids=lambda p: p.stem)
def test_every_engine_profile_states_its_verus_runner_and_the_context_takes_it(profile):
    engine = profile.stem.removeprefix("engine_")
    if engine == ".template":
        pytest.skip("the template")
    cfg = type("Cfg", (), {"engine_name": engine, "repo_root": REPO, "pipeline_root": REPO / "pipeline", "build_dir": REPO / "b",
                           "datasets": {}})()
    runner = yaml.safe_load(profile.read_text())["engine_profile"]["query_host"]["verus_runner"]
    if "na" in runner:
        with pytest.raises(ValueError, match="has no Verus kit runner"):
            context.build_context(cfg, {"benchmark_name": "tpch"}, "w", 21)
        return
    ctx = context.build_context(cfg, {"benchmark_name": "tpch"}, "w", 21)
    assert (ctx.engine, ctx.runner_target, ctx.runner_modes) == (engine, runner["target"], runner["modes"])
    assert set(ctx.runner_modes) <= set(actions.RUNNER_MODES)
    assert bool(checks.runner(ctx)) == (set(ctx.runner_modes) != set(actions.RUNNER_MODES))


def test_a_missing_verus_toolchain_says_how_to_install_it(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.settings["verus_bin"] = str(tmp_path / "nowhere" / "verus")
    assert any("scripts/install_verus.sh" in p for p in checks.toolchain(ctx))


def test_the_smoke_replay_has_every_agent_step_the_pipeline_calls(tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).parent / "smoke"))
    from verus_replay import make_replay

    replay = make_replay(REPO, "HEAD", "tpch", 21, tmp_path / "replay")
    assert {p.name for p in replay.iterdir()} == set(actions.STAGE_TOOLS) - {"verus_kernel_advisor", "verus_kernel_fix"}
    assert (replay / "verus_kernel/files/crate/src/kernel.rs").is_file()
    assert not list((replay / "verus_kernel/files/crate/src").glob("gen_*"))
