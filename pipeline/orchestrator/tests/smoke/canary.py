#!/usr/bin/env python3
"""Real-model canary: one query end to end, in a fresh clean tree, with the models of a models config.

    accel canary tpch_q14_aux --models models.yaml [--engine duckdb] [--until STAGE] [--rev HEAD] [--work DIR] [--probe-models]

The same clean tree, sandbox, databases and launch as the smoke test (pipeline_smoke.py), with the model in place
of the scripted agent: the run to read before a big one (20-30 min, about $1 for a small aux query). It writes
<work>/TIMELINE.md (where the wall time and the money went) and exits with the pipeline's status.

The key comes from $OPENROUTER_API_KEY or the source repository's .env. With --probe-models each model first has
to complete one tiny tool-calling turn (preflight --models). Paths: $ACCEL_CANARY_HOME (default ~/.local/state/accel/canary),
the smoke test's inputs (ACCEL_SMOKE_HOME, the fixture's databases and dataset).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import pipeline_smoke as smoke  # noqa: E402
import verus_run  # noqa: E402

from accel_pipeline import layout  # noqa: E402

STATE_HOME = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "accel"
CANARY_HOME = Path(os.environ.get("ACCEL_CANARY_HOME") or STATE_HOME / "canary")


def probe_args(workload: str, query: int, engine: str, models: Path) -> list[str]:
    """`accel check --models` on the live models only: each must complete one tool-calling turn."""
    return ["accel_pipeline", "check", workload, "--query", str(query), "--engine", engine,
            "--models-config", str(models), "--models", "--only", "live_models"]


def api_key() -> str:
    if key := os.environ.get("OPENROUTER_API_KEY"):
        return key
    dotenv = smoke.SOURCE_ROOT / ".env"
    found = re.findall(r"^OPENROUTER_API_KEY=(.+)$", dotenv.read_text(), re.M) if dotenv.is_file() else []
    if not found:
        raise smoke.EnvironmentUnavailable("no OPENROUTER_API_KEY in the environment or in the source repository's .env")
    return found[-1].strip()


def run_to_end(proc: subprocess.Popen, log: Path, timeout: float) -> int:
    """Wait for the run, echoing its stage lines. Stopping the canary (Ctrl-C, SIGTERM) stops the run with it: a run
    in its own session would otherwise outlive the canary."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    deadline, seen = time.monotonic() + timeout, 0
    try:
        while proc.poll() is None:
            if time.monotonic() > deadline:
                smoke.stop(proc)
                print("[canary] timed out", flush=True)
                return 124
            lines = log.read_text(errors="replace").splitlines()
            for line in lines[seen:]:
                if line.startswith(("=== stage", "=== verus stage")) or "gate complete" in line or line.startswith(("pipeline ", "verus pipeline")):
                    print(line[:200], flush=True)
            seen = len(lines)
            time.sleep(10)
    except (KeyboardInterrupt, SystemExit):
        smoke.stop(proc)
        print("[canary] stopped; the run was stopped with it", flush=True)
        raise
    return proc.returncode


# What the run's agents write (the query trees, and host_bootstrap's workload harnesses of every engine); everything
# else in the tree is the pipeline's, replaced by --rev's on a resume.
AGENT_OWNED = (":(exclude)accelerators", *(f":(exclude,glob){g}" for g in layout.harness_globs("*")))


def replace_tracked(tree: Path, source: Path) -> None:
    """The tree's pipeline-owned tracked files become those of `source` (a base tree, one commit): files the source
    dropped are removed; the agents' files, files the run itself changed and untracked artifacts stay."""
    def git_files(cwd: Path, *cmd: str) -> set[str]:
        return set(subprocess.run(["git", "-C", str(cwd), *cmd, "--", ".", *AGENT_OWNED], capture_output=True, text=True,
                                  check=True).stdout.split())

    changed = git_files(tree, "diff", "--name-only", "HEAD")
    kept = {name: (tree / name).read_bytes() for name in changed if (tree / name).is_file()}
    for name in git_files(tree, "ls-files") - git_files(source, "ls-files") - changed:
        (tree / name).unlink()
    archive = subprocess.Popen(["git", "-C", str(source), "archive", "HEAD", "--", ".", *AGENT_OWNED], stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(tree)], stdin=archive.stdout, check=True)
    if archive.wait():
        raise smoke.SmokeError(f"git archive of {source} failed")
    for name, data in kept.items():
        (tree / name).write_bytes(data)


def base_tree(args, fixture: dict, env: dict[str, str]) -> Path:
    return verus_run.base_tree(args.rev) if args.mode == "verus" else smoke.base_tree(args.rev, args.engine, fixture, env)


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("CLEAN_TREE_LIBRARY", "1")  # a canary starts with the repo's primitives (CLEAN_TREE_LIBRARY= for the empty skeleton)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workload", required=True)
    parser.add_argument("--models", type=Path, required=True, help="the models config under test")
    parser.add_argument("--engine", default="duckdb")
    parser.add_argument("--mode", choices=["cpp", "verus"], default="cpp", help="verus: the Verus pipeline (verus_run.py)")
    parser.add_argument("--rev", default="HEAD")
    parser.add_argument("--work", type=Path, default=None)
    parser.add_argument("--timeout", type=float, default=float(os.environ.get("ACCEL_CANARY_TIMEOUT_SEC", 12 * 3600)))
    parser.add_argument("--probe-models", action="store_true")
    parser.add_argument("--stage", default="all", help="run this stage only (e.g. optimization again, on --resume)")
    parser.add_argument("--until", default=None, help="pause after this stage; --resume continues")
    parser.add_argument("--resume", action="store_true",
                        help="continue the run in --work: everything but the agents' files is updated to --rev's clean tree first")
    args = parser.parse_args(argv)
    verus = args.mode == "verus"
    if verus and (args.until or args.probe_models or args.stage != "all"):
        parser.error("--until, --stage and --probe-models are for the C++ pipeline")
    try:
        for tool in ("bwrap", "codex", "git", "cmake", "rsync"):
            if not shutil.which(tool):
                raise smoke.EnvironmentUnavailable(f"{tool} is not installed")
        if verus:
            verus_run.check_tools()
        fixture = smoke.read_fixture(args.workload, "fixture.json")
        env = smoke.run_inputs(args.engine, fixture)
        key = api_key()
        work = args.work or CANARY_HOME / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        if args.resume:
            tree = work / "tree"
            replace_tracked(tree, base_tree(args, fixture, env))
            smoke.use_tree_databases(tree, fixture, env)
            smoke.run([*smoke.GIT, "add", "-A", "--", ".", *AGENT_OWNED], cwd=tree)
            smoke.run([*smoke.GIT, "commit", "-q", "--allow-empty", "-m", f"pipeline from {args.rev}"], cwd=tree)
            (work / "pipeline.log").replace(work / f"pipeline.{time.strftime('%H%M%S')}.log")
        else:
            work.mkdir(parents=True)
            tree = smoke.new_tree(base_tree(args, fixture, env), work, fixture, env)
    except (smoke.EnvironmentUnavailable, smoke.SmokeError, OSError) as exc:
        print(f"canary cannot run: {exc}", file=sys.stderr)
        return 2
    (tree / ".env").write_text(f"OPENROUTER_API_KEY={key}\n")
    (tree / ".env").chmod(0o600)
    inputs = work / "inputs"
    inputs.mkdir(exist_ok=True)
    models = inputs / "models.yaml"
    shutil.copyfile(args.models, models)
    config = tree / "pipeline/config/default.yaml"
    query = int(fixture["query"])
    pipeline = (verus_run.pipeline_args(args.workload, query, args.engine, models, config) if verus else
                smoke.pipeline_args(args.workload, query, args.engine, models, config, args.stage)
                + (["--until", args.until] if args.until else [])) + (["--resume"] if args.resume else [])
    launch = verus_run.launch if verus else smoke.launch
    print(f"[canary] {work}: tail -f {work / 'pipeline.log'}", flush=True)

    if args.probe_models and not args.resume:
        probe = smoke.launch(tree, work, env, probe_args(args.workload, query, args.engine, models),
                             data=(inputs,), log_name="models_probe.log")
        if run_to_end(probe, work / "models_probe.log", 1800):
            print((work / "models_probe.log").read_text()[-3000:])
            return 1
    proc = launch(tree, work, env, pipeline, data=(inputs,))
    rc = run_to_end(proc, work / "pipeline.log", args.timeout)
    python = tree / "pipeline/orchestrator/.venv/bin/python"
    subprocess.run([str(python), "-m", "accel_pipeline", "timeline", str(work)], env={**os.environ, "PYTHONPATH": str(tree / "pipeline/orchestrator")})
    if rc == 0 and not args.until:  # a paused run resumes in its instances
        smoke.teardown_instances(tree, args.engine, work / "state")
    print(f"[canary] exit {rc}; read {work / 'TIMELINE.md'} before a big run")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
