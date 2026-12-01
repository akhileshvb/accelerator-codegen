# Verus pipeline: audit the generated spec ({{benchmark}} q{{query}})

`spec/gen_spec.rs` was generated from `query/query.sql` (with
`query/schema.sql`) by a deterministic translator. Every proof downstream is
checked against it, so it must mean exactly what the SQL means.

Go through the SQL, then the spec's definitions (`Db`, `Params`, the row and
helper functions, `query_result` and what it requires of `out`), both inlined
below. Check:

* the rows and columns each table contributes, as bags (duplicates kept);
* every predicate: comparisons, `EXISTS`/`NOT EXISTS` and their correlation,
  `IN`, `LIKE`, `CASE`, arithmetic and its types (decimal scales, dates);
* NULL semantics (three-valued logic, NULLs in aggregates and comparisons);
* grouping keys, aggregates (COUNT/SUM/AVG/MIN/MAX, DISTINCT), HAVING;
* the output: columns, ORDER BY (direction, ties), LIMIT, text comparison
  (byte order);
* parameters ($n) and their types. A parameter is never NULL unless the workload declares it `nullable`: the host
  refuses a NULL argument for the others, so their `Params` field rightly has no NULL value. A declared nullable
  parameter is an `Option` in `Params`, and its NULL must follow three-valued logic.

A floating-point aggregate (SUM/AVG over a DOUBLE) has no single SQL result:
the engine's value depends on the order it adds the rows in (threads, plan).
The spec therefore accepts any value within the IEEE-754 rounding bound of the
exact value (`float_within`), and ORDER BY and LIMIT over such a column follow
the values chosen. That is the intended meaning, not an issue. Check that the
bound's arguments are right: the exact sum, the sum of absolute values, and the
number of roundings.

You may run read-only SQL on the test database (`verus_sql`) to settle a
question with data.

Write `analysis/spec_audit.json`:
`{"verdict": "ok" | "issues", "issues": [{"where": "...", "sql": "...", "spec": "...", "why": "..."}], "notes": "..."}`.
Only report real differences in meaning ("issues" stops the pipeline: the
translator must be fixed).

## Material

You have these files in full below: do not re-read them. Work from this text and answer in a few steps; use tools only to check something against data (`verus_sql`).

{{file:query/query.sql}}

{{file:query/schema.sql}}

{{file:spec/gen_spec.rs}}

{{include:shared/rules.md}}
