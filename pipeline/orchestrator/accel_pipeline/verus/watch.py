"""The proof phase's stall watchdog: the failing-obligation count has to drop.

Every full verification (the agent's `verus_verify`, the gates') appends a record to `proof_progress.jsonl`; each
proof turn is bracketed by markers and begins at the error count of the verification before it.  A turn *stalls* when that count has not
reached a new minimum for `stages.proof_stall_nudge_sec` (the next `verus_verify` result carries a notice) and past
`stages.proof_stall_escalate_sec` the supervisor ends the turn, so the stuck obligations go to the advisor and the
session resumes with its diagnosis.  Verified-count growth does not count: lemmas added around the same four failing
obligations were most of one real proof phase's time."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from accel_pipeline.verus.context import VerusContext

PROGRESS_FILE = "proof_progress.jsonl"
BROKEN = 10**6  # a crate that does not compile ranks below every verifying one


@dataclass(frozen=True)
class Stall:
    minutes: float  # since the error count last reached a new minimum in this turn
    best: int
    latest: int
    stuck: tuple[str, ...]  # failing in every verification since then (file: message, line numbers dropped)


def _path(ctx: VerusContext) -> Path:
    return ctx.art / PROGRESS_FILE


def _append(ctx: VerusContext, record: dict[str, Any]) -> None:
    ctx.art.mkdir(parents=True, exist_ok=True)
    with _path(ctx).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), **record}) + "\n")


def _failing(error_list: list[str]) -> list[str]:
    """`- file.rs:12:3: error: message` -> `file.rs: message`."""
    return sorted({re.sub(r"^- ([^:]+):\d+:\d+: (?:error: )?", r"\1: ", e) for e in error_list})


def record_verify(ctx: VerusContext, result: dict[str, Any]) -> None:
    _marker(ctx, "verify", errors=result.get("errors", -1), verified=result.get("verified", 0),
            seconds=result.get("seconds", 0.0), failing=_failing(result.get("error_list") or []))


def _marker(ctx: VerusContext, kind: str, **fields: Any) -> None:
    _append(ctx, {"kind": kind, **fields})


def begin_turn(ctx: VerusContext) -> None:
    """A proof turn begins, from the error count of the last verification (the gates' before it)."""
    last = next((r for r in reversed(_records(ctx)) if r["kind"] in ("verify", "reset")), None)
    _marker(ctx, "turn", baseline=last["errors"] if last and last["kind"] == "verify" else None)


def end_turn(ctx: VerusContext) -> None:
    _marker(ctx, "end")


def reset(ctx: VerusContext) -> None:
    """The kernel starts over: earlier error counts say nothing about the new one."""
    _marker(ctx, "reset")


def _records(ctx: VerusContext) -> list[dict[str, Any]]:
    try:
        lines = _path(ctx).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def stall(records: list[dict[str, Any]], now: float) -> Stall | None:
    """The current proof turn's stall; None outside one, while it has not verified yet (nothing to measure), or
    once it verifies."""
    turn = max((i for i, r in enumerate(records) if r["kind"] in ("turn", "commit_turn", "end", "reset")), default=None)
    if turn is None or records[turn]["kind"] != "turn":
        return None
    base = records[turn].get("baseline")
    best = None if base is None else (base if base >= 0 else BROKEN)
    since = records[turn]["ts"]
    sets: list[set[str]] = []
    latest = best
    for r in records[turn + 1:]:
        if r["kind"] != "verify":
            continue
        rank = r["errors"] if r["errors"] >= 0 else BROKEN
        if rank == 0:
            return None
        latest = rank
        if best is None or rank < best:
            best, since, sets = rank, r["ts"], []
        sets.append(set(r["failing"]))
    if best is None or latest is None:
        return None
    stuck = set.intersection(*sets) if sets else set()
    return Stall((now - since) / 60.0, best, latest, tuple(sorted(stuck)))


def thresholds(ctx: VerusContext) -> tuple[float, float]:
    """(nudge, escalate) in seconds."""
    return (float(ctx.setting("stages.proof_stall_nudge_sec", 600)),
            float(ctx.setting("stages.proof_stall_escalate_sec", 1200)))


def stuck_text(s: Stall) -> str:
    listed = "\n".join(f"- {x}" for x in s.stuck) or "- (the failing set kept changing)"
    return (f"The failing-obligation count has not dropped below {s.best} for {s.minutes:.0f} min "
            f"(latest {s.latest}). Failing in every verification since:\n{listed}")


def notice(ctx: VerusContext) -> str:
    """The note appended to a `verus_verify` result: empty while the turn makes progress."""
    nudge, escalate = thresholds(ctx)
    s = stall(_records(ctx), time.time())
    if s is None or s.minutes * 60 < nudge:
        return ""
    return (f"{stuck_text(s)}\nPatching them one by one is not working. Stop and find the fact they share: what the "
            f"obligation needs that no invariant or lemma gives it, or whether the structure itself is what makes it "
            f"hard (simplify it). If the count has not dropped in about {max(escalate / 60 - s.minutes, 1):.0f} more "
            f"min, a reviewer is asked and this turn is ended.")


class ProofStallClock:
    """The supervisor's view of a proof turn (the `poll` / `idle_sec` / `redirect_report` of the progress clock)."""

    def __init__(self, ctx: VerusContext) -> None:
        self.ctx = ctx
        self.nudge_sec, self.escalate_sec = thresholds(ctx)
        self._last: Stall | None = None
        begin_turn(ctx)

    def poll(self, rollout: Path | None = None) -> str:
        self._last = stall(_records(self.ctx), time.time())
        return "redirect" if self._last is not None and self._last.minutes * 60 >= self.escalate_sec else ""

    def idle_sec(self) -> float:
        return self._last.minutes * 60 if self._last else 0.0

    def redirect_report(self) -> str:
        return stuck_text(self._last) if self._last else ""


# ───────────── the analysis passes: commit by a deadline ─────────────
#
# An analysis pass has a time budget in its prompt and nothing else enforcing it: one real pass wrote a complete
# design at minute 10 and kept refining for 23 more.  Once analysis/analysis.json exists and `verus_check_inputs` has
# accepted inputs/q.inputs in the turn, the design is committed: the next tool results carry a notice after
# `nudge_sec`, and the turn ends after `end_sec` so the critic runs.


def begin_commit_turn(ctx: VerusContext) -> None:
    _marker(ctx, "commit_turn")


def inputs_accepted(ctx: VerusContext) -> None:
    _marker(ctx, "inputs_ok")


def committed_minutes(records: list[dict[str, Any]], analysis: Path, now: float) -> float | None:
    """Minutes since the current analysis turn began, once it has committed (analysis.json written, q.inputs accepted; a
    revision pass is committed from its start); None before that or outside such a turn."""
    turn = max((i for i, r in enumerate(records) if r["kind"] in ("turn", "commit_turn", "end", "reset")), default=None)
    if turn is None or records[turn]["kind"] != "commit_turn":
        return None
    revision = sum(r["kind"] == "commit_turn" for r in records) > 1  # it edits an accepted design: committed from the start
    if not analysis.is_file() or not (revision or any(r["kind"] == "inputs_ok" for r in records[turn + 1:])):
        return None
    return (now - records[turn]["ts"]) / 60.0


def commit_notice(ctx: VerusContext) -> str:
    """The note appended to an analysis tool result once the design is committed and the turn is past its nudge."""
    nudge, _ = commit_thresholds(ctx, _records(ctx))
    minutes = committed_minutes(_records(ctx), ctx.ws / "analysis" / "analysis.json", time.time())
    if minutes is None or minutes * 60 < nudge:
        return ""
    return (f"{minutes:.0f} min into this pass and the design is written and accepted by sql2verus: commit it. "
            "Refine, by patch (verus_update_analysis), only what the critic would block (wrong, infeasible, or "
            "non-scaling beyond ~2x its budget); the turn ends soon and the critic runs on what is there.")


def commit_thresholds(ctx: VerusContext, records: list[dict[str, Any]]) -> tuple[float, float]:
    """(nudge, end) seconds: the first pass's, or a revision's (a turn after the first of this stage)."""
    turns = sum(r["kind"] == "commit_turn" for r in records)
    prefix = "analysis" if turns <= 1 else "analysis_revision"
    default = (600, 900) if turns <= 1 else (270, 360)
    return (float(ctx.setting(f"stages.{prefix}_nudge_sec", default[0])),
            float(ctx.setting(f"stages.{prefix}_end_sec", default[1])))


class CommitClock:
    """The supervisor's view of an analysis turn (same interface as ProofStallClock)."""

    def __init__(self, ctx: VerusContext) -> None:
        self.ctx = ctx
        begin_commit_turn(ctx)
        self.end_sec = commit_thresholds(ctx, _records(ctx))[1]
        self._minutes: float | None = None

    def poll(self, rollout: Path | None = None) -> str:
        self._minutes = committed_minutes(_records(self.ctx), self.ctx.ws / "analysis" / "analysis.json", time.time())
        return "redirect" if self._minutes is not None and self._minutes * 60 >= self.end_sec else ""

    def idle_sec(self) -> float:
        return (self._minutes or 0.0) * 60

    def redirect_report(self) -> str:
        return f"the analysis was committed and the pass reached its {self.end_sec / 60:.0f}-minute limit"
