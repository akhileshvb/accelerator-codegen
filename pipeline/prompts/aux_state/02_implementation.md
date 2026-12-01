# Stage 2: implement the aux-state accelerator for **{{display_name}}** **Q{{query_number}}**

Build the design in the analysis below as a correct, fast, parallel, thread-safe module with copy-on-write state, sized for SF3000.

## Working first: a passing `quick_check` about 10 minutes into the stage

The orchestrator expects a correct accelerator that passes `quick_check` early (it nudges you at 10 minutes without one and ends the turn with a directed resume at 20). Build in two steps.

**Step 1, the working version (until `quick_check` is green).** The selected design in its simplest correct form: its state in the primitives its `state_storage` names, the read following `composition_rule` exactly (same predicates as the SQL fallback, every parameter value answered, NULL included), every write given the action `mutation_coverage` gives it (an incremental `ApplyDelta` or partition-local update, never a `RebuildOnly` request or a rebuild per write, unless the analysis chose a rebuild for that table and justifies it), built through the partitioned build. Nothing else yet: no secondary index, no second read path or cost-based dispatch, no early-stop refinement, no SIMD. Leave out anything the critic's notes, the analysis's `performance_hypotheses` or its "later" items put after the base design: those are optimization work. Reuse catalogued primitives; a primitive a component needs and the catalogue lacks is written and published (`primitive_publish`; generic, tested, additions only; `cow_primitives.md`), but only the operations the working version calls, in its simplest correct form (no tuning, no variants), and one at a time: if one takes more than a few minutes, use a simpler catalogued primitive with a coarser unit and note the gap for optimization. If a capability the design needs does not exist, build the working version without it (a plain scan or a bound that needs no new primitive) and record it.

**Step 2, the rest of the design (after `quick_check` is green).**

- **State:** every component in the primitive its `state_storage` entry names; no private COW containers, no deep copy of state per commit.
- **Reads:** call `RecordPartitionsRead(units, bytes)` once per read with what it visited.
- **Writes:** a `supported_delta` write is a touched-path COW update whose cost follows the touched rows. A rebuild or resync for it is a defect (also in step 1: at full scale it makes every write a full scan), except where the analysis lists one or the cost model (`ChooseMaintenance`, honest `MaintenanceRequest`) picks it for a refresh-sized batch. A write that duplicates a key the query joins or groups on gets the exact answer (handled, or SQL fallback while keys are not unique).
- **Parallel and thread-safe:** build through `core::PartitionedBuild` and the scan role's partitioned scan; data-proportional work in `Execute`, build and maintenance splits with `ParallelReduce` / `ParallelEach`, with identical results at any thread count including 1. Thread caps come only from the substrate's thread budget (`ACCEL_AUX_THREADS`, and `ACCEL_AUX_READ_THREADS` / `_BUILD_THREADS` / `_MAINT_THREADS` per phase); never a hard-coded or hardware-derived count. Maintenance does its engine lookups first, serially. A serial build or refresh is a defect.
- **Scale:** containers sized from table statistics / `DataScaleRows()`, 64-bit keys, offsets and counts (narrow only with a checked cast), sums in 128 bits, exact decimals (`scale_factor_contract.md`).
- **Low level:** SIMD inner loops with a scalar fallback, cache-conscious layout, branch-free predicates, prefetch, no per-row allocation (`low_level_execution.md`). Target: reads at least 20x faster than the engine's own SQL for the same binding.
- If part of the plan cannot be built, keep the rest and call `request_structural_reanalysis` with the evidence (`ask_advisor` first). Never substitute a simpler design silently.

## Work like this

1. **Write a small engine-free oracle test first** (`accelerators/{{benchmark_name}}/q{{query_number}}/tests/agent_oracle.cpp`): random rows and random commits (inserts, deletes, updates, key moves, duplicates) applied to your state and to a brute-force answer, compared after each commit. It runs in seconds and catches maintenance bugs long before a gate.
2. **`quick_check` after every edit** (pass the oracle as a target). It runs the module's tests and the whole frozen suite on the small subset at N and 1 threads, and reports each write's maintenance action and projected full-scale cost, build time and thread speedup, and the measurement from its first pass: `read` (speedup over the engine's SQL), `write_mix` (per write point: workload speedup and the share of reads the accelerator served) and `maintenance` (action counts per table). Fix what it reports first: a rebuild where the analysis is incremental, a hit rate that falls at a write point (it fails the check and names the table whose writes rebuild), a build that does not scale, a slow read. The exit holds the sweep to the same numbers: reads near what the analysis's units predict, hits kept under writes, every write mix faster than the SQL.
3. **`quick_check(sanitizer="thread", threads=N)`** after touching concurrent code: seconds, on a tiny database.
4. **`run_profile`** when a number is off: a short perf profile of the read and write paths with the top hot spots.
5. **Heavy checks run once, at stage exit, started by the orchestrator:** the full-size differential, stress, TSAN and benchmark. Do not run full-size binaries from the shell. One early `request_gate(<gate>, background=True)` after a green `quick_check` is fine; read it once with `gate_status`.
6. **Stuck on one failure for ~10 minutes,** or about to call part of the plan unbuildable: `ask_advisor`.

The frozen test suite (`tests/workload/`) is the acceptance. Never edit it; a test you can show is wrong goes to `{{artifacts_path}}/test_suite_change_request.md` (the test, the evidence, what is right).

**You own** the query's module, finalize, layout, tests, benchmark, calibrator, cost-model config and registrations. **Not yours:** `pipeline/`, `substrate/`, `backends/`, `cmake/`, other queries, and `accelerators/prims/` except through `primitive_publish` (`agent_boundary.md`). Edits there are reverted. If one blocks you, adapt in your own files and record the deviation; `report_blocker` only when you cannot, and the orchestrator re-checks and hands the result back for you to adapt.

{{hard_guidelines}}

{{fast_loop}}

## Design contract

```json
{{implementation_context_json}}
```

Full analysis: `{{full_analysis_path}}` (re-read the part you are implementing) · Workload SQL: `{{reference_sql_path}}`

{{critic_notes}}

{{implementation_bootstrap}}

## Wiring

- **Register everywhere** a peer aux query is registered for host `{{engine_name}}` (`registration_checklist.md`): replace the scaffolded declining registration in place, keeping the accelerator id and table function.
- **Benchmark** `benchmark_q{{query_number}}_aux.cpp`: the write-frequency sweep per `bench_sweep_contract.md`, from a peer's, with the shared sweep and invalidating-probe helpers.
- **Calibrator** `calibrate_q{{query_number}}_aux_cost_model.cpp`: the thin wrapper over the shared calibration helper; `accelerators/{{benchmark_name}}/q{{query_number}}/cost_model.hpp` names the config directory (`{{cost_model_config}}`). Populate `interference_us` in `StageMaintenance` from `CostModelParams.interference_*`.
- The module unit test is shared (`unit_test_contract.md`): no per-query unit test; the catalog probe and arguments follow the reference SQL predicate contract above.
- Build harnesses with `backends/{{engine_name}}/host.sh` (`build`, `sql`, `run`; `query_host_bootstrap.md` when a harness lacks this query).

{{backend_api}}
{{accelerator_engine_profile}}
{{engine_host_discovery}}

## Done when

`quick_check` (plain and thread-sanitized) is green with no rebuild-like write, hits kept at every write point and a scaling build, your oracle test passes, the scale verification set of `scale_factor_contract.md` ran (shifted-key and inflated-value databases with writes, at 1 and N threads), and step 2 is implemented, except what the critic's notes or the analysis put into optimization. Then end your turn: the orchestrator runs the exit checks and sends you anything that fails.

{{shared_docs_reference}}

{{agent_boundary}}

{{constraints}}
