# accelerator-codegen

Generates query accelerators for SQL engines. Given a workload (a schema, parameterized SQL query templates and the
data), an LLM agent pipeline writes, for one query at a time, an accelerator that keeps auxiliary state next to the
engine's tables, maintains it incrementally under writes and answers the query from it. Every step is checked against
the engine's own SQL. There are two pipelines:

- **C++** (the default): a tested C++ accelerator.
- **Verus** (`--mode verus`): an accelerator whose kernel is formally verified in Verus against a spec generated from the SQL.

Both run on DuckDB (through a capture fork) and PostgreSQL, and both take the same inputs.

## Getting started

### 1. Requirements

Linux, `git`, `cmake`, `ninja`, `make`, a C++20 compiler, Python 3.11+, `bwrap` (bubblewrap), the
[Codex CLI](https://github.com/openai/codex) on `PATH`, an OpenRouter API key, and SSH access to the private DuckDB
capture fork (`git@github.com:akhileshvb/accelerator-codegen-duckdb`, branch `skeleton/db-capture`). PostgreSQL also
needs Docker. The Verus pipeline also needs the Verus toolchain (`scripts/install_verus.sh`).

### 2. Set up (once per workload and engine)

```bash
git clone <this repo> accelerator-codegen && cd accelerator-codegen
scripts/bootstrap.sh tpch duckdb       # or: tpch postgres. Idempotent; prints the lines for .env
cp .env.example .env                   # set OPENROUTER_API_KEY and paste the lines bootstrap printed
scripts/install_verus.sh               # only for the Verus pipeline
. pipeline/orchestrator/.venv/bin/activate
```

`scripts/bootstrap.sh <workload> <engine>` checks the prerequisites, installs the orchestrator (`accel`) into a venv,
clones and builds the capture fork (the long step, first run only), makes the data files when absent (TPC-H: SF1 from
the workload's generator), loads them into the iteration database, cuts the test database and builds the engine
backend. Data goes under `$ACCEL_DATA_DIR` (default `.data/`); `ACCEL_DATASET_DIR` points it at existing data files.
Its header lists every override.

### 3. The inputs

A workload is one directory, `workloads/<bench>/`. It is the only thing a team writes; everything else (argument
lists, test database, reference SQL, registrations, the Verus spec) is derived from it. For TPC-H:

| File | What it is |
|---|---|
| [`workloads/tpch/schema.sql`](workloads/tpch/schema.sql) | `CREATE TABLE` statements, in load order; NOT NULL and keys are enforced |
| [`workloads/tpch/queries/q<N>.sql`](workloads/tpch/queries/) (e.g. [`q3.sql`](workloads/tpch/queries/q3.sql)) | one template per query, parameters as `$1..$n` |
| [`workloads/tpch/workload.yaml`](workloads/tpch/workload.yaml) | each query's parameters (name, SQL type, the domain they are drawn from), the dataset variables, the data format and generator, the engines, and the production profile (target scale, fixed tables, what the application writes) |
| [`workloads/tpch/schema_constraints.sql`](workloads/tpch/schema_constraints.sql) | optional: statements applied after loading |
| [`workloads/tpch/test_db_subset.sql`](workloads/tpch/test_db_subset.sql) | optional: the test database's cut (absent: a generic join-closed sample) |
| the data | `<table>.tbl` or `.csv` per table in `ACCEL_DATASET_DIR`; loaded by `scripts/bootstrap.sh` |

The engine side ships with the repo: `backends/<engine>/` and the engine-generic harnesses in `eval/harness/`
(differential tests, parameter sources, benchmark drivers). A query run never writes them.

The run itself takes the query, the engine, the pipeline (`--mode verus` or not) and a models file:
[`pipeline/config/models-demo.yaml`](pipeline/config/models-demo.yaml) is the demo preset (Sol builds, validates,
optimizes, repairs, advises and writes the Verus kernel and proofs; Luna analyzes, reviews and writes tests);
`models-sol.yaml` and `models-luna.yaml` use one family throughout.

The agents start from these inputs alone: they do not read the accelerators already in `accelerators/`.

### 4. Run

A query's workload name is `<bench>_q<N>_aux`.

```bash
accel check tpch_q3_aux --engine duckdb                  # preflight, no model call (~30 s)
accel check tpch_q3_aux --engine duckdb --models-config pipeline/config/models-demo.yaml --models   # + one tiny call per model
accel smoke --workload tpch_q14_aux --engine duckdb      # the whole pipeline with a scripted agent, no model call

# C++ accelerator, real models, in a fresh sandboxed tree
accel canary tpch_q3_aux --engine duckdb --models pipeline/config/models-demo.yaml

# Verus accelerator
accel check tpch_q3_aux --engine duckdb --mode verus     # toolchain, sandbox, databases
accel canary tpch_q3_aux --engine duckdb --mode verus --models pipeline/config/models-demo.yaml

# several queries at once, one worker each (e.g. TPC-H Q6 + Q14)
python -m accel_pipeline.pack --pack tpch_demo_pair
```

`accel canary` builds a clean tree under `$ACCEL_CANARY_HOME/runs/<time>` (or `--work DIR`) and runs there;
`accel run tpch_q3_aux --engine duckdb --models ...` runs in this tree instead. `--resume --work DIR` continues a
stopped canary. Follow a run with `tail -f <run dir>/pipeline.log` or `accel status <run dir>`.

The stages: analysis (the state design), its review, the test suite, implementation, optimization, audit. The
optimization stage stops on a plateau or after its budget (default 120 min); for a demo-length run cap it:
`ACCEL_PIPELINE_OPTIMIZATION_BUDGET_MIN=45 accel canary ...`. A C++ run on TPC-H Q3 with `models-demo.yaml` reaches
optimization in about an hour and costs about $15 in all.

### 5. Results

| What | Where (under the run's tree) |
|---|---|
| C++ accelerator | `accelerators/<bench>/q<N>/<engine>/aux/`, with its tests and bench beside it |
| Verus accelerator | `accelerators/<bench>/q<N>/verus_kit/<crate>/` |
| Speedups (read-only and per write mix), hit rates, time and cost per stage | `pipeline/artifacts/<bench>/q<N>/<engine>/run_summary.md` (Verus: `.../verus_<workload>/run_summary.md`) |
| Where the time and money went | `<run dir>/TIMELINE.md` (`accel timeline <run dir>`) |

## Bring your own workload

To run your own workload, copy [`workloads/kestrel/`](workloads/kestrel/) (small, synthetic, with NULLs, decimals, dates and
text keys), swap in your schema, query templates, parameter domains and data, and run the steps above with its name; nothing
under `pipeline/`, `eval/` or `scripts/` changes. Everything the pipeline derives from it (the reference SQL of a query,
the argument lists, the test database, the registrations) is generated.

```
workloads/kestrel/
  workload.yaml          the facts: engines, datasets, data files, production profile, per-query parameters and their domains
  schema.sql             CREATE TABLE statements, in load order (a foreign key's table first); NOT NULL and keys are enforced
  schema_constraints.sql optional: statements applied after loading (e.g. ALTER ... SET NOT NULL)
  queries/q1.sql         one template per query, parameters as $1..$n in the order workload.yaml declares them
  test_db_subset.sql     optional: your own test-database cut; absent, a generic join-closed sample is made
```

`workload.yaml` (see `workloads/kestrel/workload.yaml`, annotated):

| key | role |
|---|---|
| `engines` | the engines it runs on (a list, or `{aux: [...], base: [...]}`) |
| `datasets` | the environment variable that holds each database path: `iteration` (default `ACCEL_<BENCH>_DB`), `test`, and an optional larger `scale` database (which adds the scale gate) |
| `data` | `format` (`tbl`: `<table>.tbl`, `|`-separated, a trailing `|`; or `csv` with a header) and an optional `generator` command (`{dir}`, `{scale}`) that makes the files when `ACCEL_DATASET_DIR` has none |
| `production` | the data the accelerator must serve in production: `scale` (growth over the iteration data), `fixed` tables, and the application's `writes` in prose |
| `aux_bench_sweep` | `suites`: the write suite of the aux bench |
| `domains` | named value lists the parameters draw from |
| `queries.<N>.parameters` | per `$n`: `name`, SQL `type`, and one domain form (below); `aux:` holds settings and optimization guidance only the aux workload takes |

Domain forms: `choice: [..]` (or a name under `domains`), `int: [lo, hi]`, `decimal: [lo, hi, step]` (`decimals: n` fixes the printed
digits), `date: [lo, hi]` with `step: day|month|year`, `month_in: [lo, hi]`, `derived: "<param> + <n> month|year|day"` or
`{from: <param>, map: {..}}`, `format: "%{a|b}-{1..9}%"` for text and LIKE patterns, and `expr: "0.0001 / sf"` over variables
such as the scale factor. `unique_in: <group>` makes parameters of a group differ (Q16's sizes), `default:` pins the reference
binding, `nullable: true` says a parameter may be NULL. One sampler (`eval/harness/gen_params.py <bench> [sets] [seed]`)
draws every argument list; C++ accelerators, Verus kits, tests and benches all take the same one.

Run it:

```bash
scripts/bootstrap.sh kestrel duckdb                      # loads the data files in schema order (ACCEL_DATASET_DIR = yours)
accel check kestrel_q1_aux --engine duckdb               # the workload bundle, the data, the engine
accel run kestrel_q1_aux --dry-run                       # every stage prompt rendered, no model call
```

A query's workload name is `<bench>_q<N>` (the stateless kernel) or `<bench>_q<N>_aux` (the aux-state accelerator); add
`--mode verus` for the Verus pipeline. The pipeline's own policy (gates, write paths, allowed commands) lives in
`pipeline/config/` with defaults that name no benchmark.

## Build

DuckDB (needs the capture fork, branch `skeleton/db-capture` with `DatabaseCaptureRegistry`, `OnCommitWithContext` and `ActiveWriterStarts`; found as the sibling checkout `../duckdb-dbcapture`, or set `ACCEL_DUCKDB_ROOT`):

```bash
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DACCEL_CODEGEN_ENGINE=duckdb -DACCEL_ENABLE_PARALLEL_KERNELS=ON -DBUILD_TESTING=ON
cmake --build build
```

`ACCEL_ENABLE_PARALLEL_KERNELS` builds the multithreaded TPC-H variants.
`ACCEL_AUX_COST_MODEL_DIR` (runtime env) names a subdirectory of each query's
`config/` to prefer when looking up cost models.

Every backend, whatever the engine, is built, started and loaded through its own
`backends/<engine>/host.sh` (`build`, `up`, `load`, ...; see
`pipeline/prompts/engine_backend/host_contract.md`), which the engine_backend pipeline generates.

Verus kits (need the Verus toolchain: `scripts/install_verus.sh` unpacks the pinned release under `tools/verus` and
installs the Rust toolchain it names; `VERUS_BIN` names another install):

```bash
scripts/build_verus_crate.sh <crate_dir> <name> [--verify-only | --rlib | ...]   # one kit
scripts/build_verus_world.sh <bench>                                              # all kits of a bench plus the one global store
```

Output goes to `build-verus/` (`ACCEL_VERUS_LIB_DIR`); CMake links each kit
whose library exists.

## Concurrent pipelines

Pipelines that run at once on one host (a pack, or separate trees) share it through `ConcurrencyConfig` (the `concurrency:` block of
`pipeline/config/default.yaml` overrides its defaults). Each run claims one of `workers` disjoint CPU sets (a host-wide flock slot) and
pins itself to it, so its agent, builds (`ACCEL_BUILD_JOBS`, `ACCEL_CTEST_JOBS`, `CMAKE_BUILD_PARALLEL_LEVEL`),
gates and engine instances stay inside it. Benchmarks (the bench, baseline, profile, sf10 and calibration gates,
`run_quick_benchmark` at the acceptance tier) queue first come first served for the host-wide measurement lease
and run on the reserved measurement CPUs, which no worker uses; the quick tier runs without the lease and says
when the host is loaded. Locks live in `/dev/shm/accel-pipeline-<uid>` (`ACCEL_HOST_LOCK_DIR`), so they span every
tree on the host, and they are flocks: a crashed holder releases them. `ACCEL_CONCURRENT_WORKERS` and
`ACCEL_MEASURE_CORES` override the config; `ACCEL_MEASURE_LEASE=0` turns the lease off.

## Layout checks

```bash
python3 scripts/check_backend_query_free.py     # backends name no query
python3 scripts/check_layer_includes.py         # include direction between layers
cd pipeline/orchestrator && pytest tests/test_substrate_never_writable.py
```

The write policy (`write_ownership.py`) is enforced on agent steps: codex runs under a bubblewrap
sandbox (`sandbox:`, default `bwrap`) that mounts `substrate/` and `workloads/`
read-only, and after every stage the paths it changed are checked against each layer's owner
(`write_policy: enforce | warn | off`).

## Running tests and binaries

Run test and benchmark binaries from the repository root: cost-model paths
(`accelerators/<bench>/q<N>/config/...`) are relative to the working directory.

The per-query test suite (`accelerators/<bench>/q<N>/tests/workload/`: fixed tuples, a parameter
domain, write transactions, a write mix; written by the pipeline's `test_suite` stage and frozen after it)
is one format for the C++ and the Verus pipelines (`pipeline/prompts/shared/test_suite.md`). The C++ gates
(`aux_correctness`, `quick_check`) run it with a fresh seed each time, printed and kept in the gate result;
`ACCEL_SUITE_SEED=<seed>` repeats a run.

Verus kit correctness (differential + concurrent snapshots, per kit, from the
suite and `workloads/tpch/schema_constraints.sql`):

```bash
TEST_DB=<tpch_test.duckdb> scripts/run_verus_kit_tests.sh <build_dir> [queries]
python3 scripts/gen_verus_kit_params.py [--check]   # params.sql of every kit + the schema constraints
```

## Running the pipeline

Needs Python 3.11+, the [Codex CLI](https://github.com/openai/codex) on `PATH`, and `OPENROUTER_API_KEY` (in the
environment or in `.env`, copied from `.env.example`). Stages, models and presets are in `pipeline/config/models.yaml`.

```bash
python3 -m venv pipeline/orchestrator/.venv && pipeline/orchestrator/.venv/bin/pip install -e "pipeline/orchestrator[dev]"   # installs `accel` (scripts/bootstrap.sh does it)

accel check tpch_q14_aux                                 # preflight, ~30 s, no model call; --models also probes each model
accel smoke                                              # happy path with a scripted agent, minutes, no model call
accel smoke --adversarial                                # every guardrail case (--case NAME for one), ~10 min
accel canary tpch_q14_aux --models models.yaml           # real models, fresh sandboxed clean tree, ~20-30 min, ~$1
accel run tpch_q3_aux --engine <engine>                    # one query end to end in this tree
accel status <run dir>                                   # stage, last events, cost so far
accel timeline <run dir>                                 # where the time and the money went
accel check tpch_q21_aux --mode verus                    # Verus preflight: toolchain, sandbox, databases, models; no build, no model call
accel smoke --mode verus --workload tpch_q21_verus_smoke   # the Verus pipeline on recorded agents (replay), no model call
accel canary tpch_q3_aux --mode verus --models M.yaml    # the Verus pipeline with real models in a fresh clean tree
accel run tpch_q21_aux --mode verus                      # Verus pipeline for one query (in this tree)
accel run engine_<engine>                                # engine backend onboarding
python -m accel_pipeline.pack --pack tpch_aux_parallel  # many runs, one worker each
```

- `accel run WORKLOAD` runs analysis, test_suite, implementation, optimization and audit. `--stage S` runs one
  stage, `--until S` pauses after stage S (`--resume` continues with the next), `--resume` continues a stopped or
  paused run, `--dry-run` renders prompts without a model, `--models FILE` and `--model STAGE=PRESET` choose
  models, `--mode verus` runs the Verus pipeline. `--query` defaults to the workload's query; an engine backend is
  onboarded with `accel run engine_<engine> --query 0`. Run state, events and results go to
  `pipeline/artifacts/<bench>/q<N>/<engine>/`; `accel_pipeline.run_pack` runs many queries, one worker each.
- `accel canary` builds the tree under `$ACCEL_CANARY_HOME/runs/<time>` (or `--work DIR`), runs the pipeline in the
  real sandbox with the models file and writes `TIMELINE.md` in that directory: read it before a big run. `--until S`
  stops after a stage, `--resume --work DIR` continues that run with the pipeline of `--rev`. `accel status` and
  `accel timeline` take that directory (or any tree).
- Before a real run, `accel check`, `accel smoke --adversarial` and a canary must be green on the pipeline commit
  the run records. The checks, in the sandboxes the run uses: `perf stat` returns counters; the codex command line
  carries the configured window and compaction settings; the MCP server serves every stage's tools and answers
  parallel data-tool calls; gate scripts do not paste log text into Python source; the test database exists or can
  be built; the thread-sanitizer build dir is writable; every stage prompt renders with only existing paths.
  `accel run` repeats the preflight before any model call. Each adversarial case has a scripted agent misbehave in
  one way (rebuild-on-write, a serial build, a data race, no quick_check, a dismissed check, a false blocker, no
  edits, ...) and must be stopped by its guardrail; `xfail` marks in `pipeline/orchestrator/tests/smoke/fixtures/cases.json`
  are guardrails not built yet. The happy path fails on any stage, gate or repair round that did not go clean.
- The Verus pipeline (`--mode verus`) runs on the run's `--engine` (default: the workload's first): the engine's profile
  names its Verus kit runner (`query_host.verus_runner`) and its SQL facts, and everything engine-specific goes
  through `backends/<engine>/host.sh`. It needs `scripts/install_verus.sh` once (`accel check --mode verus` says what is
  missing), and its first run compiles sql2verus (about 5 minutes, cached in `~/.cache/accel_verus`). Its agent steps
  are sandboxed one by one, so the run itself is on the host: `accel canary --mode verus` builds the tree with
  `scripts/make_verus_clean_tree.sh --rev REV --no-env` (a hand-made clean tree: `scripts/make_verus_clean_tree.sh DEST`),
  and `accel smoke --mode verus` replays the reference kit of the query as the agents' work
  (`pipeline/orchestrator/tests/smoke/verus_replay.py`): every gate runs for real, no model is called.
  An engine whose backend lacks a runner mode the gates call is refused by `accel check --mode verus` before any build
  (the Postgres runner has `validate`, `differential` and `snapshots` but not `bench`, `bench_writes`, `sql`, `exec`, `record`).
- `accel smoke` and `accel canary` run from a source checkout (their fixtures are not in clean trees). Add a
  workload or engine as fixture data next to them; the known-good accelerator is taken from the revision under test.
  `ACCEL_HOST_LOCK_DIR` should name the lock directory of the real runs
  so benchmarks queue behind theirs.

The primitives catalogue is `accelerators/prims/README.md`; the runtime contracts backends implement are in
`substrate/aux/runtime/README.md`.

## Layers

`substrate/` includes nothing from `backends/` or `accelerators/`, and `backends/` includes nothing from `accelerators/`
(`scripts/check_layer_includes.py`).

| Layer | Directory | Who writes it |
|---|---|---|
| Substrate: engine-agnostic aux-state core, state store, maintenance policy, runtime | `substrate/aux/{core,state,maintenance,runtime}` | people; read-only to the pipeline |
| Substrate: Verus libraries, host kit, SQL-to-Verus-spec generator | `substrate/verus/{common,store,kit,sql2verus}` | people; read-only to the pipeline |
| Engine backends (DuckDB, PostgreSQL, MySQL): generic registry and dispatch, no query named | `backends/<engine>/{state,engine,api,tests}`; engine-specific eval drivers in `tests/harness`, `bench` | the `engine_backend` pipeline run (or people) |
| Shared primitives (copy-on-write containers, SQL value semantics) and the Verus proof library | `accelerators/prims`, `accelerators/prooflib` | pipeline tools `primitive_publish`, `prooflib_publish` (additions only) |
| Per-query accelerators | `accelerators/<bench>/q<N>/` | the query pipeline runs |
| Workloads: schema, query templates, parameter domains | `workloads/<bench>/` ([Bring your own workload](#bring-your-own-workload)) | people |
| Evaluation: differential harness, tests, comparison and benchmark drivers | `eval/{harness,tests,compare,bench}` | people |
| Pipeline: orchestrator, prompts, gates, config, artifacts | `pipeline/` | people |

Query runs never write `backends/`; when a query needs something from a backend
they record a request (`backend_addition_record`) for an `engine_backend` run.
## Directory map

```
substrate/aux/        core/ (cost model, calibration, registry), state/ (versioned store, footprint),
                      maintenance/ (action selector), runtime/ (engine slots, runtime host), tests/
substrate/verus/      common/, store/ (crate verus_substrate), kit/ (host side), sql2verus/
backends/<engine>/    state/ engine/ api/ tests/ bench/   (api/catalog = the query registry)
accelerators/prims/   generic data-structure primitives (README.md catalogue)
accelerators/prooflib/ shared Verus proof library
accelerators/<bench>/ common/, verus_world/, q<N>/
  q<N>/               cost_model.hpp  layout.hpp  <engine>/{base,aux}/  verus_kit/<crate>/
                      config/[verus/]  tests/  bench/
workloads/<bench>/    workload.yaml schema.sql queries/q<N>.sql   (tpch, sec_edgar, kestrel)
eval/                 harness/ tests/ compare/ bench/, experiments/ (paper experiments)
pipeline/             orchestrator/ config/ prompts/ gates/ templates/ verus/ clean_tree/
scripts/              build, calibration, data-loading and layout-check scripts
cmake/                CMake modules
```

Headers sit next to their sources; there is no `include/` tree. Include roots
are the repository root and `accelerators/` (for example
`#include "substrate/aux/core/aux_cost_model_path.hpp"`).
## Paper artifact

Generated code:

- Tested (C++) accelerators: `accelerators/<bench>/q<N>/<engine>/{base,aux}/` (base = stateless, aux = stateful)
- Verified (Verus) accelerators: `accelerators/<bench>/q<N>/verus_kit/<crate>/`, plus each bench's global store in `accelerators/<bench>/verus_world/`
- Engine backends (DuckDB, PostgreSQL, MySQL): `backends/<engine>/`
- The fixed substrate they are built on: `substrate/aux/` (C++) and `substrate/verus/` (Verus store, host kit, `sql2verus`, which is QSem)

Experiments: one directory per experiment under `eval/experiments/`, each with
- `data/`: the paper run's results
- a plot or summary script that regenerates the paper's numbers from `data/`
- `scripts/`: the drivers that produced `data/`

The drivers name their inputs (databases, refresh sets, builds) through env vars; each driver's header says what it needs and which commit the paper run used.

| Paper | Directory | Regenerate | Run (in `scripts/`) |
|---|---|---|---|
| Fig. 1 | `refresh_stream_sf20` | `plot_fig1.py` | `drive_headline_T15.sh`, `drive_writerate.sh` (read-only panel: `readonly_sf20`) |
| Fig. 5, §6.5 | `readonly_sf20` | `plot_fig5.py` | `run_cpp_read_40t_pk.sh`, `run_stateless_40t_pk.sh`, `run_both_pk.sh`, `run_socket0_40t.sh` (GenDB, Bespoke OLAP) |
| Fig. 7 | `sec_edgar_sf3` | `plot_fig7.py` | `drive_duckdb_read.sh`, `drive_pg_read.sh` |
| Fig. 8A | `refresh_stream_sf20` | `plot_fig8.py` | `drive_writerate.sh` |
| Fig. 8B/C, §6.3 pg_ivm | `pg_ivm_sf20` | `plot.py` (panel-B CSV), then `refresh_stream_sf20/plot_fig8.py` | `finish_mv.sh`, `mv_prep.sh`, `phase1.sh`, `sweep_accel.sh`, `ro_rerun.sh` |
| Table 3 (SF=30) | `qphh` | `summarize.py` | `run_sf30.sh` |
| Fig. 9 | `q1_maintenance` | `plot_fig9.py` | `run.sh` |
| Fig. 10 | `ablation` | `plot_fig10.py` | |
| §6.2, 1 vs 40 threads | `threads_1v40` | `summarize.py` | `run.sh` |

Plot scripts take an optional output directory, for example `python3 eval/experiments/readonly_sf20/plot_fig5.py /tmp/out`.
