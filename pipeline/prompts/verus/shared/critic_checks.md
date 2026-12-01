**First, estimate at production scale** (the iteration rows, key counts and
fan-outs in `query/data_shape.md`, grown by `production.scale` of
`query/workload.json`), from the design itself, not from the analysis's own
numbers (they have undercounted per-entry cost by 5-20x):

* **state**: entries per structure x real bytes per entry (the per-entry
  costs in `scale_principles`: allocations, `Vec` / `HashMap` slack, map
  nodes, alignment), summed, at iteration and at production scale (steady
  and build peak);
* **read**: keys visited by one read, for the worst parameter values,
  next to the answer's size and the rows the base query scans;
* **write**: work per changed row, for each table, including the physical
  cost of each rescan (a rescan on a key the table is not clustered or
  indexed by reads the whole table);
* **build**: map operations per scanned row.

Then go through these checks, in order. A check fails when you can name a
concrete failing case (a specific write, parameter value or data size and
what goes wrong) or when the analysis leaves the cost unbounded and your
estimate breaks the check.

* **C1 writes**: every table the query reads is maintained under insert,
  delete and update, including key changes and duplicate rows (the spec
  treats every table as a bag: only a declared PRIMARY KEY rules duplicates
  out).
* **C2 cost of a write**: no ordinary write forces a rebuild or a rescan of a
  whole table. Fails if a frequent write (`production.writes`) needs a
  rescan keyed on a column the table is not clustered or indexed by (rows
  arrive grouped only by the entity a write inserts), if any write's cost
  grows with a table, or if apply can decline inside the envelope (the
  obligations forbid it). Also fails if a write batch whose keys spread over
  the key space (nearly every page touched) copies a unit much
  larger than the changed rows (whole pages or per-key containers cloned on
  first touch), or if a rescan re-reads every row of each touched key when
  per-key sums, counts or multisets in the state would let the delta suffice.
* **C3 size**: the state grows with what queries read, not with whole tables;
  a read does not touch the whole state. Fails if your estimate exceeds the
  budget in `scale_principles` (about 25 bytes per row of the largest table
  the query reads, steady; build peak about twice that), if the state keeps a
  map entry per row of the largest table, or if a structure with millions of
  keys (one per entity of a large table) gives each key its own heap
  containers (a `Vec`, a `HashMap`, an `Arc`'d node per key) instead of plain
  records in shared pages. In production the state may spill to NVMe: there it fails only if a
  read or a write would touch many scattered entries (no locality), not for
  its size alone. Size never excuses a slower read or write: a compact
  design that breaks C2 or C7 still fails those.
* **C4 values**: NULLs handled (every NULL-able column the query reads);
  magnitudes sized for production (ids and counts exceed 2^31, sums of
  decimal products exceed i64); totality inside the
  envelope (`verus_kernel.md`): every
  sum or count over joined tuples is exact (the prooflib's exact integer `wide`;
  bags have no unique keys, so join groups are unbounded), no narrow counter
  can overflow, and every value of each parameter's type is answered (LIKE
  patterns and fractions included). Fails if the design is specialized to
  one parameter value (state only for the rows of one category, one pattern,
  one code) or to today's values of a growing domain, or can decline inside the envelope for a reason other than a
  correct answer overflowing the result types.
* **C5 no answer cache**: the state is not a cache of final answers (unless
  the analysis justifies it convincingly).
* **C7 fast reads at scale**: the read path's cost follows the answer, not
  the state. Fails if a read visits a slice that grows with the data while the
  answer does not (ORDER BY ... LIMIT, MAX / MIN, a threshold), sorts a large
  result it could keep pre-ordered, or probes one fine bucket per unit of a
  range parameter. When the ranking value depends on a parameter, the
  analysis must still confine the walk to keys that can contribute (stored
  bounds to skip ranges, an early stop for top-k) and state the keys
  visited; "it must visit them" without that fails. A read visiting more
  than ~1% of the rows the base query scans fails: the base scan is
  parallel, the read is not.
* **C6 provable and persistent**: every structure is a map (or set) keyed by
  tuples whose entries are sums or counts over the database, provable with
  `contracts/proof_method.md`'s patterns, AND persistent: the analysis names
  a structure where a write copies only the path to the keys it changes (the
  shared verified one in the proof library, one proven in another query's
  kernel, or a new generic one when neither exists). It fails if the state would be a `vstd` `HashMap` / `Vec` cloned
  per write, a flat list searched linearly, or an overlay without
  compaction that bounds its depth; or if a new custom encoding (prefix
  arrays, multi-level buckets, compression, packed offsets) comes without
  the cost bound it is needed for and its invariant and proof plan.
* **C8 build**: one pass with O(1) map operations per scanned row. Fails if
  the build does per-row work over many levels or keys (fan out per key
  after aggregating, not per row) or keeps a temporary per row of the
  largest table beyond the state.

**Blocking or not.** Every failed check carries `"blocking": true` or `false`. Only blocking failures send the
analysis back for a revision, which costs a full pass; the others are handed to the kernel agent as notes.
A failure is **blocking** when the design as written is wrong (an answer or a maintenance step that is
incorrect for a concrete write or parameter value), infeasible (it needs a structure or facility that does not
exist and cannot be proved or built here), or does not scale (a read or write whose work grows with a table where the
answer or the change does not, or a state or build peak beyond about twice the budget). A constant-factor gap
(a read at 1-3% of the base scan instead of under 1%, a byte overhead of a few percent over the budget, a
layout that could be tighter) that the kernel agent can close locally is **not blocking**. When in doubt it is not blocking.

### A fix must be buildable

Every `suggestion` of a blocking failure must be implementable with what exists (the proof library, the
shared verified structures, the engine backend's facilities) or with a small, clearly specified primitive addition (name it, its
operations and their cost). If the cheapest correct fix needs a capability that does not exist (a verified structure the library lacks, a runtime mechanism, a new engine hook), say so, and prefer a fix that does not: a weaker
but sound bound, an early stop that stays off until its precondition holds, a plain scan for the rare case. A worst case
within about twice the budget that such a fix leaves is recorded in the check as non-blocking (an optimization item),
not demanded away. A design that can only be fixed with a missing capability that cannot be added in the query's
files fails A1 as infeasible; a fix whose only form is a large new structure is not a blocking suggestion.
