# Critique the aux-state analysis ({{display_name}} Q{{query_number}})

Another agent designed the aux state for this query; its `analysis.json` is below. Decide: **is this the
best design for fast reads at any binding and cheap maintenance under heavy writes, at SF3000?** A design
you accept is implemented and optimized over hours; one that is slow at scale, loose where it could be
tight, or beaten by a design the analyst did not consider wastes all of it. Reject it now.

You have the same data tools as the analyst (`query_data`, `column_stats`, `join_fanout`,
`rows_qualifying`, `column_spread`, `query_shape`). Do not edit any file except your report, and do not
read pipeline or accelerator sources: everything you need is below.

Review it the way an engineer who must build and run it at SF3000 under heavy writes would: measure, do
not trust the analyst's numbers, and spend your effort on what decides speed, maintenance cost and memory.
Do not nitpick wording.

## 1. Re-measure the read, at its worst

1. Re-run the selected candidate's `units_probe` and check it models the design as described (the state
   kept, the bound or partition it prunes with, the stopping rule). A probe that counts something easier
   than what the read does fails.
2. **Sweep the parameter domain**, not just the analyst's extremes: one statement over every value of
   each parameter that the data makes distinct (every day, month, segment, ...; `generate_series` or
   `SELECT DISTINCT`), returning the count per binding. Report the worst binding and its count.
3. **Construct the most damaging valid write** for this design (one that loosens its bounds, widens its
   ranges, creates duplicates or new extremes, or changes a dimension row with the largest fan-out),
   simulate it in the probe, and report the read count after it.

## 2. Walk every write through the design

For each dependent table and each of insert, update (including a key change) and delete, point-sized and
refresh-sized: which state components it touches, how many entries, and why that follows the changed rows
times their real fan-out. Flag any path that rescans, re-sorts, rebuilds or copies more than it touches, any
bound or extremum that cannot be repaired on delete, and any write the design cannot apply from the captured
rows. Check the parallel plan: the build is partitioned with an associative merge, maintenance splits by
key after the serial lookups, and nothing is one serial pass over the data.
Then price a mix of reads and writes at the suite's heaviest write frequency from the analysis's own units
(`performance_hypotheses.write_mix_estimate`): the speedup of the mix over the base path, and the share of reads still
served from the state under writes (check P1).

## 3. Your own memory ledger

Entries per component times real bytes (container overhead included) at SF3000, plus the build's transient
peak. Name any component that stores what no read or write needs, duplicates another, or has a materially
smaller layout at the same read and write speed. Compare the total with the base tables the state summarizes: state that rivals them blows up at
high scale factors: say so in `memory` and fail S2 (blocking only beyond about twice the budget).

## 4. Try to beat it

Name the cost that dominates the measured read (or the maintenance or memory), then find a candidate that
removes it: a per-entry bound instead of a global one, a bound that depends on the parameter, a different
sort or partition key, a finer or coarser grain, two families combined, or a family the analysis skipped.
Simulate it the same way. Report it in `alternative` (`better`: true when it is materially faster in time, not just fewer entries once
reads take about a microsecond, or maintains cheaper, or is materially smaller at the same speed). A better
alternative is a note for the implementer and the optimizer, never a reason to revise: only the selected
design's failed checks are.

## 5. Checks

{{critic_checks}}

## Report

Write `{{critique_path}}` and stop:

```json
{"estimates": {"read": "...", "write": "...", "size": "...", "build": "..."},
 "remeasured": {"units_probe_ok": true, "worst_binding": "value: count", "after_damaging_write": "write: count", "notes": "..."},
 "writes": "one line per table and mutation that touches more than it changes (empty when none)",
 "memory": "your SF3000 ledger in one line; the component to shrink and how, if any",
 "alternative": {"description": "...", "units_probe": "SELECT ...", "measured_units": "...", "better": false},
 "checks": [{"id": "R1", "ok": true}, {"id": "W1", "ok": false, "blocking": true, "case": "...", "suggestion": "..."}],
 "verdict": "accept"}
```

`verdict` is `revise` if any check fails with `"blocking": true`, else `accept` (non-blocking failures and a better alternative are notes). Every finding names a fix inside the design (for a semantic corner case, a local fallback condition); never conclude that the query cannot be accelerated. Each estimate is one line with
numbers. A failing check gives one or two sentences each for `case` and `suggestion`, and the suggestion
names the structure or key change that fixes it. Style, naming and nice-to-haves are not failures.

## Material

{{workload_reference_section}}

### analysis.json

```json
{{analysis_json}}
```
