# Verus pipeline: tests aimed at the design ({{benchmark}} q{{query}})

The tests in `tests/` were written from the query, the schema and the data alone, before the design existed.
Now the design is frozen. Read `query/`, `spec/gen_spec.rs`, `inputs/q.inputs` and the tests in `tests/`, then add
what only the design can motivate.

Add only the tests aimed at `inputs/q.inputs`: a write that makes each declared rescan run (on the keys it is keyed
by, including keys that enter and leave), and the edge cases of each declared delta (the rows and columns it drops or
keeps, duplicates, key changes). Existing files stay as they are (the tests only grow); new `txns/` files go after the
existing ones and follow the same rules as the others (schema-valid, run in sequence, realistic, target rows in
answers). Check them with `verus_validate_tests`, then stop.

{{include:shared/rules.md}}
