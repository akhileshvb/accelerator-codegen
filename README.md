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

A query's workload name is `<bench>_q<N>_aux` (`<bench>` a directory under `workloads/`, `N` a `queries/q<N>.sql`).
Run from the repository root with the venv active.

```bash
accel check tpch_q3_aux --engine duckdb                  # preflight, no model call (~30 s)
accel check tpch_q3_aux --engine duckdb --models-config pipeline/config/models-demo.yaml --models   # + one tiny call per model

# C++ pipeline
accel run tpch_q3_aux --engine duckdb --models pipeline/config/models-demo.yaml

# Verus pipeline
accel check tpch_q3_aux --engine duckdb --mode verus     # toolchain, sandbox, databases
accel run tpch_q3_aux --engine duckdb --mode verus --models pipeline/config/models-demo.yaml

# several queries at once, one worker each (e.g. TPC-H Q6 + Q14)
python -m accel_pipeline.pack --pack tpch_demo_pair
```

`--engine postgres` runs on PostgreSQL. `--resume` continues a stopped run. `accel status .` shows the stage, the
last events and the cost so far.

The stages: analysis (the state design), its review, the test suite, implementation, optimization, audit. The
optimization stage stops on a plateau or after its budget (default 120 min); for a demo-length run cap it with
`ACCEL_PIPELINE_OPTIMIZATION_BUDGET_MIN=45 accel run ...`. A C++ run on TPC-H Q3 with `models-demo.yaml` reaches
optimization in about an hour and costs about $15 in all.

### 5. Results

| What | Where |
|---|---|
| C++ accelerator | `accelerators/<bench>/q<N>/<engine>/aux/`, with its tests and bench beside it |
| Verus accelerator | `accelerators/<bench>/q<N>/verus_kit/<crate>/` |
| Speedups (read-only and per write mix), hit rates, time and cost per stage | `pipeline/artifacts/<bench>/q<N>/<engine>/run_summary.md` (Verus: `.../verus_<workload>/run_summary.md`) |
| Where the time and money went | `accel timeline .` |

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
| `queries.<N>.parameters` | per `$n`: `name`, SQL `type`, and one domain form (below) |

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

Stages, models and presets are in `pipeline/config/models.yaml`; `scripts/bootstrap.sh` installs `accel` into
`pipeline/orchestrator/.venv`.

```bash
accel check tpch_q14_aux                                 # preflight, ~30 s, no model call; --models also probes each model
accel smoke                                              # the C++ pipeline with a scripted agent, minutes, no model call
accel smoke --adversarial                                # every guardrail case (--case NAME for one), ~10 min
accel smoke --mode verus --workload tpch_q21_verus_smoke # the Verus pipeline on recorded agents (replay), no model call
accel run tpch_q3_aux --engine <engine>                  # one query end to end
accel run tpch_q21_aux --mode verus                      # the Verus pipeline for one query
accel run engine_<engine>                                # engine backend onboarding
accel status <tree>                                      # stage, last events, cost so far
accel timeline <tree>                                    # where the time and the money went
python -m accel_pipeline.pack --pack tpch_aux_parallel   # many runs, one worker each
```

- `accel run WORKLOAD` runs analysis, test_suite, implementation, optimization and audit. `--stage S` runs one
  stage, `--until S` pauses after stage S (`--resume` continues with the next), `--resume` continues a stopped or
  paused run, `--dry-run` renders prompts without a model, `--models FILE` and `--model STAGE=PRESET` choose
  models, `--mode verus` runs the Verus pipeline. `--query` defaults to the workload's query; an engine backend is
  onboarded with `accel run engine_<engine> --query 0`. Run state, events and results go to
  `pipeline/artifacts/<bench>/q<N>/<engine>/`.
- `accel check` runs the preflight in the sandboxes the run uses: `perf stat` returns counters; the codex command
  line carries the configured window and compaction settings; the MCP server serves every stage's tools; the test
  database exists or can be built; the thread-sanitizer build dir is writable; every stage prompt renders.
  `accel run` repeats it before any model call. Each `accel smoke --adversarial` case has a scripted agent misbehave
  in one way (rebuild-on-write, a serial build, a data race, no quick_check, a dismissed check, a false blocker, no
  edits, ...) that its guardrail must stop.
- The Verus pipeline (`--mode verus`) runs on the run's `--engine`: the engine's profile names its Verus kit runner
  and its SQL facts, and everything engine-specific goes through `backends/<engine>/host.sh`. It needs
  `scripts/install_verus.sh` once (`accel check --mode verus` says what is missing), and its first run compiles
  sql2verus (about 5 minutes, cached in `~/.cache/accel_verus`). On PostgreSQL its runner does not yet have the
  benchmark modes, so `accel check --mode verus --engine postgres` refuses it.

The primitives catalogue is `accelerators/prims/README.md`; the runtime contracts backends implement are in
`substrate/aux/runtime/README.md`.

## Layers

`substrate/` includes nothing from `backends/` or `accelerators/`, and `backends/` includes nothing from `accelerators/`
(`scripts/check_layer_includes.py`).

| Layer | Directory | Who writes it |
|---|---|---|
| Substrate: engine-agnostic aux-state core, state store, maintenance policy, runtime | `substrate/aux/{core,state,maintenance,runtime}` | people |
| Substrate: Verus libraries, host kit, SQL-to-Verus-spec generator | `substrate/verus/{common,store,kit,sql2verus}` | people |
| Engine backends (DuckDB, PostgreSQL, MySQL): generic registry and dispatch, no query named | `backends/<engine>/` | agentic pipeline |
| Shared primitives and the Verus proof library | `accelerators/prims`, `accelerators/prooflib` | agentic pipeline |
| Per-query accelerators | `accelerators/<bench>/q<N>/` | agentic pipeline |
| Workloads: schema, query templates, parameter domains | `workloads/<bench>/` | people |
| Evaluation: differential harness, tests, benchmark drivers | `eval/` | people |
| Pipeline: orchestrator, prompts, gates, config | `pipeline/` | people |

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
eval/                 harness/ tests/ compare/ bench/
pipeline/             orchestrator/ config/ prompts/ gates/ templates/ verus/ clean_tree/
scripts/              build, calibration, data-loading and layout-check scripts
cmake/                CMake modules
```

Headers sit next to their sources; there is no `include/` tree. Include roots
are the repository root and `accelerators/` (for example
`#include "substrate/aux/core/aux_cost_model_path.hpp"`).
