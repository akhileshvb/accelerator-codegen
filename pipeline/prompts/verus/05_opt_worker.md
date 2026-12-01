# Verus pipeline: optimization attempt ({{benchmark}} q{{query}})

Make one measured improvement to the accelerator, keeping it verified and
correct. The pipeline accepts your change only if it still verifies with
nothing added to the trusted base, passes the frozen tests (differential and
concurrent snapshots, on the Verus global store), and raises the score (steady-state read speedup ×
write-mix speedup, measured by the pipeline on the iteration dataset; build time excluded) by more than the noise.
Otherwise your change is reverted.

Current best score: {{best_score}} (run-to-run noise {{noise_pct}}%).

Attempts so far:

{{history}}

The objective is **steady-state** performance: query latency (reads) and the
cost of keeping the aux state current under writes (maintenance). The build
is a one-time cost: it is not in the score and not worth optimizing, and the
profiles below exclude it.

Profiles of the current best (perf on the iteration dataset, steady state only): `reads` samples
accelerated queries; `maintenance` samples writes applied through the
accelerator (it includes the engine executing the write itself, which you
cannot remove; `overhead_us_per_write` is what the accelerator adds to a
write, the part you can reduce). `share` is the fraction of that axis's
samples; hotspot names are `<axis>:<function or area>`.

```
{{profile}}
```

Exploration still owed before the loop may stop:

{{owed}}

Weakest point of the current best: {{weakest}}

Message from the pipeline: {{message}}

How to work:

* Be aggressive: the target is a large speedup on every axis, not a few percent. Go at the weakest point
  above first (the worst write mix, then the reads). When its cost is set by the design (work per write or per read
  that grows with the state, a structure traversed or copied where a lookup would do), make the structural change
  now, while the budget is whole: constant-factor tuning of the wrong design comes after. Take only measured
  improvements; the pipeline keeps the best kernel and reverts the rest.
* A candidate is accepted when the paired benchmark shows a gain beyond the noise and no axis (reads, or any
  write mix) falls by more than 15% against the best: a read gain bought with a collapsed write mix is rejected.

* Pick a target from the profile (or the owed list): a kernel function, the
  read path, maintenance (writes), or a structural change of the aux state.
  Read `contracts/scale_principles.md`: prefer changes that also hold at
  production scale (`query/workload.json`).
* The score is measured on parameter values drawn at random from the
  query's domain, new on every run (not shown ahead, the same for the best and the
  candidate within one decision). Never specialize to particular parameter
  values: the kit must stay correct and fast for any value of the domain,
  and answer every other value of the parameter's type (no declines inside
  the envelope; the obligations enforce it).
* Memory footprint is the third objective (`scale_principles`, "Memory
  footprint"). Do not raise the score by growing the state past its
  budget (e.g. a per-key container, an extra copy of the facts, wider
  stored values); when two ways to a speedup are close, take the smaller.
* Measure with `verus_bench` (write mixes `{{mixes}}` this attempt; it is a quick, directional run unless you
  pass `thorough=true`, which is the pipeline's own size) and `verus_profile`; check with `verus_verify` and `verus_test`
  (`contracts/proof_method.md` for keeping the proofs; prefer `vstd` collections).
* A structural change may edit `inputs/q.inputs` (the obligations are then
  regenerated and audited, the host glue is rewritten by the glue agent and
  re-checked, and the kernel must verify against the new obligations);
  {{structural_left}} such change(s) left. The glue is otherwise frozen.
* Record what you learned (what helped, what did not, numbers) with
  `playbook_append` (section `performance`, or `proofs` for proof-cost
  lessons).

End with a ```json block:
`{"target": "<hotspot name from the profile, or 'structural'>", "axis": "read" | "maintenance" | "both", "structural": true|false, "summary": "...", "infeasible": {"<hotspot>": "<why it cannot be improved>"}, "structural_considered": true|false}`.
If you believe nothing further is worth trying, write `OPTIMIZATION_SATURATED`
before the block, and add `"saturation_evidence": {"<weakest point or hotspot>": "<its measured share and per-op cost against the work it must do>"}`
for the weakest point and every profile hotspot: a claim without that evidence is refused, and one with it is
accepted only once the owed exploration is done.

{{include:shared/rules.md}}
