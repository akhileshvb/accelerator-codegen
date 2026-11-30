from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from accel_pipeline.config import find_repo_root, load_workload_spec
from accel_pipeline.params import DomainError, Sampler, draw_document, reference_sql, split_arguments, validate

REPO_ROOT = find_repo_root()


def sampler(*params: dict, domains: dict | None = None, variables: dict | None = None) -> Sampler:
    return Sampler(list(params), domains, variables)


def test_each_form_draws_inside_its_domain() -> None:
    s = sampler(
        {"name": "n", "type": "INTEGER", "int": [3, 5]},
        {"name": "c", "type": "VARCHAR", "choice": ["a", "b"]},
        {"name": "d", "type": "DECIMAL", "decimal": [0.02, 0.09, 0.01]},
        {"name": "m", "type": "DATE", "month_in": ["1993-01-01", "1993-06-01"]},
        {"name": "y", "type": "DATE", "date": ["1993-01-01", "1997-01-01"], "step": "year"},
        {"name": "f", "type": "VARCHAR", "format": "%{x|y}-{1..3}%"},
    )
    for drawn in s.sets(40, 1, 1):
        v = drawn["params"]
        assert 3 <= int(v["n"]) <= 5 and v["c"] in "ab"
        assert 2 <= round(float(v["d"]) * 100) <= 9
        assert dt.date.fromisoformat(v["m"]).day == 1 and "1993-01" <= v["m"][:7] <= "1993-06"
        assert v["y"] in {f"{year}-01-01" for year in range(1993, 1998)}
        assert v["f"][0] == "%" and v["f"][1] in "xy" and v["f"][2] == "-" and v["f"][3] in "123"


def test_derived_dates_and_literals() -> None:
    s = sampler(
        {"name": "start", "type": "DATE", "month_in": ["1993-01-01", "1993-01-01"]},
        {"name": "end", "type": "DATE", "derived": "start + 3 month"},
        {"name": "qty", "type": "DECIMAL", "decimal": [24, 24, 1], "decimals": 2},
        {"name": "name", "type": "VARCHAR", "choice": ["O'Neil"]},
    )
    (only,) = s.sets(1, 1, 1)
    assert only["args"] == "DATE '1993-01-01', DATE '1993-04-01', 24.00, 'O''Neil'"


def test_derived_map_and_named_domains() -> None:
    s = sampler(
        {"name": "nation", "type": "VARCHAR", "choice": "nations"},
        {"name": "region", "type": "VARCHAR", "derived": {"from": "nation", "map": "regions"}},
        domains={"nations": ["FRANCE"], "regions": {"FRANCE": "EUROPE"}},
    )
    assert s.sets(1, 1, 1)[0]["args"] == "'FRANCE', 'EUROPE'"


def test_unique_in_group_draws_distinct_values() -> None:
    s = sampler(*({"name": f"s{i}", "type": "INTEGER", "int": [1, 8], "unique_in": "sizes"} for i in range(8)))
    for drawn in s.sets(10, 1, 1):
        assert sorted(int(x) for x in drawn["params"].values()) == list(range(1, 9))


def test_expr_over_variables_and_default_pin() -> None:
    s = sampler(
        {"name": "frac", "type": "DOUBLE", "expr": "0.0001 / sf", "decimals": 9},
        {"name": "k", "type": "INTEGER", "int": [1, 100], "default": 7},
        variables={"sf": 20},
    )
    assert s.sets(1, 1, 1)[0]["args"].startswith("0.000005000, ")
    assert s.arguments(s.reference()) == "0.000005000, 7"


def test_same_seed_same_sets_and_seed_changes_them() -> None:
    s = sampler({"name": "n", "type": "INTEGER", "int": [1, 10**6]})
    assert s.sets(5, 3, 1) == s.sets(5, 3, 1)
    assert s.sets(5, 3, 1) != s.sets(5, 4, 1)


@pytest.mark.parametrize("params, message", [
    ([{"name": "a", "type": "INTEGER"}], "exactly one of"),
    ([{"name": "a", "type": "INTEGER", "int": [1, 2], "choice": [1]}], "exactly one of"),
    ([{"name": "a", "type": "INTEGER", "int": [5, 1]}], "is empty"),
    ([{"name": "b", "type": "DATE", "derived": "a + 1 day"}], "not an earlier parameter"),
    ([{"name": "a", "type": "VARCHAR", "choice": "missing"}], "no domain named"),
    ([{"name": "a", "int": [1, 2]}], "SQL type"),
])
def test_declaration_problems(params: list[dict], message: str) -> None:
    assert any(message in p for p in validate(params))
    with pytest.raises(DomainError):
        Sampler(params)


def test_reference_sql_drops_comments_and_binds_every_placeholder() -> None:
    s = sampler(*({"name": f"p{i}", "type": "INTEGER", "int": [i, i]} for i in range(1, 11)))
    assert reference_sql("-- note $1\nSELECT $1, $2, $10\n", s) == "SELECT 1, 2, 10\n"


def test_split_arguments_respects_quotes() -> None:
    assert split_arguments("DATE '1993-01-01', 'a, b', 24.00") == ["DATE '1993-01-01'", "'a, b'", "24.00"]


@pytest.mark.parametrize("bench", sorted(p.parent.name for p in (REPO_ROOT / "workloads").glob("*/workload.yaml")))
def test_every_declared_workload_draws_and_numbers_its_placeholders(bench: str) -> None:
    spec = load_workload_spec(REPO_ROOT, bench)
    document = draw_document(spec, 3, 1)
    for q, entry in spec["queries"].items():
        template = (REPO_ROOT / "workloads" / bench / "queries" / f"q{q}.sql").read_text(encoding="utf-8")
        arity = len(entry.get("parameters") or [])
        placeholders = {int(n) for n in re.findall(r"\$(\d+)", template)}
        assert placeholders == set(range(1, arity + 1)), f"{bench} q{q}: template takes {placeholders}, declares {arity}"
        for drawn in document["queries"][str(q)]["sets"]:
            assert len(split_arguments(drawn["args"])) == arity if arity else drawn["args"] == ""


def test_tpch_one_argument_list_for_both_targets() -> None:
    """Derived end dates, Q9's LIKE pattern and Q6's two-digit quantity are in the one list."""
    document = draw_document(load_workload_spec(REPO_ROOT, "tpch"), 4, 5, {"sf": 20}, [4, 6, 9, 11])
    for q4 in document["queries"]["4"]["sets"]:
        start, end = (dt.date.fromisoformat(lit[6:-1]) for lit in split_arguments(q4["args"]))
        assert 89 <= (end - start).days <= 92
    for q6 in document["queries"]["6"]["sets"]:
        assert split_arguments(q6["args"])[2].endswith(".00") and len(split_arguments(q6["args"])) == 4
    for q9 in document["queries"]["9"]["sets"]:
        assert q9["args"].startswith("'%") and q9["args"].endswith("%'")
    assert all(s["args"].endswith("0.000005000") for s in document["queries"]["11"]["sets"])


def test_generator_script_matches_the_library() -> None:
    out = subprocess.run([sys.executable, str(REPO_ROOT / "eval/harness/gen_params.py"), "kestrel", "2", "9"],
                         capture_output=True, text=True, check=True).stdout
    assert yaml.safe_load(out) == yaml.safe_load(
        json.dumps(draw_document(load_workload_spec(REPO_ROOT, "kestrel"), 2, 9), default=str))
    reference = subprocess.run([sys.executable, str(REPO_ROOT / "eval/harness/gen_params.py"), "kestrel", "--reference", "1"],
                               capture_output=True, text=True, check=True).stdout
    assert "$" not in reference and "DATE '" in reference


def test_gen_params_runs_without_the_package(tmp_path: Path) -> None:
    """C++ tests and benches call the script with the system python."""
    result = subprocess.run([sys.executable, "-I", str(REPO_ROOT / "eval/harness/gen_params.py"), "tpch", "1", "1", "--query", "1"],
                            capture_output=True, text=True, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
