"""The parameter domains of a workload and the one sampler that draws from them.

A query's parameters (`$1..$n` of its template, in order) are declared in workloads/<bench>/workload.yaml:

    - {name: size, type: INTEGER, int: [1, 50]}

Exactly one form says how a value is drawn:

    choice: [a, b]            one of the values, or the name of a list under the workload's `domains:`
    int: [lo, hi]             an integer, both ends included
    decimal: [lo, hi, step]   lo + k * step; `decimals: n` fixes the digits printed (24 -> 24.00)
    date: [lo, hi]            a date; `step: day|month|year` (default day) is the grid it is drawn on
    month_in: [lo, hi]        date on a month grid
    derived: "<param> + <n> month|year|day"     computed from an earlier parameter
    derived: {from: <param>, map: {k: v}}       looked up (map: a dict, or the name of one under `domains:`)
    format: "%{a|b}-{1..9}%"  text: {a|b} one of, {lo..hi} an integer, {@name} one of a named domain
    expr: "0.0001 / sf"       arithmetic over variables (`variables:` of the workload, or the sampler's own,
                              e.g. the scale factor) and earlier parameters

`unique_in: <group>` makes the parameters of one group differ from each other; `default: v` pins the value of the
query's reference binding (the others are drawn); `nullable: true` says the parameter may be NULL at run time. A
value is printed as an SQL literal of the parameter's `type`, so one argument list serves every engine and kernel.

Standalone on purpose (stdlib and PyYAML): eval/harness/gen_params.py loads this file by path.
"""
from __future__ import annotations

import ast
import calendar
import datetime as dt
import operator
import random
import re
from decimal import Decimal
from typing import Any, Callable

FORMS = ("choice", "int", "decimal", "date", "month_in", "derived", "format", "expr")
_DERIVED = re.compile(r"^(\w+)\s*([+-])\s*(\d+)\s*(day|month|year)s?$")
_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
_INT_RANGE = re.compile(r"^(-?\d+)\.\.(-?\d+)$")
_OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
              ast.USub: operator.neg}


class DomainError(ValueError):
    """A parameter declaration that cannot be drawn from."""


def form_of(param: dict[str, Any]) -> str:
    forms = [f for f in FORMS if f in param]
    if len(forms) != 1:
        raise DomainError(f"parameter {param.get('name')!r} must declare exactly one of {', '.join(FORMS)} (has {forms or 'none'})")
    return forms[0]


def validate(params: list[dict[str, Any]], domains: dict[str, Any] | None = None) -> list[str]:
    """What is wrong with a query's declared parameters: unnamed, untyped, no or several forms, a source that is not an
    earlier parameter, an unknown domain name, a bad range. Empty when every parameter can be drawn."""
    problems, seen = [], set()
    for position, param in enumerate(params, 1):
        name = param.get("name")
        where = f"parameter ${position} ({name})"
        if not name or not param.get("type"):
            problems.append(f"{where}: a name and a SQL type are required")
            continue
        try:
            form = form_of(param)
            spec = param[form]
            if form == "derived":
                source = _derived_source(spec)
                if source not in seen:
                    problems.append(f"{where}: derived from {source!r}, which is not an earlier parameter")
            elif form in ("int", "date", "month_in", "decimal"):
                lo, hi = spec[0], spec[1]
                if (_as_date(lo) > _as_date(hi)) if form in ("date", "month_in") else lo > hi:
                    problems.append(f"{where}: range {spec} is empty")
                if form == "decimal" and (len(spec) != 3 or spec[2] <= 0):
                    problems.append(f"{where}: decimal wants [lo, hi, step] with a positive step")
            elif form == "choice":
                values = _named(spec, domains)
                if not values:
                    problems.append(f"{where}: choice has no values")
            elif form == "format":
                _compile_format(str(spec), domains)
        except (DomainError, TypeError, IndexError, ValueError, KeyError) as exc:
            problems.append(f"{where}: {exc}")
        seen.add(name)
    return problems


def _derived_source(spec: Any) -> str:
    if isinstance(spec, dict):
        return str(spec["from"])
    match = _DERIVED.match(str(spec))
    if not match:
        raise DomainError(f"derived {spec!r} is not '<param> +/- <n> day|month|year'")
    return match.group(1)


def _named(spec: Any, domains: dict[str, Any] | None) -> list[Any]:
    if isinstance(spec, str):
        if spec not in (domains or {}):
            raise DomainError(f"no domain named {spec!r}")
        return list(domains[spec])
    return list(spec)


def _typed(declared: Any, drawn: Any) -> Any:
    """A declared value in the type the sampler draws that parameter in (a date in YAML is a date, a decimal a number)."""
    if isinstance(drawn, Decimal):
        return Decimal(str(declared))
    if isinstance(drawn, dt.date):
        return _as_date(declared)
    return declared


def _as_date(value: Any) -> dt.date:
    return value if isinstance(value, dt.date) else dt.date.fromisoformat(str(value))


def add_months(day: dt.date, months: int) -> dt.date:
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    return dt.date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _shift(day: dt.date, amount: int, unit: str) -> dt.date:
    if unit == "day":
        return day + dt.timedelta(days=amount)
    return add_months(day, amount * (12 if unit == "year" else 1))


def _compile_format(text: str, domains: dict[str, Any] | None) -> list[Callable[[random.Random], str] | str]:
    parts: list[Callable[[random.Random], str] | str] = []
    end = 0
    for match in _PLACEHOLDER.finditer(text):
        parts.append(text[end:match.start()])
        body = match.group(1)
        if body.startswith("@"):
            options = [str(v) for v in _named(body[1:], domains)]
        elif ints := _INT_RANGE.match(body):
            lo, hi = int(ints[1]), int(ints[2])
            options = [str(v) for v in range(lo, hi + 1)]
        else:
            options = body.split("|")
        parts.append(lambda rng, options=options: rng.choice(options))
        end = match.end()
    parts.append(text[end:])
    return parts


def _evaluate(expression: str, names: dict[str, Any]) -> Decimal:
    def walk(node: ast.AST) -> Decimal:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Decimal(str(node.value))
        if isinstance(node, ast.Name) and node.id in names:
            return Decimal(str(names[node.id]))
        if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            return _OPERATORS[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
            return _OPERATORS[type(node.op)](walk(node.operand))
        raise DomainError(f"expr {expression!r}: only numbers, names and + - * / are allowed")
    return walk(ast.parse(expression, mode="eval").body)


def _decimals_of(*numbers: Any) -> int:
    return max((max(0, -Decimal(str(n)).as_tuple().exponent) for n in numbers), default=0)


class Sampler:
    """Draws the parameter sets of one query."""

    def __init__(self, params: list[dict[str, Any]], domains: dict[str, Any] | None = None,
                 variables: dict[str, Any] | None = None) -> None:
        if problems := validate(params, domains):
            raise DomainError("; ".join(problems))
        self.params = params
        self.domains = domains or {}
        self.variables = variables or {}
        self._formats = {p["name"]: _compile_format(str(p["format"]), self.domains) for p in params if "format" in p}

    def draw(self, rng: random.Random, pinned: bool = False) -> dict[str, Any]:
        """One parameter set; with `pinned`, the parameters that declare a `default` take it."""
        values: dict[str, Any] = {}
        taken: dict[str, list[Any]] = {}
        for param in self.params:
            value = self._draw_one(param, rng, values, taken.setdefault(str(param.get("unique_in")), []))
            if pinned and "default" in param:
                value = _typed(param["default"], value)
            values[param["name"]] = value
            if param.get("unique_in"):
                taken[param["unique_in"]].append(value)
        return values

    def _draw_one(self, param: dict[str, Any], rng: random.Random, values: dict[str, Any], taken: list[Any]) -> Any:
        form = form_of(param)
        spec = param[form]
        unique = bool(param.get("unique_in"))
        if form == "choice":
            return rng.choice([v for v in _named(spec, self.domains) if not unique or v not in taken])
        if form == "int":
            return rng.choice([v for v in range(spec[0], spec[1] + 1) if not unique or v not in taken])
        if form == "decimal":
            lo, hi, step = (Decimal(str(x)) for x in spec)
            return lo + step * rng.randint(0, int((hi - lo) / step))
        if form in ("date", "month_in"):
            unit = "month" if form == "month_in" else str(param.get("step", "day"))
            lo, hi = _as_date(spec[0]), _as_date(spec[1])
            grid, k = [], 0
            while (day := _shift(lo, k, unit)) <= hi:
                grid.append(day)
                k += 1
            return rng.choice(grid)
        if form == "format":
            return "".join(part if isinstance(part, str) else part(rng) for part in self._formats[param["name"]])
        if form == "expr":
            return _evaluate(str(spec), {**self.variables, **values})
        source = values[_derived_source(spec)]
        if isinstance(spec, dict):
            table = spec["map"]
            return (self.domains[table] if isinstance(table, str) else table)[source]
        match = _DERIVED.match(str(spec))
        return _shift(source, int(match[3]) * (1 if match[2] == "+" else -1), match[4])

    def literal(self, param: dict[str, Any], value: Any) -> str:
        kind = str(param["type"]).upper()
        if isinstance(value, dt.date):
            return f"DATE '{value.isoformat()}'"
        if isinstance(value, Decimal) or (kind.startswith(("DECIMAL", "DOUBLE")) and not isinstance(value, str)):
            form = form_of(param)
            digits = param["decimals"] if "decimals" in param else (
                _decimals_of(*param[form]) if form == "decimal" else _decimals_of(value))
            return f"{Decimal(str(value)):.{digits}f}"
        if kind.startswith(("VARCHAR", "TEXT", "CHAR", "STRING")) or isinstance(value, str):
            return "'" + str(value).replace("'", "''") + "'"
        return str(int(value))

    def arguments(self, values: dict[str, Any]) -> str:
        """The argument list: SQL literals in the template's $n order."""
        return ", ".join(self.literal(p, values[p["name"]]) for p in self.params)

    def sets(self, count: int, seed: int | str, query: int | str) -> list[dict[str, Any]]:
        """Up to `count` distinct parameter sets: [{"params": {name: value as text}, "args": "<literals>"}]."""
        rng = random.Random(f"{seed}:{query}")
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for _ in range(count * 4 if self.params else 1):
            values = self.draw(rng)
            args = self.arguments(values)
            if args not in seen:
                seen.add(args)
                out.append({"params": {k: str(v) for k, v in values.items()}, "args": args})
            if len(out) == count:
                break
        return out


    def reference(self) -> dict[str, Any]:
        """The query's reference binding: the declared defaults, the other parameters drawn once."""
        return self.draw(random.Random("reference"), pinned=True)


def render_template(template: str, arguments: list[str]) -> str:
    """`template` with each `$n` replaced by the n-th argument literal."""
    return re.sub(r"\$(\d+)", lambda m: arguments[int(m[1]) - 1], template)


def reference_sql(template: str, sampler: Sampler) -> str:
    """The template at the sampler's reference binding, without its full-line comments."""
    text = "".join(line for line in template.splitlines(keepends=True) if not line.lstrip().startswith("--"))
    return render_template(text, split_arguments(sampler.arguments(sampler.reference())))


def split_arguments(args: str) -> list[str]:
    """The literals of an argument list, split on the commas outside quotes."""
    out, cur, quoted = [], [], False
    for ch in args:
        if ch == "'":
            quoted = not quoted
        if ch == "," and not quoted:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur or out:
        out.append("".join(cur).strip())
    return out


def draw_document(workload: dict[str, Any], count: int, seed: int | str, variables: dict[str, Any] | None = None,
                  queries: list[int] | None = None) -> dict[str, Any]:
    """The generator's output: {"seed", "queries": {"<N>": {"sets": [{"params", "args"}]}}} for the workload's queries."""
    merged = {**(workload.get("variables") or {}), **(variables or {})}
    out: dict[str, Any] = {"seed": seed, "queries": {}}
    for q, entry in sorted((workload.get("queries") or {}).items()):
        if queries is None or int(q) in queries:
            sampler = Sampler(entry.get("parameters") or [], workload.get("domains"), merged)
            out["queries"][str(q)] = {"sets": sampler.sets(count, seed, q)}
    return out
