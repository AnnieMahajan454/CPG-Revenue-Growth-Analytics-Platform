"""Configurable data quality rules.

Rules are declared in ``config/quality_rules.yaml`` and compiled here into
Spark SQL boolean expressions. Keeping the compiler free of Spark makes it
trivial to unit-test and lets the same rules be reused by the Glue job.

Semantics: an expression evaluates to TRUE when the row PASSES. Any NULL
result is treated as a failure (``coalesce(expr, false)``), so a NULL price
fails ``bundle_price > 0`` instead of silently passing.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

VALID_SEVERITIES = {"reject", "warn"}
VALID_TYPES = {"not_null", "range", "accepted_values", "expression"}


class RuleConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RecordRule:
    name: str
    reason: str
    severity: str
    expr: str  # compiled Spark SQL; TRUE = pass

    @property
    def is_reject(self) -> bool:
        return self.severity == "reject"

    @property
    def pass_expr(self) -> str:
        return f"coalesce(({self.expr}), false)"


def _sql_literal(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def _ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise RuleConfigError(f"invalid column name: {name!r}")
    return f"`{name}`"


def compile_rule(spec: dict) -> RecordRule:
    for field in ("name", "type", "reason", "severity"):
        if field not in spec:
            raise RuleConfigError(f"rule {spec.get('name', '?')!r} missing {field!r}")
    rtype, severity = spec["type"], spec["severity"]
    if rtype not in VALID_TYPES:
        raise RuleConfigError(f"rule {spec['name']!r}: unknown type {rtype!r}")
    if severity not in VALID_SEVERITIES:
        raise RuleConfigError(f"rule {spec['name']!r}: unknown severity {severity!r}")

    if rtype == "expression":
        if not spec.get("expr"):
            raise RuleConfigError(f"rule {spec['name']!r}: expression rule needs 'expr'")
        expr = spec["expr"]
    else:
        col = _ident(spec["column"])
        if rtype == "not_null":
            expr = f"{col} IS NOT NULL"
        elif rtype == "range":
            if "min" not in spec and "max" not in spec:
                raise RuleConfigError(f"rule {spec['name']!r}: range needs min or max")
            parts = [f"{col} IS NOT NULL"]
            if "min" in spec:
                parts.append(f"{col} >= {_sql_literal(spec['min'])}")
            if "max" in spec:
                parts.append(f"{col} <= {_sql_literal(spec['max'])}")
            expr = " AND ".join(parts)
        else:  # accepted_values
            values = spec.get("values")
            if not values:
                raise RuleConfigError(f"rule {spec['name']!r}: accepted_values needs 'values'")
            expr = f"{col} IN ({', '.join(_sql_literal(v) for v in values)})"

    return RecordRule(name=spec["name"], reason=spec["reason"], severity=severity, expr=expr)


def compile_rules(specs: Iterable[dict]) -> list[RecordRule]:
    rules = [compile_rule(s) for s in specs]
    names = [r.name for r in rules]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise RuleConfigError(f"duplicate rule names: {sorted(dupes)}")
    return rules


# ---------------------------------------------------------------------------
# Dataset-level checks (evaluated on already-computed metrics, no Spark needed)
# ---------------------------------------------------------------------------

@dataclass
class CheckResult:
    name: str
    severity: str
    passed: bool
    observed: Any
    threshold: Any

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def evaluate_dataset_checks(specs: Iterable[dict], metrics: dict) -> list[CheckResult]:
    """Evaluate dataset checks against a metrics dict produced by a stage.

    Expected metric keys: rows_in, rows_rejected, duplicate_keys_after_merge,
    orphan_rows, median_<column>.
    """
    results: list[CheckResult] = []
    rows_in = metrics.get("rows_in", 0)
    for spec in specs:
        ctype, sev, name = spec["type"], spec.get("severity", "error"), spec["name"]
        if ctype == "min_rows":
            obs, thr = rows_in, spec["value"]
            ok = obs >= thr
        elif ctype == "max_reject_rate":
            obs = round(metrics.get("rows_rejected", 0) / rows_in, 6) if rows_in else 0.0
            thr = spec["value"]
            ok = obs <= thr
        elif ctype == "unique_key":
            obs, thr = metrics.get("duplicate_keys_after_merge", 0), 0
            ok = obs == 0
        elif ctype == "max_orphan_rate":
            valid = metrics.get("rows_valid", 0)
            obs = round(metrics.get("orphan_rows", 0) / valid, 6) if valid else 0.0
            thr = spec["value"]
            ok = obs <= thr
        elif ctype == "median_between":
            obs = metrics.get(f"median_{spec['column']}")
            thr = [spec["min"], spec["max"]]
            ok = obs is not None and spec["min"] <= obs <= spec["max"]
        else:
            raise RuleConfigError(f"unknown dataset check type {ctype!r}")
        results.append(CheckResult(name=name, severity=sev, passed=bool(ok), observed=obs, threshold=thr))
    return results
