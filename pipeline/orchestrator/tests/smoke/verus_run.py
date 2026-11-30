"""The Verus pipeline (--mode verus) in the smoke and canary drivers.

The tree is scripts/make_verus_clean_tree.sh's, run on the host: the Verus pipeline sandboxes its own agent steps
(bwrap, per step), so the whole run is not put in the smoke test's sandbox. The smoke test replays recorded agents
(ACCEL_VERUS_REPLAY, made from the reference kit by verus_replay.py); a canary has real models."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pipeline_smoke as smoke
from verus_replay import make_replay

VERUS_STAGES = ("preflight", "spec", "analysis", "freeze", "tests", "glue", "kernel", "integration", "optimization", "audit")
STAGE_MARK = re.compile(r"^=== verus stage: (\w+) ===", re.M)
# a line that says something was broken or repaired (a clean run prints none of them)
TROUBLE = re.compile(r"^\[verus\] .*(fix round|restarting|tests too weak|stopped in|failed:)|^verus pipeline stopped", re.M)


def verus_bin() -> str:
    return os.environ.get("VERUS_BIN") or str(smoke.SOURCE_ROOT / "tools/verus/verus-x86-linux/verus")


def check_tools() -> None:
    if not Path(verus_bin()).is_file():
        raise smoke.EnvironmentUnavailable(f"no Verus binary at {verus_bin()}: run scripts/install_verus.sh, or set VERUS_BIN")
    if not shutil.which("cargo"):
        raise smoke.EnvironmentUnavailable("cargo is not installed (https://rustup.rs): sql2verus is built with it")


def base_tree(rev: str) -> Path:
    """The Verus clean tree of `rev`, kept per source commit."""
    commit = smoke.run(["git", "-C", str(smoke.SOURCE_ROOT), "rev-parse", "--short", rev]).stdout.strip()
    base = smoke.SMOKE_HOME / "bases" / f"verus-{commit}"
    base.parent.mkdir(parents=True, exist_ok=True)
    with open(base.with_name(base.name + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not base.is_dir():
            partial = base.with_name(f"{base.name}.partial-{os.getpid()}")
            shutil.rmtree(partial, ignore_errors=True)
            smoke.run(["bash", str(smoke.SOURCE_ROOT / "scripts/make_verus_clean_tree.sh"), "--no-env", "--rev", rev, str(partial)],
                      env={**os.environ, "VERUS_BIN": verus_bin()})
            shutil.rmtree(partial / "pipeline/orchestrator/.venv")  # a tree gets the smoke test's cached one
            partial.rename(base)
    return base


def launch(tree: Path, work: Path, env: dict[str, str], module_args: list[str], *, inside: dict[str, str] | None = None,
           data: tuple[Path, ...] = (), log_name: str = "pipeline.log") -> subprocess.Popen:
    """`python -m <module_args>` from the tree, on the host (`data` is unused: nothing is mounted)."""
    python = tree / "pipeline/orchestrator/.venv/bin/python"
    run_env = {**{k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}, "PYTHONPATH": str(tree / "pipeline/orchestrator"),
               "VERUS_BIN": verus_bin(), "ACCEL_BUILD_JOBS": smoke.BUILD_JOBS, "CMAKE_BUILD_PARALLEL_LEVEL": smoke.BUILD_JOBS,
               **env, **(inside or {})}
    return subprocess.Popen([str(python), "-m", *module_args], cwd=tree, env=run_env, stdin=subprocess.DEVNULL,
                            stdout=(work / log_name).open("w"), stderr=subprocess.STDOUT, start_new_session=True)


def pipeline_args(workload: str, query: int, engine: str, models: Path, config: Path) -> list[str]:
    return [*smoke.pipeline_args(workload, query, engine, models, config), "--mode", "verus"]


def problems_of(log: str, tree: Path, rc: int | None) -> list[str]:
    found = []
    if rc != 0:
        found.append("the run timed out" if rc is None else f"the pipeline exited {rc}")
    if "verus pipeline complete" not in log:
        found.append("the run never printed 'verus pipeline complete'")
    seen = STAGE_MARK.findall(log)
    found += [f"stage {s} never started" for s in VERUS_STAGES if s not in seen]
    found += [f"trouble in the log: {line}" for line in TROUBLE.findall(log)]
    reports = list(tree.glob("pipeline/artifacts/**/audit_report.json"))
    verdicts = [json.loads(p.read_text()).get("verdict") for p in reports]
    if verdicts != ["pass"]:
        found.append(f"audit verdict(s) {verdicts or 'missing'}, expected one 'pass'")
    return found


def run_smoke(args, fixture: dict, env: dict[str, str]) -> int:
    """The Verus pipeline on recorded agents in a fresh tree: every stage runs, the audit passes, nothing was repaired."""
    query = int(fixture["query"])
    work = args.work or smoke.new_run_dir()
    work.mkdir(parents=True)
    timings: list[tuple[str, float]] = []

    def step(label: str, fn, *a):
        started = time.monotonic()
        value = fn(*a)
        timings.append((label, time.monotonic() - started))
        print(f"[smoke] {label}: {timings[-1][1]:.0f}s", flush=True)
        return value

    try:
        check_tools()
        base = step("base tree", base_tree, args.rev)
        tree = step("fresh tree", smoke.new_tree, base, work, fixture, env)
        replay = step("replay", make_replay, smoke.SOURCE_ROOT, args.reference_rev or args.rev, fixture["benchmark"], query, work / "replay")
        config = tree / "pipeline/config/default.yaml"
        started = time.monotonic()
        proc = launch(tree, work, env, pipeline_args(args.workload, query, args.engine, tree / "pipeline/config/models.yaml", config),
                      inside={"ACCEL_VERUS_REPLAY": str(replay)})
        print(f"[smoke] pipeline running: tail -f {work / 'pipeline.log'}", flush=True)
        rc, marks = smoke.wait(proc, args.timeout, work / "pipeline.log")
        smoke.stop(proc)
        timings.append(("pipeline", time.monotonic() - started))
    except (smoke.SmokeError, smoke.EnvironmentUnavailable, subprocess.CalledProcessError) as exc:
        print(f"[smoke] FAILED while preparing: {exc}", file=sys.stderr)
        return 1
    log = (work / "pipeline.log").read_text(errors="replace")
    found = problems_of(log, tree, rc)
    for when, line in marks[1:]:
        print(f"[smoke] {when - marks[0][0]:5.0f}s  {line.strip('= ')}")
    if found:
        print("[smoke] FAILED:\n  " + "\n  ".join(found) + f"\n{log[-3000:]}")
        return 1
    print(f"[smoke] passed in {sum(t for _, t in timings):.0f}s ({work})")
    return 0
