"""Stages of the Verus accelerator pipeline (``--mode verus``).

    preflight     seeds and inputs present; the workspace (clean room)
    spec          freeze A: the spec from the SQL alone; faithfulness audit
    analysis      aux-state design + declared kernel inputs (q.inputs); critic
    freeze        freeze B: obligations, store adapter, C ABI (generated);
                  obligations faithfulness audit
    tests         adversarial tests (frozen before the kernel exists)
    glue          the host glue (an agent writes it; trusted): build, contract
                  check against the declared inputs, glue audit; frozen
    kernel        the kernel and its proofs
    integration   frozen tests on the Verus global store; the tests' fault self-check
    optimization  A/B loop on the Verus global store (the stop rule below)
    audit         trusted base, leaks, C++-store compatibility, report

Hard gates are correctness and trust only.  Scaling is guidance in the
prompts (contracts/scale_principles.md).  Every agent step is the core's codex
exec step (``accel_pipeline.agent``) in the workspace's clean room, its usage
logged to the run log (``accel_pipeline.runlog``).

Prompts are ``prompts/verus/<name>.md``, rendered with this module's own
context (never the C++ pipeline's ``build_prompt_context``, which carries C++
accelerator context).  ``{{name}}`` substitutes a variable, ``{{include:path}}``
inlines ``prompts/verus/<path>``, ``{{file:glob}}`` pastes workspace files.

Testing without an LLM: ``ACCEL_VERUS_REPLAY=<dir>`` replays ``<dir>/<stage>/``
instead: its ``files/`` tree is copied over the workspace and ``final.txt`` is
the agent's final message (``<stage>_<n>`` for the n-th call of a stage, when
present).
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import math
import os
import random
import re
import shutil
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from accel_pipeline.agent import StageRunRequest, create_agent_backend
from accel_pipeline.config import make_model_id, read_json
from accel_pipeline.runlog import log_stage_complete, log_stage_start, step_usage
from accel_pipeline.verus import STAGES, actions, summary, watch
from accel_pipeline.verus.checks import CHECKS, EXECUTING_CHECKS
from accel_pipeline.verus.context import (
    Draw,
    IGNORED_WORKLOAD_FIELDS,
    VerusContext,
    build_context,
    check_query,
    create_workspace,
    draw_summary,
    kernel_differs,
    new_draw,
    refresh_prooflib,
    restore_kernel,
    snapshot_kernel,
)

_STATE_LOCK = threading.RLock()



_TRANSIENT = re.compile(r"\b(402|429|500|502|503|504|529)\b|Payment Required|rate.?limit|overloaded|temporarily|unavailable|"
                        r"stream (error|disconnected)|connection (reset|refused|closed)",
                        re.I)


class PipelineStop(RuntimeError):
    """The run cannot continue (reason in the message; state is saved)."""


@dataclass
class VerusState:
    stage: str = "preflight"
    frozen: dict[str, str] = field(default_factory=dict)
    tests_hash: str = ""
    tests_session: str = ""  # the tests agent's codex session (the design-targeted delta resumes it)
    kernel_session: str = ""  # the kernel agent's codex session (gate failures go back to it)
    kernel_restarts: int = 0  # fresh, simpler kernels after a design proved too hard to prove
    proof: dict[str, int] = field(default_factory=dict)  # fix_rounds, advisor_consults, stall_escalations, published_lines
    stage_seconds: dict[str, float] = field(default_factory=dict)  # wall per stage (and kernel phase), summed over resumes
    done: list[str] = field(default_factory=list)  # stages already run inside an earlier parallel group
    opt: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @staticmethod
    def path(ctx: VerusContext) -> Path:
        return ctx.art / "verus_state.json"

    @classmethod
    def load(cls, ctx: VerusContext) -> "VerusState":
        p = cls.path(ctx)
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        return cls()

    def save(self, ctx: VerusContext) -> None:
        ctx.art.mkdir(parents=True, exist_ok=True)
        self.path(ctx).write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")


@dataclass
class AgentResult:
    ok: bool
    final_text: str
    seconds: float
    error: str = ""
    session_id: str = ""  # the codex session (resume it to continue with its context)
    timed_out: bool = False
    stalled: str = ""  # the proof watchdog ended the step: the obligations that would not move


_calls: dict[str, int] = {}  # per stage: the n-th call names its prompt file


@dataclass
class Run:
    """What every stage needs."""

    ctx: VerusContext
    state: VerusState
    workload: dict[str, Any]
    pipeline_config: Any
    model_config: Any
    model_overrides: dict[str, str]
    dry_run: bool
    tests_settled: threading.Event = field(default_factory=threading.Event)  # the tests stage finished or failed
    tests_delta_settled: threading.Event = field(default_factory=threading.Event)  # the design-targeted tests were added, or not
    opt_deadline: float = 0.0  # epoch seconds: the optimization stage's budget ends (0: not optimizing)

    @contextlib.contextmanager
    def timed(self, key: str):
        started = time.monotonic()
        try:
            yield
        finally:
            with _STATE_LOCK:
                self.state.stage_seconds[key] = round(self.state.stage_seconds.get(key, 0.0) + time.monotonic() - started, 1)
                self.state.save(self.ctx)

    def count(self, key: str) -> None:
        with _STATE_LOCK:
            self.state.proof[key] = self.state.proof.get(key, 0) + 1
            self.state.save(self.ctx)

    def agent(self, stage: str, prompt: str, task: str, extra: dict[str, str] | None = None,
              timeout_sec: int | None = None, resume: str = "", tolerate_timeout: bool = False,
              watch_proofs: bool = False, watch_commit: bool = False):
        """`tolerate_timeout`: a step that runs out of time returns (its work is then judged by
        the gates, and its session can be continued) instead of stopping the pipeline.
        `watch_proofs`, `watch_commit`: the proof / analysis-commit watchdog (verus/watch.py) may end the step;
        it returns like a timeout."""
        retries = int(self.ctx.setting("agent_retries", 2))
        for attempt in range(retries + 1):
            res = self._turn(stage, prompt, task, extra, timeout_sec, resume, watch_proofs, watch_commit)
            if res.ok or res.timed_out or attempt == retries or not _TRANSIENT.search(res.error or ""):
                break
            # a provider hiccup (rate limit, overload, dropped stream): wait, then the same
            # step again (a session that got going is continued, not restarted)
            resume = res.session_id or resume
            self.note(f"{stage}: transient agent failure, retry {attempt + 1}/{retries}: {res.error[:200]}")
            # out of provider credits (402) waits longer: room for a top-up or in-flight requests to settle
            time.sleep((900 if "402" in (res.error or "") else 120) * (attempt + 1))
        if res.stalled:
            self.count("stall_escalations")
            self.note(f"{stage}: ended by its milestone watchdog: {res.stalled.splitlines()[0][:160]}")
            return res
        if not res.ok and res.timed_out and tolerate_timeout:
            self.note(f"{stage}: the step ran out of time; judging what it left")
            return res
        if not res.ok:
            raise PipelineStop(f"{stage} agent failed: {res.error[:2000]}")
        return res

    def _turn(self, stage: str, prompt: str, task: str, extra: dict[str, str] | None, timeout_sec: int | None,
              resume: str, watch_proofs: bool = False, watch_commit: bool = False) -> AgentResult:
        """One codex exec step (stage name ``verus_*``) in the workspace; `resume`: continue that session with
        `task` as the next message (the prompt file is not re-sent: pass prompt="")."""
        ctx = self.ctx
        _calls[stage] = n = _calls.get(stage, 0) + 1
        if not self.dry_run:  # the workspace's proof library copy: with everything published so far
            try:
                refresh_prooflib(ctx)
            except OSError:
                pass
        text = render(ctx, prompt, extra) if prompt else ""
        pdir = ctx.art / "prompts"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / f"{stage}_{n}.md").write_text(f"{text}\n\n## Task\n\n{task}\n", encoding="utf-8")
        if self.dry_run:
            return AgentResult(True, "(dry run)", 0.0)
        if replay := os.environ.get("ACCEL_VERUS_REPLAY"):
            return _replay(ctx, Path(replay) / f"{stage}_{n}", Path(replay) / stage)

        # codex works in the workspace; its CODEX_HOME (and MCP launcher) stay the pipeline's
        cfg = self.pipeline_config
        codex_home = Path(getattr(cfg, "codex_home", None) or Path(ctx.pipeline_root) / ".codex")
        mc = self.model_config
        if mc.codex_compact_prompt_file:  # the agent's root is the workspace; the prompt is the tree's
            mc = dataclasses.replace(mc, codex_compact_prompt_file=str(ctx.root / mc.codex_compact_prompt_file))
        if timeout_sec:
            mc = dataclasses.replace(mc, codex_timeout_sec=int(timeout_sec))
        os.environ["ACCEL_VERUS_CONTEXT"] = str(ctx.save())
        os.environ["ACCEL_PIPELINE_MODE"] = "verus"
        model_id = make_model_id(stage, cfg, mc, self.model_overrides)
        workload = {"benchmark_name": ctx.benchmark, "engine_name": ctx.engine}
        log_stage_start(ctx.root, ctx.query, workload, stage=stage, model_id=model_id)
        sandboxed = str(ctx.setting("sandbox", "bwrap")) == "bwrap"
        backend = create_agent_backend(
            pipeline_config=dataclasses.replace(cfg, repo_root=ctx.ws, codex_home=codex_home), model_config=mc,
            query=ctx.query, stage=stage, workload_name=ctx.workload_name, art_dir=ctx.art,
            command_prefix=actions.sandbox_prefix(ctx) if sandboxed else [])
        if sandboxed:
            backend.task_dir = Path(ctx.run_dir) / "tmp"
        if watch_proofs or watch_commit:
            backend.stall_watch = watch.ProofStallClock(ctx) if watch_proofs else watch.CommitClock(ctx)
        t0, started = time.monotonic(), time.time()
        try:
            result = backend.run_stage(StageRunRequest(
                stage=stage, instructions=text, user_message=task, agent_name=f"accel_{stage}", model_id=model_id,
                agent_model=model_id, max_turns=10_000, metadata={"resume_session_id": resume} if resume else {}))
        finally:
            if watch_proofs or watch_commit:
                watch.end_turn(ctx)
        use = step_usage(codex_home, result, model_id, started, ctx.setting("pricing", {}))
        log_stage_complete(ctx.root, ctx.query, workload, stage=stage, model_id=model_id, backend=result.backend,
                           duration_ms=result.metadata.get("duration_ms"), usage=use)
        (pdir / f"{stage}_{n}.out.txt").write_text(result.final_text or result.error or "", encoding="utf-8")
        stalled = str(result.metadata.get("stop_detail") or "") if result.metadata.get("stop_reason") == "no_progress" else ""
        return AgentResult(result.status == "finished", result.final_text or "", round(time.monotonic() - t0, 1),
                           result.error or "", str(result.metadata.get("session_id") or ""),
                           bool(result.metadata.get("timed_out")), stalled)

    def note(self, msg: str) -> None:
        with _STATE_LOCK:
            print(f"[verus] {msg}", flush=True)
            self.state.notes.append(f"{time.strftime('%H:%M:%S')} {msg}")
            self.state.save(self.ctx)

    def save(self) -> None:
        with _STATE_LOCK:
            self.state.save(self.ctx)

    def parallel(self, jobs: dict[str, Any]) -> None:
        """Run independent jobs (name -> fn(run)) concurrently; then raise the first failure."""
        if self.dry_run or len(jobs) == 1 or not self.ctx.setting("parallel_stages", True):
            for fn in jobs.values():
                fn(self)
            return
        self.note("in parallel: " + ", ".join(jobs))
        errors: dict[str, BaseException] = {}
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = {pool.submit(fn, self): name for name, fn in jobs.items()}
            for fut in as_completed(futures):
                name = futures[fut]
                exc = fut.exception()
                if exc is not None:
                    errors[name] = exc
                    self.note(f"{name} failed: {str(exc)[:300]}")
                else:
                    self.note(f"{name} done")
        for name in jobs:  # report in stage order
            if name in errors:
                exc = errors[name]
                raise exc if isinstance(exc, PipelineStop) else PipelineStop(f"{name}: {exc!r}")

    def mark_done(self, *stages: str) -> None:
        with _STATE_LOCK:
            self.state.done = sorted(set(self.state.done) | set(stages))
            self.state.save(self.ctx)

    def already_done(self, stage: str) -> bool:
        if stage in self.state.done:
            self.note(f"{stage}: already done (ran in parallel with an earlier stage)")
            return True
        return False

    def gate(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        actions.write_result(self.ctx, name, data)
        return data


# ───────────────────────────── prompts ─────────────────────────────


def render(ctx: VerusContext, prompt: str, extra: dict[str, str] | None = None) -> str:
    base = Path(ctx.pipeline_root) / "prompts" / "verus"
    variables = {
        "query": str(ctx.query),
        "benchmark": ctx.benchmark,
        "accel_id": ctx.accel_id,
        "crate": ctx.crate,
        "ffi_prefix": ctx.ffi_prefix,
        "workspace": ctx.workspace,
        **(extra or {}),
    }
    if "{{completed_kernels}}" in (base / prompt).read_text(encoding="utf-8") or any(
            "{{completed_kernels}}" in p.read_text(encoding="utf-8") for p in (base / "shared").glob("*.md")):
        variables.setdefault("completed_kernels", completed_kernels(ctx))

    def expand(text: str, depth: int = 0) -> str:
        def inc(m: re.Match[str]) -> str:
            path = base / m.group(1).strip()
            return expand(path.read_text(encoding="utf-8"), depth + 1) if depth < 4 and path.is_file() else m.group(0)

        text = re.sub(r"\{\{include:([^}]+)\}\}", inc, text)
        text = re.sub(r"\{\{(\w+)\}\}", lambda m: variables.get(m.group(1), m.group(0)), text)
        return re.sub(r"\{\{file:([^}]+)\}\}", lambda m: inline_files(ctx, m.group(1).strip()), text)

    return expand((base / prompt).read_text(encoding="utf-8"))


def completed_kernels(ctx: VerusContext) -> str:
    """The other queries' kernels in this tree that verified fully (the shared verified-crates list),
    with their modules and, when audited, their measured speed: proven code to learn from or lift
    into the shared proof library."""
    cache = actions._verified_cache(ctx)
    data = json.loads(cache.read_text()) if cache.is_file() else {}
    notes = read_json(Path(ctx.pipeline_root) / "verus" / "kernel_notes.json")  # reviewers' notes per crate
    rows = []
    for crate_dir, digest in sorted(data.items()):
        d = Path(crate_dir)
        if (d.resolve() == Path(ctx.crate_dir).resolve() or not d.is_dir() or actions._crate_hash(d) != digest
                or not d.resolve().is_relative_to(Path(ctx.root).resolve())):
            continue  # this query, gone, changed since it verified, or another tree's (the cache is shared)
        name = d.parent.name
        mods = [f"{p.name} ({sum(1 for _ in p.open(encoding='utf-8'))} lines)"
                for p in sorted((d / "src").glob("*.rs")) if not p.name.startswith("gen_") and p.name != "lib.rs"]
        speed = ""
        q = re.search(r"q(\d+)", name)
        if q:
            rep = Path(ctx.pipeline_root) / "artifacts" / ctx.benchmark / f"q{q.group(1)}" / \
                f"verus_{ctx.benchmark}_q{q.group(1)}_aux" / "audit_report.json"
            if rep.is_file():
                try:
                    b = json.loads(rep.read_text()).get("bench_verus") or {}
                    mixes = ", ".join(f"{m['write_fraction']:g}: {m['speedup']:.1f}x" for m in b.get("mixes", []))
                    speed = f"; audited on the iteration dataset: reads {b.get('read_speedup', 0):.1f}x, write mixes {mixes}"
                except (ValueError, KeyError, TypeError):
                    pass
        note = f"\n  review: {notes[name]}" if name in notes else ""
        rows.append(f"* `{name}`: {d / 'src'}{speed}\n  modules: {', '.join(mods) or '(kernel.rs only)'}{note}")
    return "\n".join(rows) or "(none yet)"


INLINE_LIMIT = 60_000  # characters per inlined file


def inline_files(ctx: VerusContext, pattern: str) -> str:
    """`{{file:<path or glob>}}`: the workspace file(s) pasted into the prompt, so a
    reviewer has its material in one message instead of reading it piece by piece."""
    paths = sorted(p for p in ctx.ws.glob(pattern) if p.is_file()) if any(c in pattern for c in "*?[") \
        else [ctx.ws / pattern]
    out = []
    for path in paths:
        rel = path.relative_to(ctx.ws) if path.is_relative_to(ctx.ws) else path
        if not path.is_file():
            out.append(f"`{rel}`: (not present)")
            continue
        body = path.read_text(encoding="utf-8", errors="replace")
        if len(body) > INLINE_LIMIT:
            body = body[:INLINE_LIMIT] + f"\n... (truncated at {INLINE_LIMIT} characters; read the rest from the file)"
        lang = {".rs": "rust", ".sql": "sql", ".json": "json", ".cpp": "cpp", ".hpp": "cpp", ".h": "c",
                ".md": "markdown"}.get(path.suffix, "")
        out.append(f"`{rel}`:\n\n```{lang}\n{body.rstrip()}\n```")
    return "\n\n".join(out) if out else f"`{pattern}`: (no files)"


def json_block(text: str) -> dict[str, Any] | None:
    """The last ```json block (or bare {...} line) of an agent's final message."""
    blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text or "", re.S)
    for b in reversed(blocks):
        try:
            return json.loads(b)
        except json.JSONDecodeError:
            continue
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def agent_json(path: Path, res: AgentResult) -> dict[str, Any]:
    """The JSON file an agent was asked to write; if it does not parse, the JSON of the agent's final message
    (written back, so later readers see it)."""
    data = read_json(path)
    if not data and (data := json_block(res.final_text) or {}):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def _replay(ctx: VerusContext, numbered: Path, plain: Path) -> AgentResult:
    d = numbered if numbered.is_dir() else plain
    if not d.is_dir():
        return AgentResult(True, "", 0.0)
    files = d / "files"
    if files.is_dir():
        for p in files.rglob("*"):
            if p.is_file():
                dst = ctx.ws / p.relative_to(files)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
    final = d / "final.txt"
    return AgentResult(True, final.read_text(encoding="utf-8") if final.is_file() else "", 0.0)


def _brief(d: dict[str, Any], n: int = 6000) -> str:
    return json.dumps(d, indent=2)[:n]


# ───────────────────────────── stages ─────────────────────────────


def preflight(r: Run) -> None:
    ctx = r.ctx
    problems = []
    if not r.dry_run:
        Path(ctx.build_dir).resolve().mkdir(parents=True, exist_ok=True)  # the tree's build-release links to build/
    for name, check in CHECKS.items():
        if r.dry_run and name in EXECUTING_CHECKS:
            continue
        started = time.monotonic()
        problems += check(ctx)
        r.note(f"preflight {name}: {'ok' if not problems else 'FAILED'} ({time.monotonic() - started:.1f}s)")
        if problems:
            break
    if not problems and not r.dry_run:
        built = actions.ensure_runner(ctx)  # the agents' SQL tool runs it from the first stage
        if not built["ok"]:
            problems.append(f"{ctx.runner_target} does not build: {built['error'][-500:]}")
        else:
            try:  # the test database takes the iteration dataset's keys (every test copy does)
                actions.drop_db(actions.db_copy(ctx, "test", "preflight_keys"))
            except RuntimeError as exc:
                problems.append(str(exc))
    if problems:
        raise PipelineStop("preflight: " + "; ".join(problems))
    ignored = [k for k in IGNORED_WORKLOAD_FIELDS if r.workload.get(k)]
    if ignored:
        r.note(f"ignored under --mode verus (C++ pipeline context): {', '.join(ignored)}")
    create_workspace(ctx, r.workload, measure=not r.dry_run)
    if not r.dry_run:
        actions.sql2verus_bin(ctx)
    r.note(f"workspace {ctx.workspace}; crate {ctx.crate}; accelerator {ctx.accel_id}")


def spec(r: Run) -> None:
    res = actions.freeze_spec(r.ctx)
    if not res["ok"]:
        raise PipelineStop(f"sql2verus refused the query: {res['error']}")
    r.state.save(r.ctx)
    key = _spec_audit_key(r.ctx)
    reused = _reused_spec_audit(r.ctx, key) if r.ctx.setting("stages.reuse_spec_audit", True) else None
    # The audit reads only the SQL and the spec; the tests are black-box on the query, the schema and the data
    # (the design does not change what they check). They run while the analysis does.
    jobs: dict[str, Any] = {"analysis": _analysis_and_mark, "tests": _tests_and_mark}
    if reused is None:
        jobs["spec_audit"] = lambda run: _spec_audit(run, key)
    else:
        (r.ctx.ws / "analysis").mkdir(parents=True, exist_ok=True)
        (r.ctx.ws / "analysis" / "spec_audit.json").write_text(json.dumps(reused, indent=2), encoding="utf-8")
        r.note("spec audit reused: an accepted audit of this exact SQL, schema and generated spec")
    todo = {name: fn for name, fn in jobs.items() if name not in r.state.done}
    if todo:
        r.parallel(todo)


def _tests_and_mark(r: Run) -> None:
    try:
        _tests(r)
        r.mark_done("tests")
    finally:
        r.tests_settled.set()


def _analysis_and_mark(r: Run) -> None:
    _analysis(r)
    r.mark_done("analysis")


def _spec_audit(r: Run, key: str) -> None:
    res = r.agent("verus_spec_audit", "01_spec_audit.md",
                  "Audit spec/gen_spec.rs against query/query.sql; write analysis/spec_audit.json.")
    if r.dry_run:
        return
    audit = agent_json(r.ctx.ws / "analysis" / "spec_audit.json", res)
    if audit.get("verdict") != "ok":
        raise PipelineStop("the spec does not mean what the SQL means (sql2verus must be fixed, not the spec): "
                           + json.dumps(audit.get("issues") or audit)[:3000])
    _record_spec_audit(r.ctx, key, audit)


def _spec_audit_store(ctx: VerusContext) -> Path:
    return Path(ctx.pipeline_root) / "verus" / "spec_audits.jsonl"


def _spec_audit_key(ctx: VerusContext) -> str:
    """The spec audit judges exactly these: the SQL, the schema, the generated spec."""
    h = hashlib.sha256()
    for rel in ("query/query.sql", "query/schema.sql", "spec/gen_spec.rs"):
        h.update(rel.encode() + b"\0" + (ctx.ws / rel).read_bytes() + b"\0")
    return h.hexdigest()


def _reused_spec_audit(ctx: VerusContext, key: str) -> dict[str, Any] | None:
    store = _spec_audit_store(ctx)
    if not store.is_file():
        return None
    for line in reversed(store.read_text(encoding="utf-8").splitlines()):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("key") == key and (rec.get("audit") or {}).get("verdict") == "ok":
            return {**rec["audit"], "reused_from": rec.get("run", "")}
    return None


def _record_spec_audit(ctx: VerusContext, key: str, audit: dict[str, Any]) -> None:
    store = _spec_audit_store(ctx)
    store.parent.mkdir(parents=True, exist_ok=True)
    with store.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"key": key, "run": f"{ctx.workload_name} q{ctx.query} {time.strftime('%Y-%m-%d %H:%M')}",
                             "audit": audit}) + "\n")


REVISE_MESSAGE = """Your work did not pass yet:

{feedback}

Revise it (same files, same rules as before), check it with your tools, and end with the same kind
of summary as before."""


def _round(r: Run, stage: str, prompt: str, task: str, feedback: str, sid: str,
           extra: dict[str, str] | None = None, commit: bool = False) -> str:
    """One round of a write-check loop: the full prompt the first time; after a failed
    check, the feedback goes to the same agent session (its context kept).  Returns the
    session id."""
    if sid and feedback:
        res = r.agent(stage, "", REVISE_MESSAGE.format(feedback=feedback), resume=sid, watch_commit=commit)
    else:
        res = r.agent(stage, prompt, task, {**(extra or {}), "feedback": feedback or "(none: first round)"},
                      watch_commit=commit)
    return res.session_id or sid


def analysis(r: Run) -> None:
    if r.already_done("analysis"):
        return
    _analysis(r)


def _analysis(r: Run) -> None:
    ctx = r.ctx
    revisions = int(ctx.setting("stages.analysis_revisions", 1))
    task = "Design the aux state and write analysis/analysis.json and inputs/q.inputs."
    feedback, sid = "", ""
    for round_ in range(revisions + 1):
        sid = _round(r, "verus_analysis", "02_analysis.md", task, feedback, sid, commit=True)
        if r.dry_run:
            return
        check = r.gate("check_inputs", actions.check_inputs(ctx))
        if not check["ok"]:
            feedback = f"sql2verus refused inputs/q.inputs:\n{check['error']}"
            continue
        res = r.agent("verus_critic", "02b_critic.md", "Review the analysis; write analysis/critique.json.")
        crit = agent_json(ctx.ws / "analysis" / "critique.json", res)
        failed = _failed_checks(crit)
        _write_critic_notes(ctx, crit, left=failed if round_ == revisions else [])
        if not failed or round_ == revisions:
            r.note(f"analysis accepted after {round_ + 1} round(s) (critic: {crit.get('verdict', '?')}"
                   + (f"; blocking checks left: {[c.get('id') for c in failed]}" if failed else "") + ")")
            return
        feedback = ("The critic found blocking failures. Fix each one by editing only the parts of the design it names "
                    "(verus_update_analysis, and inputs/q.inputs if they change); keep the rest. Do not redesign unless a "
                    "failure shows the selected design itself is wrong, and start no new explorations:\n"
                    + json.dumps(failed, indent=2))
        if crit.get("estimates"):
            feedback += "\nIts production-scale estimates of your design:\n" + json.dumps(crit["estimates"], indent=2)
    raise PipelineStop(f"analysis: inputs still refused after {revisions + 1} rounds: {feedback[:2000]}")


def _failed_checks(review: dict[str, Any]) -> list[dict[str, Any]]:
    """A checklist review's blocking failures: failed checks not marked `"blocking": false` (whatever the verdict says)."""
    return [c for c in (review.get("checks") or []) if isinstance(c, dict) and c.get("ok") is False and c.get("blocking") is not False]


def _write_critic_notes(ctx: VerusContext, review: dict[str, Any], left: list[dict[str, Any]]) -> None:
    """analysis/critic_notes.md: what the critic found that did not send the design back (non-blocking failures, and
    blocking ones still open after the last revision), for the kernel agent."""
    notes = [c for c in (review.get("checks") or []) if isinstance(c, dict) and c.get("ok") is False and c not in _failed_checks(review)]
    lines = [f"- {c.get('id')}: {c.get('case', '')} Suggested: {c.get('suggestion', '')}" for c in [*notes, *left]]
    path = ctx.ws / "analysis" / "critic_notes.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8") if lines else path.unlink(missing_ok=True)


def freeze(r: Run) -> None:
    if not r.dry_run:
        res = actions.freeze_inputs(r.ctx)
        if not res["ok"]:
            raise PipelineStop(f"freeze B failed: {res['error']}")
        r.state.frozen = res["hashes"]
        r.save()
        r.note(f"frozen: {', '.join(sorted(r.state.frozen))}")

    def audit(run: Run) -> None:
        issues = _obligations_audit(run)
        if issues:
            raise PipelineStop("the generated obligations do not mean what the declared inputs say "
                               "(sql2verus must be fixed): " + issues)
        run.mark_done("obligations_audit")

    def glue_job(run: Run) -> None:
        _glue(run)
        run.mark_done("glue")

    # independent after freeze B: they read the frozen inputs / header, write different dirs
    jobs = {"obligations_audit": audit, "tests": _tests_and_mark, "tests_delta": _tests_delta_and_mark, "glue": glue_job}
    # on resume, skip what an earlier attempt of this group already finished
    todo = {name: fn for name, fn in jobs.items() if name not in r.state.done}
    for name in jobs.keys() - todo.keys():
        r.note(f"{name}: already done")
    if todo:
        r.parallel(todo)


def _obligations_audit(r: Run) -> str:
    """The obligations' faithfulness audit; '' if they are faithful."""
    res = r.agent("verus_obligations_audit", "01b_obligations_audit.md",
                  "Audit frozen/gen_obligations.rs against inputs/q.inputs; write analysis/obligations_audit.json.")
    if r.dry_run:
        return ""
    audit = agent_json(r.ctx.ws / "analysis" / "obligations_audit.json", res)
    return "" if audit.get("verdict") == "ok" else json.dumps(audit.get("issues") or audit)[:3000]


DELTA_TASK = """The design is now fixed: `inputs/q.inputs` declares its scans, rescans and deltas. Read it and add only
the tests aimed at it: a write that makes each declared rescan run (on the keys it is keyed by, including keys that
enter and leave), and the edge cases of each declared delta (the rows and columns it drops or keeps, duplicates,
key changes). Existing files stay as they are (the tests only grow); new files go after the existing ones and follow
the same rules. Check them with `verus_validate_tests`, then stop."""


def _tests_delta_and_mark(r: Run) -> None:
    try:
        if "tests" not in r.state.done:  # the tests are being written in this same group (a resume)
            r.tests_settled.wait()
        if "tests" not in r.state.done:
            return
        _tests_delta(r)
        r.mark_done("tests_delta")
    finally:
        r.tests_delta_settled.set()


def _tests_delta(r: Run) -> None:
    """After freeze B: the tests agent (its own session, so its context of the query is kept) adds the cases that
    target the declared inputs; the same validation gate runs. Tests only grow; a delta that does not validate
    after one repair round is dropped, leaving the validated tests."""
    ctx = r.ctx
    tests_dir = ctx.ws / "tests"
    old = {p.relative_to(tests_dir): p.read_bytes() for p in tests_dir.rglob("*") if p.is_file()} if not r.dry_run else {}
    sid, feedback = r.state.tests_session, ""
    r.note("design-targeted tests: adding")
    for attempt in range(2):
        if sid:
            res = r.agent("verus_tests", "", feedback and REVISE_MESSAGE.format(feedback=feedback) or DELTA_TASK, resume=sid)
        else:
            res = r.agent("verus_tests", "03e_tests_delta.md", DELTA_TASK)
        sid = res.session_id or sid
        if r.dry_run:
            return
        for p in [p for p in tests_dir.rglob("*") if p.is_file()]:  # tests only grow
            rel = p.relative_to(tests_dir)
            if rel in old and p.read_bytes() != old[rel]:
                p.write_bytes(old[rel])
        v = r.gate("validate_tests", actions.validate_tests(ctx))
        if v["ok"]:
            r.state.tests_hash = actions.tree_hash(tests_dir)
            r.save()
            added = len([p for p in tests_dir.rglob("*") if p.is_file()]) - len(old)
            r.note(f"design-targeted tests added: {added} file(s); {v.get('params')} parameter tuples, {v.get('txns')} transactions")
            return
        feedback = "verus_validate_tests failed:\n" + _brief(v, 4000)
    for p in [p for p in tests_dir.rglob("*") if p.is_file() and p.relative_to(tests_dir) not in old]:
        p.unlink()  # the delta never validated: back to the validated tests
    for rel, data in old.items():
        (tests_dir / rel).write_bytes(data)
    r.note("design-targeted tests dropped: they did not validate; the tests stay as validated before")


def tests(r: Run) -> None:
    if r.already_done("tests"):
        return
    _tests(r)


def _tests(r: Run) -> None:
    ctx = r.ctx
    feedback, sid = "", ""
    for _ in range(3):
        sid = _round(r, "verus_tests", "03_tests.md", "Write the adversarial tests in tests/.", feedback, sid)
        if r.dry_run:
            return
        r.note(f"random parameter sets added to the tests: {actions.add_random_params(ctx)}")
        v = r.gate("validate_tests", actions.validate_tests(ctx))
        if v["ok"]:
            r.state.tests_hash = actions.tree_hash(ctx.ws / "tests")
            r.state.tests_session = sid
            r.save()
            r.note(f"tests frozen: {v.get('params')} parameter tuples, {v.get('txns')} transactions")
            return
        feedback = "verus_validate_tests failed:\n" + _brief(v, 4000)
    raise PipelineStop(f"tests do not run on the database: {feedback[:2000]}")


def glue(r: Run) -> None:
    if r.already_done("glue"):
        return
    _glue(r)


def _glue(r: Run) -> None:
    ok, why = _write_glue(r, "Write the host glue in glue/glue.cpp.")
    if not ok:
        raise PipelineStop(why)
    if not r.dry_run:
        r.state.frozen.update(actions.glue_hashes(r.ctx))
        r.save()
        r.note("glue frozen: it builds, delivers the declared inputs, and passed its audit")


def _write_glue(r: Run, task: str) -> tuple[bool, str]:
    """The glue agent writes glue/; then build, contract check, glue audit (with fix rounds)."""
    ctx = r.ctx
    feedback, sid = "", ""
    rounds = int(ctx.setting("stages.glue_fix_rounds", 3))
    for k in range(rounds + 1):
        sid = _round(r, "verus_glue", "03c_glue.md", task, feedback, sid)
        if r.dry_run:
            r.agent("verus_glue_audit", "03d_glue_audit.md", "(dry run)")
            return True, ""
        b = r.gate("glue_build", actions.build_runner(ctx))
        if not b["ok"]:
            feedback = "The glue does not build:\n" + _brief(b, 6000)
            continue
        if "tests" not in r.state.done:  # the contract check replays the frozen tests' transactions
            r.tests_settled.wait()
        if "tests_delta" not in r.state.done:
            r.tests_delta_settled.wait()
        c = r.gate("glue_contract", actions.glue_contract(ctx))
        if not c["ok"]:
            feedback = "The glue contract check failed (what the glue delivered vs the declared SQL):\n" + _brief(c, 6000)
            continue
        res = r.agent("verus_glue_audit", "03d_glue_audit.md", "Audit glue/glue.cpp; write analysis/glue_audit.json.")
        audit = agent_json(ctx.ws / "analysis" / "glue_audit.json", res)
        failed = _failed_checks(audit)
        if audit.get("verdict") == "ok" and not failed:
            return True, ""
        feedback = "The glue audit found problems:\n" + json.dumps(failed or audit.get("issues") or audit, indent=2)[:6000]
        r.note(f"glue round {k + 1}: {feedback.splitlines()[0]}")
    return False, f"the host glue fails its checks after {rounds + 1} rounds: {feedback[:2000]}"


def _kernel_gates(r: Run, *, snapshots_too: bool = False, proofs: bool = True) -> dict[str, Any]:
    ctx = r.ctx
    changed = actions.check_frozen(ctx, r.state.frozen, r.state.tests_hash)
    if changed:
        return {"ok": False, "stage": "frozen", "changed": changed,
                "error": "frozen files changed (restore them; the spec, generated files and tests are fixed)"}
    tb = actions.trusted_base(ctx)
    if not tb["ok"]:
        return {"ok": False, "stage": "trusted_base", **tb}
    b = actions.build_runner(ctx, proofs=proofs)
    if not b["ok"]:
        return b
    c = actions.correctness(ctx, snapshots_too=snapshots_too)
    c["stage"] = "tests"
    c["verified"] = b.get("verified")
    c["verify_seconds"] = b.get("verify_seconds")
    if c["ok"]:
        # correct on the small test data: now also fast enough on the iteration dataset (code first, and again once proved,
        # so a proof-driven rewrite cannot quietly make it slow)
        cost = r.gate("cost_check", actions.cost_check(ctx))
        if not cost["ok"]:
            return {**c, "ok": False, "stage": "cost", "cost": cost, "error": cost.get("error")}
        c["cost"] = cost
    return c


FIX_MESSAGE = """The gates failed after your last change (stage: {stage}). The failure:

{failure}

Fix it in crate/src (the frozen files, the glue and the tests stay as they are), check it with the
tools ({check}), and end with the same kind of summary as before. For proof failures: check the part you
changed first (verus_verify with file and function); contracts/proof_method.md maps each obligation to its standard proof and the verus_common lemmas;
work top-down from the failing top-level fact (build / apply / execute). Never stub out build / apply /
execute (e.g. an execute that always returns None) to make verification pass: the tests reject a kernel
that declines most reads."""


def _progress(gates: dict[str, Any]) -> tuple[int, int]:
    """How far a failing kernel is (larger is better): fewer failing gates' errors, then more
    verified.  A crate that does not compile (errors -1) ranks below every verifying one."""
    errors = int(gates.get("errors", -1) if gates.get("stage") == "verify" else 0)
    stage_rank = {"verify": 0, "build": 0, "tests": 1, "snapshots": 2, "cost": 3}.get(str(gates.get("stage")), 0)
    return (stage_rank, -(errors if errors >= 0 else 10**6), int(gates.get("verified") or 0))


ADVICE_MESSAGE = """Your fixes have not made progress for a few rounds, so a reviewer looked at the
problem afresh (it did not change any files). Its diagnosis and suggested approach:

{advice}

Weigh it against what you know (you have more context; it may be wrong in details), then fix the
kernel in crate/src. The current failure:

{failure}

Check it with the tools ({check}), and end with the same kind of summary as before."""


def _advice(r: Run, gates: dict[str, Any], why: str, proofs: bool, stuck: str = "") -> str:
    """A second opinion when fixes stall: a fresh reviewer (verus_kernel_advisor) diagnoses the failure and
    suggests an approach; it may not change the workspace (any change is undone).  `stuck`: what the
    proof watchdog saw (the obligations that would not move, and for how long)."""
    ctx = r.ctx
    snap = snapshot_kernel(ctx, "before_advice")
    try:
        res = r.agent("verus_kernel_advisor", "04d_kernel_advice.md", "Diagnose the failure; write analysis/kernel_advice.md.",
                      {"failure": _brief(gates, 12000) + (f"\n\n{stuck}" if stuck else ""),
                       "phase": "proofs" if proofs else "code (tests)"},
                      tolerate_timeout=True)
    finally:
        if kernel_differs(ctx, "before_advice"):
            r.note(f"{why}: the advisor changed files; undone")
        restore_kernel(ctx, "before_advice")
        shutil.rmtree(snap, ignore_errors=True)
    path = ctx.ws / "analysis" / "kernel_advice.md"
    text = path.read_text(encoding="utf-8") if path.is_file() else (res.final_text or "")
    return text.strip()[:8000]


def _fix_loop(r: Run, gates: dict[str, Any], rounds: int, *, snapshots_too: bool, why: str,
              session: tuple[str, str] = ("", ""), proofs: bool = True, watched: bool = False,
              stuck: str = "") -> dict[str, Any]:
    """Up to `rounds` fixes.  `session` = (stage, codex session id): the agent that wrote the
    code gets the failure as its next message (its context kept); without one, a fresh
    kernel-fix agent.

    A second opinion (verus_kernel_advisor, a fresh session) diagnoses the failure and its advice goes
    to the same agent, with `stages.escalation_extra_rounds` more rounds.  It comes after
    `stages.escalate_after_stalled_rounds` rounds in a row without progress (fewer errors, or more
    verified at the same count), and at once when the proof watchdog ended a turn (`watched`: the turns
    are watched; `stuck`: what ended the one before this loop), at most `stages.max_advisor_consults` times."""
    stage, sid = session
    stall_limit = int(r.ctx.setting("stages.escalate_after_stalled_rounds", 2))
    extra = int(r.ctx.setting("stages.escalation_extra_rounds", 2))
    max_consults = int(r.ctx.setting("stages.max_advisor_consults", 3))
    check = "verus_verify, verus_test" if proofs else "verus_test with proofs=false"
    best, stalled, consults, extended = _progress(gates), 0, 0, False
    advice = ""
    k = 0
    while True:
        if gates["ok"]:
            break
        due = (bool(stuck) and consults < max_consults) or (not consults and stalled >= stall_limit)
        if k >= rounds and not due:
            # out of rounds: a kernel still improving in its last round gets one more block of rounds, once
            if extended or stalled > 0:
                break
            extended, rounds = True, rounds + extra
            r.note(f"{why}: still improving after {k} rounds; {extra} more")
        if due:
            consults, rounds = consults + 1, rounds + extra
            r.count("advisor_consults")
            r.note(f"{why}: " + ("the proof watchdog ended the last step" if stuck else f"no progress in {stalled} rounds")
                   + f"; asking the advisor for a second opinion (+{extra} rounds)")
            advice = _advice(r, gates, why, proofs, stuck)
            stuck = ""
        k += 1
        r.count("fix_rounds")
        r.note(f"{why}: fix round {k}/{rounds} ({gates.get('stage')})" + (" [same session]" if sid else ""))
        failure = _brief(gates, 12000)
        if sid:
            msg = (ADVICE_MESSAGE.format(advice=advice, failure=failure, check=check) if advice
                   else FIX_MESSAGE.format(stage=gates.get("stage"), failure=failure, check=check))
            res = r.agent(stage, "", msg, resume=sid, tolerate_timeout=True, watch_proofs=watched)
            sid = res.session_id or sid
        else:
            res = r.agent("verus_kernel_fix", "04b_kernel_fix.md", "Make the kernel pass the gates.",
                          {"failure": failure + (f"\n\nA reviewer's diagnosis:\n{advice}" if advice else "")},
                          tolerate_timeout=watched, watch_proofs=watched)
        advice, stuck = "", res.stalled
        gates = r.gate("kernel_gates", _kernel_gates(r, snapshots_too=snapshots_too, proofs=proofs))
        now = _progress(gates)
        stalled, best = (0, now) if now > best else (stalled + 1, best)
    return gates


SIMPLER_NOTE = """This is a fresh start on the kernel. The previous attempt passed the tests but could not be proved
after its fix rounds and a reviewer's second opinion; it is archived ({archive}). Its last failure:

{failure}

Implement the state in analysis/analysis.json as plainly as possible, so that it can be proved:
* persistent maps keyed by tuples: the shared verified one in the proof library, or one proven in
  another query's kernel lifted into the library (see "Proven code in this tree"); when neither
  exists, a new generic one, published to the library. Not a vstd HashMap /
  Vec cloned per write (that is O(state) per transaction) and not a flat Vec searched linearly. No new
  custom hash tables, pages, dictionaries, compression, prefix-array encodings or multi-level bucket
  schemes unless the analysis requires one for a cost bound -- and then only that one, kept small;
* keep the analysis's read and write cost bounds: reads touch only what the query needs, writes only
  the keys they change;
* every structure's invariant is a sum (or count) over db, proved with contracts/proof_method.md's
  patterns: build = sum over the scans, apply = old + signed delta (bag_step at the same weight),
  execute = the sum over what it reads;
* small functions, each with its own lemma; prove one layer at a time (collections, build, apply,
  execute). Never stub out build / apply / execute."""


def _spec_counterexample(r: Run, gates: dict[str, Any]) -> str:
    """The kernel agent's report (analysis/spec_counterexample.md) that the frozen obligations admit no correct
    answer for some input, if a crate file it names verifies (the counterexample lemma); else ''."""
    report = r.ctx.ws / "analysis" / "spec_counterexample.md"
    if not report.is_file():
        return ""
    text = report.read_text(encoding="utf-8")
    failing = {m.group(1) for e in gates.get("error_list") or [] if (m := re.match(r"- ([\w.]+\.rs):", str(e)))}
    src = r.ctx.ws / "crate" / "src"
    proved = [f for f in set(re.findall(r"[\w]+\.rs", text)) if (src / f).is_file() and f not in failing]
    return text if proved else ""


def _restart_kernel_simpler(r: Run, gates: dict[str, Any]) -> None:
    """Archive the kernel, reset crate/src to the frozen skeleton, and start over with a note asking for
    the plainest provable implementation of the analysis's state (code first, then proofs)."""
    ctx = r.ctx
    r.state.kernel_restarts += 1
    src = ctx.ws / "crate" / "src"
    archive = Path(ctx.run_dir) / "archive" / f"kernel_attempt{r.state.kernel_restarts}"
    archive.mkdir(parents=True, exist_ok=True)
    for p in src.glob("*"):
        if p.is_file() and not p.name.startswith("gen_"):
            shutil.move(str(p), str(archive / p.name))
    shutil.copy2(ctx.ws / "frozen" / "kernel_stub.rs", src / "kernel.rs")
    watch.reset(ctx)
    (src / "lib.rs").write_text(
        "// Verus kernel crate (pipeline).  gen_* are generated and frozen; the\n"
        "// kernel (kernel.rs and any modules it adds) is written by the agents.\n"
        "#![allow(unused_imports)]\n\n" + "".join(f"pub mod {m};\n" for m in actions.LIB_RS_REQUIRED),
        encoding="utf-8")
    (ctx.ws / "analysis" / "operator_note.md").write_text(
        SIMPLER_NOTE.format(archive=archive, failure=_brief(gates, 4000)), encoding="utf-8")
    r.state.done = [d for d in r.state.done if d != "kernel_code"]
    r.state.kernel_session = ""
    r.save()
    r.note(f"kernel: not provable after its rounds; restarting with a simpler implementation "
           f"(attempt {r.state.kernel_restarts + 1}; previous archived in {archive})")


def kernel(r: Run) -> None:
    """Code first, then proofs, in one agent session: the executable kernel passes
    the frozen tests (compiled without its proofs), then the same agent proves it;
    gate failures go back to that session.  On a rerun, a kernel whose code already
    passed continues straight to the proofs in its saved session."""
    rounds = int(r.ctx.setting("stages.kernel_fix_rounds", 4))
    started = time.time()
    sid = r.state.kernel_session
    note_path = r.ctx.ws / "analysis" / "operator_note.md"  # a reviewer's note for the next agent step, used once
    note = ""
    if note_path.is_file() and not r.dry_run:
        note = f"A note from the pipeline operator (read it first):\n\n{note_path.read_text(encoding='utf-8')}\n\n"
        note_path.rename(note_path.with_name("operator_note.used.md"))
    if "kernel_code" in r.state.done and sid and not r.dry_run:
        r.note("kernel code already passes the tests; continuing the proofs in the saved session")
    else:
        with r.timed("kernel_code"):
            res = r.agent("verus_kernel", "04_kernel.md",
                          note + "Implement the kernel in crate/src (code first; no proofs yet).", tolerate_timeout=True)
            note = ""
            if r.dry_run:
                r.agent("verus_kernel_proofs", "04c_kernel_proofs.md", "(dry run)")
                return
            sid = res.session_id
            r.state.kernel_session = sid
            r.save()
            gates = r.gate("kernel_code_gates", _kernel_gates(r, proofs=False))
            gates = _fix_loop(r, gates, rounds, snapshots_too=False, why="kernel code", session=("verus_kernel", sid),
                              proofs=False)
            if not gates["ok"]:
                raise PipelineStop("the kernel's code does not pass the tests: " + _brief(gates, 3000))
            r.mark_done("kernel_code")
            r.note("kernel code passes the tests (unverified); proving it")
    proof_task = note + render(r.ctx, "04c_kernel_proofs.md")
    with r.timed("kernel_proofs"):
        if sid:
            # the proofs continue the code's session, on the proofs' model (verus_kernel_proofs)
            res = r.agent("verus_kernel_proofs", "", proof_task, resume=sid, tolerate_timeout=True, watch_proofs=True)
        else:
            res = r.agent("verus_kernel_proofs", "04c_kernel_proofs.md", "Prove the kernel in crate/src.", tolerate_timeout=True,
                          watch_proofs=True)
        session = ("verus_kernel_proofs", res.session_id or sid)
        r.state.kernel_session = session[1]
        r.save()
        gates = r.gate("kernel_gates", _kernel_gates(r))
        gates = _fix_loop(r, gates, rounds, snapshots_too=False, why="kernel proofs", session=session, watched=True,
                          stuck=res.stalled)
    # a kernel that is nearly proved is not thrown away: it stops for review (resume continues its session)
    # -- and neither is one that verifies and fails a later gate (tests, snapshots, cost)
    near = (gates.get("stage") == "verify" and 0 <= int(gates.get("errors", -1)) <= int(
        r.ctx.setting("stages.keep_kernel_within_errors", 3))) or gates.get("stage") in ("tests", "snapshots", "cost")
    if not gates["ok"] and (counterexample := _spec_counterexample(r, gates)):
        raise PipelineStop("the frozen obligations admit no correct answer for some input: the kernel agent proved "
                           "a counterexample (sql2verus must be fixed, not the kernel):\n" + counterexample[:3000])
    if not gates["ok"] and not near and \
            r.state.kernel_restarts < int(r.ctx.setting("stages.kernel_simplify_restarts", 1)):
        _restart_kernel_simpler(r, gates)
        return kernel(r)
    if not gates["ok"]:
        raise PipelineStop("the kernel does not pass its gates: " + _brief(gates, 3000))
    r.note(f"kernel verified ({gates.get('verified')} verified in {gates.get('verify_seconds')}s), tests pass")
    published = actions.published_lines(r.ctx, started)
    r.state.proof["published_lines"] = r.state.proof.get("published_lines", 0) + published
    r.note(f"proof library: {published} lines published by this kernel" if published
           else "proof library: nothing published by this kernel (no generic lemma or structure lifted)")


def integration(r: Run) -> None:
    ctx = r.ctx
    if r.dry_run:
        return
    rounds = int(ctx.setting("stages.adversarial_revisions", 2))
    for k in range(rounds + 1):
        gates = r.gate("integration", _kernel_gates(r, snapshots_too=True))
        gates = _fix_loop(r, gates, int(ctx.setting("stages.kernel_fix_rounds", 4)), snapshots_too=True,
                          why="integration", session=("verus_kernel_proofs", r.state.kernel_session))
        if not gates["ok"]:
            raise PipelineStop("integration: the kernel fails the frozen tests: " + _brief(gates, 3000))
        sc = r.gate("fault_selfcheck", actions.fault_selfcheck(ctx))
        if sc["ok"]:
            r.note("integration passed; the tests catch every injected bug and the SQL fallback is right")
            return
        if "fallback_correct" in sc["missed"]:  # not the tests' fault: stronger tests cannot fix it
            raise PipelineStop("integration: the SQL fallback gives wrong answers (a host/runtime bug, not the "
                               "kernel's): " + _brief(sc["results"].get("fallback_correct"), 3000))
        if k == rounds:
            break
        missed = "\n".join(f"- {f}: {actions.explain_fault(f)}" for f in sc["missed"])
        r.note(f"tests too weak, strengthening ({len(sc['missed'])} bug(s) uncaught)")
        old = {p.relative_to(ctx.ws / 'tests'): p.read_bytes() for p in (ctx.ws / "tests").rglob("*") if p.is_file()}
        r.agent("verus_tests", "03b_tests_strengthen.md", "Strengthen tests/ so every listed bug is caught.",
                {"missed": missed})
        for rel, data in old.items():  # tests only grow
            p = ctx.ws / "tests" / rel
            if not p.is_file() or p.read_bytes() != data:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
        v = r.gate("validate_tests", actions.validate_tests(ctx))
        if not v["ok"]:
            raise PipelineStop("strengthened tests do not run: " + _brief(v, 3000))
        r.state.tests_hash = actions.tree_hash(ctx.ws / "tests")
        r.state.save(ctx)
    raise PipelineStop("the tests still miss injected bugs: " + ", ".join(sc["missed"]))


# ───────────────────────────── when optimization stops ─────────────────────────────
#
# Three layers, so the loop always reaches the audit but cannot quit before it has explored:
# * hard ceilings: the stage's wall-clock budget (each attempt also has its own timeout and bounded fix rounds);
# * progress: ``patience`` consecutive attempts without an accepted improvement, or the last
#   ``diminishing_window`` accepts gaining less than ``diminishing_min_gain_pct`` together;
# * exploration: the progress stop, and an agent's OPTIMIZATION_SATURATED claim, count only once every profile
#   hotspot at or above ``hotspot_share`` has had an attempt (or was declared infeasible with a reason), both
#   axes (read and maintenance) were tried, a structural move was tried or reasoned about once progress stalled,
#   and ``min_attempts`` ran.
# Counts are in attempts, so the stop can always fire within the budget (config/verus.yaml).


@dataclass
class Attempt:
    number: int
    target: str  # the hotspot (or "structural") the attempt aimed at
    axis: str  # "read" | "maintenance" | "both"
    structural: bool
    accepted: bool
    gain_pct: float  # accepted improvement over the previous best (0 if rejected)
    outcome: str  # "accepted" | "rejected: ..."


@dataclass
class StopState:
    started_at: float = field(default_factory=time.time)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    hotspots: list[str] = field(default_factory=list)  # names at or above the share, latest profile
    infeasible: dict[str, str] = field(default_factory=dict)  # hotspot -> reason
    structural_considered: bool = False

    def record(self, a: Attempt) -> None:
        self.attempts.append(asdict(a))


@dataclass
class StopConfig:
    stage_budget_sec: float = 7200
    patience: int = 4
    diminishing_window: int = 3
    diminishing_min_gain_pct: float = 5.0
    min_attempts: int = 3

    @classmethod
    def from_settings(cls, opt: dict[str, Any]) -> "StopConfig":
        return cls(
            stage_budget_sec=float(opt.get("stage_budget_sec", 7200)),
            patience=int(opt.get("patience", 4)),
            diminishing_window=int(opt.get("diminishing_window", 3)),
            diminishing_min_gain_pct=float(opt.get("diminishing_min_gain_pct", 5.0)),
            min_attempts=int(opt.get("min_attempts", 3)),
        )


def uncovered(st: StopState, cfg: StopConfig) -> list[str]:
    """What exploration is still owed before a progress stop may count."""
    owed = []
    tried = {a["target"] for a in st.attempts}
    for h in st.hotspots:
        if h not in tried and h not in st.infeasible:
            owed.append(f"hotspot {h}: no attempt yet (or declare it infeasible with a reason)")
    axes = {a["axis"] for a in st.attempts}
    if not ({"read", "both"} & axes):
        owed.append("no attempt on the read path yet")
    if not ({"maintenance", "both"} & axes):
        owed.append("no attempt on maintenance (writes) yet")
    if len(st.attempts) < cfg.min_attempts:
        owed.append(f"{cfg.min_attempts - len(st.attempts)} more attempt(s) before stopping")
    stalled = _since_last_accept(st) >= 2
    if stalled and not st.structural_considered and not any(a["structural"] for a in st.attempts):
        owed.append("progress stalled: try or reason about a different aux-state design (structural move)")
    return owed


def _since_last_accept(st: StopState) -> int:
    n = 0
    for a in reversed(st.attempts):
        if a["accepted"]:
            break
        n += 1
    return n


def should_stop(st: StopState, cfg: StopConfig, *, saturated_claim: bool = False,
                now: float | None = None) -> tuple[bool, str]:
    """(stop?, why).  The ceiling always stops; progress and claims need exploration."""
    now = time.time() if now is None else now
    if now - st.started_at >= cfg.stage_budget_sec:
        return True, f"stage budget ({cfg.stage_budget_sec:.0f}s) spent"
    progress = ""
    if _since_last_accept(st) >= cfg.patience:
        progress = f"{cfg.patience} attempts without an accepted improvement"
    accepts = [a for a in st.attempts if a["accepted"]]
    if not progress and len(accepts) >= cfg.diminishing_window and _since_last_accept(st) >= 1:
        gain = 1.0
        for a in accepts[-cfg.diminishing_window:]:
            gain *= 1.0 + a["gain_pct"] / 100.0
        if (gain - 1.0) * 100.0 < cfg.diminishing_min_gain_pct:
            progress = (f"the last {cfg.diminishing_window} accepts gained {(gain - 1) * 100:.1f}% together "
                        f"(< {cfg.diminishing_min_gain_pct}%)")
    if saturated_claim and not progress:
        progress = "the agent declared the optimization saturated"
    if not progress:
        return False, ""
    owed = uncovered(st, cfg)
    if owed:
        return False, f"{progress}, but exploration is owed: " + "; ".join(owed)
    return True, progress


# ───────────────────────────── optimization ─────────────────────────────


def _hotspots(ctx: VerusContext, prof: dict[str, Any]) -> list[str]:
    share = float(ctx.setting("optimization.hotspot_share", 0.10))
    agg: dict[str, float] = {}
    for axis in ("reads", "maintenance"):  # per axis of the score; names say which
        a = prof.get(axis) or {}
        if axis == "maintenance" and "overhead_us_per_write" in a:
            # writes are mostly the engine executing the write itself; only what
            # the accelerator adds is a target
            if a["overhead_us_per_write"] < share * max(a.get("plain_write_us") or 0, 1):
                continue
        for h in a.get("hotspots") or []:
            name = f"{axis}:{actions.hotspot_name(h)}"
            agg[name] = agg.get(name, 0.0) + float(h["share"])
    return sorted((n for n, s in agg.items() if s >= share), key=lambda n: -agg[n])


def _budget_left(r: Run) -> float | None:
    """Seconds left of the optimization stage's budget (None outside the stage): every measurement and agent turn
    is bounded by it, not only the loop between attempts."""
    return r.opt_deadline - time.time() if r.opt_deadline else None


def _full_bench(r: Run, tag: str, runner: Path | None = None, draw: Draw | None = None) -> tuple[float, dict[str, Any]]:
    """`draw`: random parameter tuples shared with other benches of one decision; None: a fresh draw."""
    mixes = [float(x) for x in r.ctx.setting("optimization.bench.write_mix_choices", [0.01, 0.05, 0.1])]
    left = _budget_left(r)
    if left is not None and left < 60:
        return 0.0, {"ok": False, "error": "the optimization stage's budget is spent"}
    default = float(r.ctx.setting("bench_timeout_sec", 1200))
    b = actions.bench(r.ctx, mixes, tag=tag, runner=runner, draw=draw,
                      timeout=default if left is None else min(default, left))
    if not b["ok"]:
        return 0.0, b
    return actions.score(b, r.ctx), b


def _paired_bench(r: Run, tag: str, best: Path, cand: Path, threshold: float, noise_pct: float) -> dict[str, Any]:
    """Best and candidate benched alternately (best, cand, cand, best, ...), so
    both see the same machine conditions; compared by their median scores.
    A score stored from an earlier run drifts with the machine's load by more
    than the gains being judged.

    Decided early when the pairs already settle it (each pair costs two full benches): a first pair the
    candidate loses by more than the noise margin rejects it; two pairs won, each by more than
    threshold + noise, accept it (the third could not plausibly change the verdict)."""
    rounds = int(r.ctx.setting("optimization.bench.paired_rounds", 3))
    # one fresh random draw of parameters for this decision, the same for both sides and every round
    draw = new_draw(r.ctx, tag)
    scores: dict[str, list[float]] = {"best": [], "cand": []}
    benches: dict[str, list[dict[str, Any]]] = {"best": [], "cand": []}
    early = ""
    for i in range(rounds):
        order = [("best", best), ("cand", cand)] if i % 2 == 0 else [("cand", cand), ("best", best)]
        for who, runner in order:
            s, b = _full_bench(r, f"{tag}_{who}_{i}", runner=runner, draw=draw)
            if not s:
                return {"ok": False, "who": who, "bench": b}
            scores[who].append(s)
            benches[who].append(b)
        early = _early_verdict(scores, threshold, noise_pct)
        if early:
            break
    med = {k: statistics.median(v) for k, v in scores.items()}
    mid = {k: benches[k][v.index(sorted(v)[len(v) // 2])] for k, v in scores.items()}
    spread = (max(scores["best"]) - min(scores["best"])) / med["best"] * 100.0
    wins = sum(c > b for c, b in zip(scores["cand"], scores["best"]))
    return {"ok": True, **draw_summary(draw), "best": med["best"], "cand": med["cand"], "scores": scores, "wins": wins,
            "rounds": len(scores["best"]), "early": early, "best_spread_pct": spread, "cand_bench": mid["cand"],
            "best_bench": mid["best"]}


def _early_verdict(scores: dict[str, list[float]], threshold: float, noise_pct: float) -> str:
    """"reject" | "accept" | "": whether the pairs benched so far settle the decision."""
    gains = [(c / b - 1.0) * 100.0 for c, b in zip(scores["cand"], scores["best"])]
    if len(gains) == 1 and gains[0] < -max(threshold, 3.0 * noise_pct):
        return "reject"
    if len(gains) == 2 and min(gains) > threshold + noise_pct:
        return "accept"
    return ""


def weakest_point(bench: dict[str, Any]) -> str:
    """The axis of a bench with the lowest speedup over the plain query (the pipeline's target for the
    next attempt): the reads, or one write mix."""
    axes = {"reads": float(bench.get("read_speedup") or 0.0)}
    axes.update({f"the {m['write_fraction']:.0%} write mix": float(m.get("speedup") or 0.0) for m in bench.get("mixes") or []})
    if len(axes) < 2 and not bench.get("read_speedup"):
        return "(no measurement yet)"
    name, worst = min(axes.items(), key=lambda kv: kv[1])
    others = ", ".join(f"{k} {v:.1f}x" for k, v in axes.items() if k != name)
    return f"{name} at {worst:.1f}x the plain query ({others})"


def regressed_axis(best: dict[str, Any], cand: dict[str, Any], max_pct: float) -> str:
    """The axis (reads or a write mix) on which the candidate is slower than the best by more than `max_pct`,
    else '': a gain on one axis must not be bought with a collapse on another."""
    pairs = [("reads", float(best.get("read_speedup") or 0.0), float(cand.get("read_speedup") or 0.0))]
    by_mix = {m["write_fraction"]: float(m.get("speedup") or 0.0) for m in cand.get("mixes") or []}
    pairs += [(f"the {m['write_fraction']:.0%} write mix", float(m.get("speedup") or 0.0), by_mix[m["write_fraction"]])
              for m in best.get("mixes") or [] if m["write_fraction"] in by_mix]
    for name, was, now in pairs:
        if was > 0 and now < was * (1.0 - max_pct / 100.0):
            return f"{name} fell from {was:.2f}x to {now:.2f}x"
    return ""


def _best_runner_frozen(ctx: VerusContext) -> Path:
    d = Path(ctx.run_dir) / "runners" / "best"
    if not (d / ctx.runner.name).is_file():
        raise PipelineStop("optimization: no frozen runner for the best kernel")
    return d


def _best_runner(r: Run) -> Path:
    """The frozen runner of the best kernel (built from its snapshot if missing)."""
    d = Path(r.ctx.run_dir) / "runners" / "best"
    if not (d / r.ctx.runner.name).is_file():
        restore_kernel(r.ctx, "best")
        b = actions.build_runner(r.ctx)
        if not b["ok"]:
            raise PipelineStop("optimization: the best kernel no longer builds: " + _brief(b, 3000))
        actions.freeze_runner(r.ctx, "best")
    return d


def optimization(r: Run) -> None:
    ctx = r.ctx
    if r.dry_run:
        r.agent("verus_opt_worker", "05_opt_worker.md", "(dry run)", _opt_extra(r, StopState(), {}, ""))
        return
    # parallel pipelines: only a few optimize at once (their benchmarks share one machine);
    # the budget clock starts once this one has a slot
    slots = int(ctx.setting("optimization.max_concurrent", 4))
    with actions.machine_slot(ctx, "optimization", slots, note=r.note) as slot:
        r.note(f"optimization slot {slot + 1}/{slots}")
        _optimization(r)


class _BackgroundProfile:
    """The profile of the best kernel, taken while the worker attempts (it starts with a state build, minutes on a big
    dataset, and nothing in an attempt waits for it): `start` it, `collect` it into the stop state and the run state
    when it is done."""

    def __init__(self, r: Run, st: StopState, o: dict[str, Any]) -> None:
        self.r, self.st, self.o = r, st, o
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None

    def start(self) -> None:
        if self.future is None:
            self.future = self.pool.submit(actions.profile, self.r.ctx, _best_runner_frozen(self.r.ctx))

    def collect(self, wait: bool = False) -> None:
        if self.future is None or not (wait or self.future.done()):
            return
        prof, self.future = self.future.result(), None
        if prof.get("ok"):
            self.st.hotspots = _hotspots(self.r.ctx, prof)
            self.o["profile"] = prof
            self.r.note(f"profiled the steady state: hotspots {self.st.hotspots}")
        else:  # no profile: nothing named to cover; the read and maintenance axes still are
            self.r.note("profile failed (exploring by axis only): " + _brief({k: v for k, v in prof.items() if isinstance(v, dict)}, 400))
        self.o["stop"] = asdict(self.st)
        self.r.state.save(self.r.ctx)

    def finish(self) -> None:
        self.collect(wait=True)
        self.pool.shutdown()


def _optimization(r: Run) -> None:
    ctx = r.ctx
    opt = ctx.setting("optimization", {}) or {}
    cfg = StopConfig.from_settings(opt)
    o = r.state.opt
    st = StopState(**o["stop"]) if o.get("stop") else StopState()
    r.opt_deadline = st.started_at + cfg.stage_budget_sec
    if not o.get("best_snapshot"):
        snapshot_kernel(ctx, "best")
        b = actions.build_runner(ctx)
        if not b["ok"]:
            raise PipelineStop("optimization: the accepted kernel no longer builds: " + _brief(b, 3000))
        # the starting point: the cost check's measurement of this very kernel when there is one (a bench of its
        # own is a whole state build, 17 minutes on a big dataset); else one bench
        b1 = actions.cost_check_baseline(ctx)
        if b1 is None:
            s1, b1 = _full_bench(r, "baseline", draw=new_draw(r.ctx, "baseline"))
            if not s1:
                raise PipelineStop("optimization: the baseline bench failed: " + _brief(b1, 3000))
        actions.freeze_runner(ctx, "best")
        o.update(best_snapshot="best", best_score=actions.score(b1, ctx), noise_pct=float(opt.get("noise_pct_default", 5.0)),
                 best_verify_seconds=b.get("verify_seconds") or 1.0, structural_moves=0, attempt=0,
                 best_bench=b1, baseline_bench=b1, history=[], profile={})
        r.state.opt = o
        o["stop"] = asdict(st)
        r.state.save(ctx)
        r.note(f"baseline score {o['best_score']:.3f} ({b1.get('source', 'bench')}); profiling alongside the first attempt")
    else:  # resuming
        if kernel_differs(ctx, "best"):
            # an interrupted attempt left a kernel: judge it (no fix rounds) rather than drop it
            snap = snapshot_kernel(ctx, "interrupted")
            _best_runner(r)
            restore_kernel(ctx, "interrupted")
            o["attempt"] = n = int(o.get("attempt", 0)) + 1
            outcome, gain = _try_candidate(r, o, float(opt.get("min_improvement_pct", 2.0)), False, "",
                                           fix_rounds=0)
            st.record(Attempt(n, "interrupted attempt", "both", False, outcome == "accepted", gain, outcome))
            o.setdefault("history", []).append({"attempt": n, "target": "interrupted attempt", "axis": "both",
                                                "outcome": outcome, "gain_pct": round(gain, 2),
                                                "summary": "the kernel an interrupted attempt left, judged on resume"})
            o["stop"] = asdict(st)
            r.state.save(ctx)
            r.note(f"attempt {n} (interrupted, judged on resume): {outcome}")
            shutil.rmtree(snap, ignore_errors=True)
        restore_kernel(ctx, "best")
        _best_runner(r)
    profiler = _BackgroundProfile(r, st, o)
    if "reads" not in (o.get("profile") or {}):
        profiler.start()
    # paired benches cancel the machine's drift: the bar is the configured minimum
    threshold = float(opt.get("min_improvement_pct", 2.0))
    message = ""
    while True:
        profiler.collect()
        stop, why = should_stop(st, cfg)
        if stop:
            r.note(f"optimization stops: {why}")
            o["stopped"] = why
            break
        o["attempt"] = n = int(o.get("attempt", 0)) + 1
        mixes = random.Random(n).sample(opt.get("bench", {}).get("write_mix_choices", [0.01, 0.05, 0.1]),
                                        int(opt.get("bench", {}).get("write_mix_count", 2)))
        res = r.agent("verus_opt_worker", "05_opt_worker.md", "Make one measured improvement (one attempt).",
                      _opt_extra(r, st, o, message, mixes),
                      timeout_sec=int(min(opt.get("attempt_timeout_sec", 2700), max(_budget_left(r) or 0, 60))),
                      tolerate_timeout=True)
        report = json_block(res.final_text) or {}
        message = ""
        for h, why_inf in (report.get("infeasible") or {}).items():
            st.infeasible[str(h)] = str(why_inf)
        if report.get("structural_considered"):
            st.structural_considered = True
        if "OPTIMIZATION_SATURATED" in res.final_text and not report.get("saturation_evidence"):
            message = ("Your OPTIMIZATION_SATURATED claim needs `saturation_evidence` in the json block: for the weakest "
                       "point and each hotspot of the profile, the measurement showing it is at its floor (share, "
                       "per-op cost against the work it must do).")
            restore_kernel(ctx, "best")
            st.record(Attempt(n, "saturation_claim", "both", False, False, 0.0, "rejected: no profile evidence"))
            o["stop"] = asdict(st)
            r.state.save(ctx)
            continue
        if "OPTIMIZATION_SATURATED" in res.final_text:
            stop, why = should_stop(st, cfg, saturated_claim=True)
            if stop:
                r.note(f"optimization stops: {why}")
                o["stopped"] = why
                restore_kernel(ctx, "best")
                break
            message = f"Your OPTIMIZATION_SATURATED claim was not accepted: {why}"
            restore_kernel(ctx, "best")
            st.record(Attempt(n, "saturation_claim", "both", False, False, 0.0, "rejected: " + why))
            o["stop"] = asdict(st)
            r.state.save(ctx)
            continue
        target = str(report.get("target") or "unspecified")
        axis = str(report.get("axis") or "both")
        structural = bool(report.get("structural"))
        outcome, gain = _try_candidate(r, o, threshold, structural, res.session_id)
        accepted = outcome == "accepted"
        st.record(Attempt(n, target, axis, structural, accepted, gain, outcome))
        o.setdefault("history", []).append({"attempt": n, "target": target, "axis": axis, "outcome": outcome,
                                            "gain_pct": round(gain, 2), "summary": str(report.get("summary", ""))[:400]})
        if accepted:
            profiler.start()
        o["stop"] = asdict(st)
        r.state.save(ctx)
        r.note(f"attempt {n} ({target}, {axis}): {outcome}")
    profiler.finish()
    # leave the best kernel in place and built
    restore_kernel(ctx, "best")
    if (ctx.ws / "inputs" / "q.inputs").read_text() != (ctx.ws / "frozen" / "q.inputs").read_text():
        actions.freeze_inputs(ctx)
        r.state.frozen = {**actions.frozen_hashes(ctx), **actions.glue_hashes(ctx)}
    b = actions.build_runner(ctx)
    if not b["ok"]:
        raise PipelineStop("the best kernel no longer builds: " + _brief(b, 3000))
    r.state.save(ctx)


def _opt_extra(r: Run, st: StopState, o: dict[str, Any], message: str, mixes: list[float] | None = None) -> dict[str, str]:
    cfg = StopConfig.from_settings(r.ctx.setting("optimization", {}) or {})
    hist = o.get("history") or []
    lines = [f"| {h['attempt']} | {h['target']} | {h['axis']} | {h['outcome']} | {h['gain_pct']} |" for h in hist[-15:]]
    return {
        "best_score": f"{o.get('best_score', 0):.3f}",
        "noise_pct": f"{o.get('noise_pct', 0):.1f}",
        "history": "| # | target | axis | outcome | gain % |\n|---|---|---|---|---|\n" + "\n".join(lines)
        if lines else "(no attempts yet)",
        "profile": _brief(o.get("profile") or {"note": "no profile yet: it is taken while you work (verus_profile gives one now)"}, 8000),
        "owed": "\n".join(f"- {x}" for x in uncovered(st, cfg)) or "- nothing: you may stop when gains run out",
        "weakest": weakest_point(o.get("best_bench") or {}),
        "message": message or "(none)",
        "mixes": ",".join(str(m) for m in (mixes or [])),
        "structural_left": str(int(r.ctx.setting("optimization.max_structural_moves", 2)) - int(o.get("structural_moves", 0))),
    }


def _try_candidate(r: Run, o: dict[str, Any], threshold: float, structural: bool,
                   session: str = "", fix_rounds: int | None = None) -> tuple[str, float]:
    """Gate and score the workspace's candidate; keep it (accepted) or restore the best."""
    ctx = r.ctx
    inputs_changed = (ctx.ws / "inputs" / "q.inputs").read_text() != (ctx.ws / "frozen" / "q.inputs").read_text()
    frozen_before = dict(r.state.frozen)

    def reject(why: str) -> tuple[str, float]:
        restore_kernel(ctx, "best")
        if inputs_changed:
            actions.freeze_inputs(ctx)
            r.state.frozen = frozen_before
        return f"rejected: {why}", 0.0

    if (left := _budget_left(r)) is not None and left < 60:
        return reject("the stage budget is spent")
    if inputs_changed:
        if int(o.get("structural_moves", 0)) >= int(ctx.setting("optimization.max_structural_moves", 2)):
            return reject("no structural moves left (inputs/q.inputs may not change)")
        chk = actions.check_inputs(ctx)
        if not chk["ok"]:
            return reject("sql2verus refused the new inputs: " + chk["error"][:300])
        fz = actions.freeze_inputs(ctx)
        if not fz["ok"]:
            return reject("re-freeze failed")
        r.state.frozen = fz["hashes"]
        issues = _obligations_audit(r)
        if issues:
            return reject("the new obligations failed their audit: " + issues[:300])
        ok, why = _write_glue(r, "The kernel inputs changed (inputs/q.inputs): update the host glue in glue/ to deliver them.")
        if not ok:
            return reject(why[:300])
        r.state.frozen.update(actions.glue_hashes(ctx))
    gates = _kernel_gates(r, snapshots_too=True)
    rounds = int(ctx.setting("optimization.attempt_gate_fix_rounds", 2)) if fix_rounds is None else fix_rounds
    gates = _fix_loop(r, gates, rounds, snapshots_too=True,
                      why="attempt", session=("verus_opt_worker", session))
    actions.write_result(ctx, f"attempt_{o['attempt']}_gates", gates)
    if not gates["ok"]:
        return reject(f"gates failed ({gates.get('stage')})")
    cand_runner = actions.freeze_runner(ctx, "candidate")
    pb = _paired_bench(r, f"attempt_{o['attempt']}", _best_runner_frozen(ctx), cand_runner, threshold,
                       float(o.get("noise_pct") or 0.0))
    actions.write_result(ctx, f"attempt_{o['attempt']}_bench", pb)
    if not pb["ok"]:
        return reject(f"bench failed ({pb.get('who')})")
    score, bench = pb["cand"], pb["cand_bench"]
    # proof cost: a slower proof needs a larger gain
    w = float(ctx.setting("optimization.proof_cost_weight", 0.0))
    t_best, t_new = float(o.get("best_verify_seconds") or 1.0), float(gates.get("verify_seconds") or 1.0)
    if w > 0 and t_new > t_best:
        score /= 1.0 + w * math.log2(t_new / t_best)
    gain = (score / pb["best"] - 1.0) * 100.0
    majority = pb["wins"] * 2 > pb["rounds"]
    if gain <= threshold or not majority:
        return reject(f"paired median {score:.3f} vs best {pb['best']:.3f} ({gain:+.1f}%, needs > {threshold:.1f}%; "
                      f"won {pb['wins']}/{pb['rounds']} pairs)")
    if collapsed := regressed_axis(pb["best_bench"], bench, float(ctx.setting("optimization.max_axis_regression_pct", 15))):
        return reject(f"{collapsed} (the score gained {gain:+.1f}%)")
    snapshot_kernel(ctx, "best")
    shutil.rmtree(Path(ctx.run_dir) / "runners" / "best", ignore_errors=True)
    cand_runner.rename(Path(ctx.run_dir) / "runners" / "best")
    o.update(best_score=score, best_bench=bench, best_verify_seconds=t_new,
             noise_pct=pb["best_spread_pct"])
    if inputs_changed:
        o["structural_moves"] = int(o.get("structural_moves", 0)) + 1
    return "accepted", gain


# ───────────────────────────── audit ─────────────────────────────


def audit(r: Run) -> None:
    ctx = r.ctx
    report: dict[str, Any] = {"accelerator": ctx.accel_id, "crate": ctx.crate}
    if not r.dry_run:
        report["frozen_changed"] = actions.check_frozen(ctx, r.state.frozen, r.state.tests_hash)
        report["trusted_base"] = actions.trusted_base(ctx)
        report["leak_check"] = actions.leak_check(ctx)
        b = actions.build_runner(ctx)
        report["build"] = b
        report["verus_store"] = actions.correctness(ctx, store="verus_global")
        report["cpp_store"] = actions.correctness(ctx, store="cpp")
        report["fault_selfcheck"] = actions.fault_selfcheck(ctx)
        report["glue_contract"] = actions.glue_contract(ctx)
        audit_draw = new_draw(ctx, "audit")  # a fresh draw, shared by the two audit benches
        _, report["bench_verus"] = _full_bench(r, "audit_verus", draw=audit_draw)
        mixes = [float(x) for x in ctx.setting("optimization.bench.write_mix_choices", [0.01, 0.05, 0.1])]
        if ctx.setting("audit.bench_cpp_store", False):
            report["bench_cpp_store"] = actions.bench(ctx, mixes, store="cpp", tag="audit_cpp", draw=audit_draw)
        report["optimization"] = {k: v for k, v in r.state.opt.items() if k not in ("stop", "best_bench", "baseline_bench")}
        ok = (not report["frozen_changed"] and report["trusted_base"]["ok"] and b.get("ok")
              and report["verus_store"]["ok"] and report["cpp_store"]["ok"] and report["fault_selfcheck"]["ok"]
              and report["glue_contract"]["ok"])
        report["verdict"] = "pass" if ok and report["leak_check"]["ok"] else ("contaminated" if ok else "fail")
    path = ctx.art / "audit_report.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    (ctx.ws / "analysis" / "audit_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    r.agent("verus_audit", "06_audit.md", "Write analysis/audit_summary.md from analysis/audit_report.json.")
    summary = ctx.ws / "analysis" / "audit_summary.md"
    if summary.is_file():
        (ctx.art / "audit_summary.md").write_text(summary.read_text(encoding="utf-8"), encoding="utf-8")
    r.note(f"audit: {report.get('verdict', '(dry run)')}; report {path}")


STAGE_FUNCS = {
    "preflight": preflight,
    "spec": spec,
    "analysis": analysis,
    "freeze": freeze,
    "tests": tests,
    "glue": glue,
    "kernel": kernel,
    "integration": integration,
    "optimization": optimization,
    "audit": audit,
}


# ───────────────────────────── the run ─────────────────────────────


def run_verus_pipeline(
    pipeline_config: Any,
    model_config: Any,
    workload: dict[str, Any],
    workload_name: str,
    query: int,
    *,
    stage: str = "all",
    resume: bool = False,
    dry_run: bool = False,
    model_overrides: dict[str, str] | None = None,
) -> int:
    t0 = time.time()
    ctx = build_context(pipeline_config, workload, workload_name, query)
    ctx.save()
    state = VerusState.load(ctx) if resume or stage != "all" else VerusState()
    run = Run(ctx, state, workload, pipeline_config, model_config, model_overrides or {}, dry_run)
    if stage != "all":
        if stage not in STAGES:
            print(f"unknown Verus stage {stage!r}; stages: {', '.join(STAGES)}", file=sys.stderr)
            return 2
        todo = [stage]
        state.done = [s for s in state.done if s != stage]  # asked for explicitly: run it again
    else:
        start = STAGES.index(state.stage) if resume and state.stage in STAGES else 0
        todo = list(STAGES[start:])
    for name in todo:
        print(f"=== verus stage: {name} ===", file=sys.stderr)
        if not dry_run:
            state.stage = name
            state.save(ctx)
        try:
            with run.timed(name):
                STAGE_FUNCS[name](run)
        except PipelineStop as exc:
            run.note(f"stopped in {name}: {exc}")
            print(f"verus pipeline stopped in {name}: {exc}", file=sys.stderr)
            _print_summary(ctx, state, t0, dry_run)
            return 1
    if not dry_run and stage == "all":
        state.stage = "done"
        state.save(ctx)
    print("verus pipeline complete" + (" (dry run)" if dry_run else ""), file=sys.stderr)
    _print_summary(ctx, state, t0, dry_run)
    return 0


def _print_summary(ctx: VerusContext, state: VerusState, since: float, dry_run: bool) -> None:
    """The closing summary (speedups, proofs, time per stage, cost): printed, and kept as run_summary.md."""
    if dry_run:
        return
    text = summary.build(ctx, state, time.time() - since, since)
    (ctx.art / "run_summary.md").write_text(text, encoding="utf-8")
    print(text, file=sys.stderr)
