"""Preflight of the Verus pipeline (``accel check --mode verus``; the run's first stage runs the same checks).

Each check takes the run's ``VerusContext`` and returns what is wrong, every item saying what to do. They build
nothing: the runner and the sandbox probe come after them in the stage."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Callable

from accel_pipeline.config import make_model_id
from accel_pipeline.data import host_script
from accel_pipeline.verus import actions
from accel_pipeline.verus.context import VerusContext, check_query

INSTALL_VERUS = "run scripts/install_verus.sh, then export VERUS_BIN=<repo>/tools/verus/verus-x86-linux/verus"


def toolchain(ctx: VerusContext) -> list[str]:
    """The Verus binary runs (it needs its pinned Rust toolchain), and cargo can build sql2verus."""
    verus = Path(str(ctx.setting("verus_bin") or ""))
    problems = []
    if not verus.is_file():
        problems.append(f"no Verus binary at {verus or '(VERUS_BIN unset)'}: {INSTALL_VERUS}")
    else:
        proc = subprocess.run([str(verus), "--version"], capture_output=True, text=True)
        if proc.returncode:
            problems.append(f"{verus} --version failed ({proc.stderr.strip()[-200:]}): its Rust toolchain is probably not "
                            f"installed; {INSTALL_VERUS}")
    if not shutil.which("cargo"):
        problems.append("cargo is not installed (sql2verus is built with it): https://rustup.rs")
    return problems


def runner(ctx: VerusContext) -> list[str]:
    """The engine's Verus kit runner implements every mode the pipeline's gates call."""
    missing = [mode for mode in actions.RUNNER_MODES if mode not in ctx.runner_modes]
    return [f"the {ctx.engine} backend's Verus kit runner ({ctx.runner_target}) lacks the modes {', '.join(missing)}: the "
            f"gates call them; an engine whose profile lists every mode has a complete runner to follow"] if missing else []


def agents(ctx: VerusContext) -> list[str]:
    """Codex and bubblewrap are installed and the sandbox hides everything but the run's mounts."""
    problems = [f"{tool} is not installed" for tool in ("codex", "bwrap") if not shutil.which(tool)]
    if not problems and Path(str(ctx.setting("verus_bin"))).is_file() and str(ctx.setting("sandbox", "bwrap")) == "bwrap":
        probe = actions.sandbox_selfcheck(ctx)
        if not probe["ok"]:
            problems.append(f"the agent sandbox leaks or lacks something: visible={probe['visible']} "
                            f"missing={probe['missing']} {probe['stderr'][-500:]}")
    return problems


def inputs(ctx: VerusContext) -> list[str]:
    """The query, schema and databases exist, the query's parameters agree with its domain, the engine has a host."""
    problems = []
    for what, path in (("query SQL ($n parameters)", ctx.query_sql), ("schema", ctx.schema_sql),
                       ("test database", ctx.test_db), ("bench database", ctx.bench_db)):
        if not path or not Path(path).exists():
            problems.append(f"{what}: {path or '(unset)'} not found (the workload's databases are set by the environment "
                            f"variables its workload.yaml names under `datasets:`, default ACCEL_<BENCH>_DB / ACCEL_<BENCH>_TEST_DB)")
    if not host_script(ctx.root, ctx.engine).is_file():
        problems.append(f"engine {ctx.engine}: no backends/{ctx.engine}/host.sh")
    if not problems and (why := check_query(ctx)):
        problems.append(why)
    return problems


def models(cfg, model_config) -> list[str]:
    """Every agent step of the pipeline resolves to a model, and the provider key is there."""
    problems = []
    for stage in actions.STAGE_TOOLS:
        try:
            make_model_id(stage, cfg, model_config)
        except (KeyError, ValueError, RuntimeError) as exc:
            problems.append(f"stage {stage}: {exc}")
    return problems


CHECKS: dict[str, Callable[[VerusContext], list[str]]] = {"toolchain": toolchain, "runner": runner, "inputs": inputs, "agents": agents}

EXECUTING_CHECKS = ("agents",)  # they start sandboxes: a dry run skips them
