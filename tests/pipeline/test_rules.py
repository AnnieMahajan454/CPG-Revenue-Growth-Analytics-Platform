"""Unit tests for the configurable data quality rule compiler (no Spark)."""
from __future__ import annotations

import pytest

from pipeline.config import load_settings
from pipeline.quality.rules import (RuleConfigError, compile_rule, compile_rules,
                                    evaluate_dataset_checks)


def test_not_null_rule():
    r = compile_rule({"name": "a", "type": "not_null", "column": "upc", "reason": "null_upc", "severity": "reject"})
    assert r.expr == "`upc` IS NOT NULL"
    assert r.is_reject
    assert r.pass_expr == "coalesce((`upc` IS NOT NULL), false)"


def test_range_rule_is_inclusive_and_rejects_null():
    r = compile_rule({"name": "w", "type": "range", "column": "week", "min": 1, "max": 400,
                      "reason": "x", "severity": "reject"})
    assert r.expr == "`week` IS NOT NULL AND `week` >= 1 AND `week` <= 400"


def test_range_rule_one_sided():
    r = compile_rule({"name": "q", "type": "range", "column": "qty", "min": 1, "reason": "x", "severity": "warn"})
    assert r.expr == "`qty` IS NOT NULL AND `qty` >= 1"
    assert not r.is_reject


def test_accepted_values_quotes_strings():
    r = compile_rule({"name": "s", "type": "accepted_values", "column": "code", "values": ["B", "O'K", 1],
                      "reason": "x", "severity": "warn"})
    assert r.expr == "`code` IN ('B', 'O''K', 1)"


@pytest.mark.parametrize("spec, msg", [
    ({"name": "x", "type": "bogus", "column": "c", "reason": "r", "severity": "reject"}, "unknown type"),
    ({"name": "x", "type": "not_null", "column": "c", "reason": "r", "severity": "fatal"}, "unknown severity"),
    ({"name": "x", "type": "range", "column": "c", "reason": "r", "severity": "warn"}, "min or max"),
    ({"name": "x", "type": "expression", "reason": "r", "severity": "warn"}, "needs 'expr'"),
    ({"name": "x", "type": "not_null", "column": "c; DROP", "reason": "r", "severity": "warn"}, "invalid column"),
    ({"type": "not_null", "column": "c", "reason": "r", "severity": "warn"}, "missing 'name'"),
])
def test_invalid_rules_raise(spec, msg):
    with pytest.raises(RuleConfigError, match=msg):
        compile_rule(spec)


def test_duplicate_rule_names_rejected():
    spec = {"name": "dup", "type": "not_null", "column": "c", "reason": "r", "severity": "warn"}
    with pytest.raises(RuleConfigError, match="duplicate"):
        compile_rules([spec, spec])


def test_project_rule_file_compiles():
    rules = load_settings().rules
    for dataset in ("sales", "products"):
        compiled = compile_rules(rules[dataset]["record_rules"])
        assert compiled, dataset
        assert all(r.severity in {"reject", "warn"} for r in compiled)


def test_dataset_checks():
    specs = [
        {"name": "min", "type": "min_rows", "value": 1, "severity": "error"},
        {"name": "rej", "type": "max_reject_rate", "value": 0.4, "severity": "error"},
        {"name": "uniq", "type": "unique_key", "severity": "error"},
        {"name": "orph", "type": "max_orphan_rate", "value": 0.0, "severity": "warn"},
        {"name": "med", "type": "median_between", "column": "gross_margin_pct", "min": 5, "max": 30, "severity": "warn"},
    ]
    good = {"rows_in": 100, "rows_rejected": 30, "rows_valid": 70, "duplicate_keys_after_merge": 0,
            "orphan_rows": 0, "median_gross_margin_pct": 14.0}
    assert all(c.passed for c in evaluate_dataset_checks(specs, good))

    bad = dict(good, rows_rejected=50, duplicate_keys_after_merge=2, orphan_rows=7, median_gross_margin_pct=45.0)
    res = {c.name: c for c in evaluate_dataset_checks(specs, bad)}
    assert not res["rej"].passed and res["rej"].observed == 0.5
    assert not res["uniq"].passed
    assert not res["orph"].passed and res["orph"].observed == 0.1
    assert not res["med"].passed
    assert res["min"].passed


def test_empty_batch_fails_min_rows():
    res = evaluate_dataset_checks([{"name": "min", "type": "min_rows", "value": 1, "severity": "error"}],
                                  {"rows_in": 0})
    assert not res[0].passed
