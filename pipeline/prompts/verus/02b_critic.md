# Verus pipeline: critique the analysis ({{benchmark}} q{{query}})

Decide: **will this design be fast at production scale for reads AND
writes, and provable?** The query, the spec, the analysis and the
declared inputs are inlined below. A design you accept is built and proved
over hours; one that breaks at scale wastes all of it. Reject it now.

{{include:shared/critic_checks.md}}

Judge from the material below: do not explore the workspace. Use a tool
only if one specific claim decides a check (a few calls at most:
`verus_check_inputs`, `verus_sql`). Then write `analysis/critique.json` and
stop:

`{"estimates": {"state": "...", "read": "...", "write": "...", "build": "..."}, "checks": [{"id": "C1", "ok": true}, ..., {"id": "C7", "ok": false, "blocking": true, "case": "...", "suggestion": "..."}], "verdict": "accept" | "revise"}`

`verdict` is `revise` if any check fails with `"blocking": true`, else `accept` (the rest are notes). Each estimate is one line with
its numbers; a failing check is one or two sentences each for `case` and
`suggestion`, and the suggestion names the structure or key change that
fixes it. Style, naming and nice-to-haves are not failures.

## Material

You have these files in full below: do not re-read them.

{{file:query/query.sql}}

{{file:query/workload.json}}

{{file:query/data_shape.md}}

{{file:analysis/analysis.json}}

{{file:inputs/q.inputs}}

{{file:contracts/scale_principles.md}}

{{file:spec/gen_spec.rs}}

{{include:shared/rules.md}}
