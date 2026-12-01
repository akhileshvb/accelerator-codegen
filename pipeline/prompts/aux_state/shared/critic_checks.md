A check fails when you can name a concrete failing case (a write, a parameter value, a data size, and
what goes wrong) or when the analysis leaves the cost unbounded and your estimate breaks it.

* **R1 reads follow the output.** At SF3000, a read's work follows the answer or the qualifying data,
  not the state or a table. For ORDER BY ... LIMIT, MIN/MAX and thresholds, stored bounds skip what cannot
  contribute and the walk stops early; the bound tightens with the parameter. Fails if the measured count
  grows with SF while the answer does not, or if the analysis's units are guesses.
* **R2 any binding.** Every value of each parameter's type is answered exactly (absent values, NULL,
  domain edges, widened data). Fails if the state is specialized to the values in the data or the seed.
* **W1 cost of a write.** A commit's work follows changed rows times their real fan-out: no rescan or
  re-sort of unchanged data, no whole-state or per-partition copy for a small change, dimension writes
  reach only actual dependents. Check the heaviest write mix and a refresh-sized batch.
* **W2 bounds stay exact under writes.** Every bound, extremum and partition the read relies on is
  maintained incrementally, including deletes that remove the current extremum.
* **S1 storage.** Every component in `state_storage` is held in a named COW primitive whose `cow_unit` is
  small (no write copies a whole map, partition or run array), the read and write access listed for it
  is what the design's read and maintenance actually do, and each primitive is the narrowest generic one
  for its component (fail one proposed primitive that also serves as the directories and run storage).
* **S2 size and build.** State at SF3000 in bytes (your own entries times real bytes per entry, not the
  analysis's), transient build peak, one streaming pass with O(1) work per scanned row. Speed comes first:
  fail on size only for a component that stores data no read or write needs, duplicates another, or
  could be materially smaller at the same read and write speed, and name the smaller layout.
* **A1 buildable.** The design is implementable in about one implementation session with what exists: every facility it
  relies on exists today in `substrate/`, `backends/<engine>/api/` or the primitive library (check the headers), it needs
  at most one new, small, specified primitive, and each table's maintenance is stated as an incremental action. Fails
  (blocking) when it needs several new containers or a protocol the implementer cannot build in one session while a
  simpler design from the same families reaches within about 2x of its read cost. Fails on a required runtime mechanism that does not exist (admission
  control, memory reservation or accounting, draining or pinning versions): the implementer cannot add it. A primitive the
  design needs that the catalogue lacks is not a failure when it is small and specified (see "A fix must be buildable").
* **P1 expected speed.** From the analysis's own units, recompute (do not trust its ratios): the typical read speedup over the
  base path (design nanoseconds per unit against the base path's), and the speedup of a mix of reads and writes at the
  suite's heaviest write frequency using `performance_hypotheses.write_mix_estimate` (per table: action, units, time).
  Blocking when the typical read is below 20x at the target scale, when a commit's maintenance costs more than the base-path
  read it saves (the write-mix speedup would be below 1x), or when the estimate lets a table's writes rebuild or invalidate the
  state so reads fall back to the SQL (the share of reads served under writes must stay near 100%). Missing
  `write_mix_estimate` is a failure of this check, not of the design.
* **E1 exactness.** Multiplicity (duplicate join keys), NULLs, numeric widths at SF3000 (keys beyond
  2^31, sums beyond 64 bits), the engine's comparison semantics.
* **C1 no answer cache.** The state is not a cache of final answers per binding.

### Blocking or not

Every failed check carries `"blocking": true` or `false`. Only blocking failures send the analysis back
for a revision, which costs a full pass; the rest are handed to the implementer as notes. A failure is
**blocking** when the design as written is wrong (a write or parameter value it answers incorrectly or cannot
maintain), infeasible (it needs a facility that does not exist and cannot be built in the query's files, or
cannot be built within the memory or time the scale allows), or does not scale (a read or write whose work
grows with a table where the answer or the change does not, or a state or build peak beyond about twice
the budget). A gap the implementer or the optimizer closes with a local change is **not blocking**: a
constant-factor size or speed improvement, a primitive that still has to be published or measured, a bound
that can be tightened, a layout that could be smaller, wording. When in doubt it is not blocking.

### A fix must be buildable

Every `suggestion` of a blocking failure must be implementable with what exists (the primitives catalogue, the
substrate, the engine backend's facilities) or with a small, clearly specified primitive addition (name it, its
operations and their cost). If the cheapest correct fix needs a capability that does not exist (an order-statistic
count no primitive provides, a runtime mechanism, a new engine hook), say so, and prefer a fix that does not: a weaker
but sound bound, an early stop that stays off until its precondition holds, a plain scan for the rare case. A worst case
within about twice the budget that such a fix leaves is recorded in the check as non-blocking (an optimization item),
not demanded away. A design that can only be fixed with a missing capability that cannot be added in the query's
files fails A1 as infeasible; a fix whose only form is a large new structure is not a blocking suggestion.
