"""Data quality report writer (JSON for machines, Markdown for humans)."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import fsspec

from ..state import to_fsspec_uri

log = logging.getLogger(__name__)


class DataQualityError(RuntimeError):
    """Raised when an error-severity dataset check fails."""


def build_report(dataset: str, run_id: str, metrics: dict, rule_violations: dict,
                 reject_reasons: dict, checks: list, null_counts: dict) -> dict:
    failed_errors = [c.name for c in checks if not c.passed and c.severity == "error"]
    failed_warns = [c.name for c in checks if not c.passed and c.severity != "error"]
    return {
        "dataset": dataset,
        "run_id": run_id,
        "status": "failed" if failed_errors else ("passed_with_warnings" if failed_warns else "passed"),
        "metrics": metrics,
        "rule_violations": rule_violations,
        "reject_reasons": reject_reasons,
        "null_counts": null_counts,
        "dataset_checks": [c.as_dict() for c in checks],
        "failed_error_checks": failed_errors,
        "failed_warning_checks": failed_warns,
    }


def _to_markdown(r: dict) -> str:
    m = r["metrics"]
    lines = [
        f"# Data Quality Report - `{r['dataset']}`",
        "",
        f"- Run id: `{r['run_id']}`",
        f"- Status: **{r['status']}**",
        f"- Generated at: {m.get('generated_at', '')}",
        "",
        "## Row counts",
        "",
        "| Metric | Value |",
        "|---|---:|",
    ]
    for k in ("rows_in", "rows_valid", "rows_rejected", "duplicates_in_batch",
              "rows_superseded", "orphan_rows", "silver_rows_after_merge"):
        if k in m:
            lines.append(f"| {k} | {m[k]:,} |")
    lines += ["", "## Record rule violations", "", "| Rule | Severity | Violations |", "|---|---|---:|"]
    for name, v in r["rule_violations"].items():
        lines.append(f"| {name} | {v['severity']} | {v['count']:,} |")
    lines += ["", "## Quarantine reasons (rows can have several)", "", "| Reason | Rows |", "|---|---:|"]
    for reason, n in sorted(r["reject_reasons"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| {reason} | {n:,} |")
    lines += ["", "## Dataset checks", "", "| Check | Severity | Observed | Threshold | Result |",
              "|---|---|---|---|---|"]
    for c in r["dataset_checks"]:
        lines.append(f"| {c['name']} | {c['severity']} | {c['observed']} | {c['threshold']} | "
                     f"{'PASS' if c['passed'] else 'FAIL'} |")
    if r["null_counts"]:
        lines += ["", "## Null counts (typed input)", "", "| Column | Nulls |", "|---|---:|"]
        for col, n in r["null_counts"].items():
            lines.append(f"| {col} | {n:,} |")
    return "\n".join(lines) + "\n"


def write_report(report: dict, reports_dir: str) -> str:
    """Write <dataset>_<run_id>.json/.md plus a *_latest copy. Returns JSON path."""
    base = f"{reports_dir}/{report['dataset']}"
    uri = to_fsspec_uri(reports_dir)
    fs, root = fsspec.core.url_to_fs(uri)
    fs.makedirs(root, exist_ok=True)
    safe_run = report["run_id"].replace(":", "-").replace("+", "_")
    payload = json.dumps(report, indent=2, default=str)
    md = _to_markdown(report)
    for suffix in (safe_run, "latest"):
        with fsspec.open(to_fsspec_uri(f"{base}_{suffix}.json"), "w") as fh:
            fh.write(payload)
        with fsspec.open(to_fsspec_uri(f"{base}_{suffix}.md"), "w", encoding="utf-8") as fh:
            fh.write(md)
    log.info("DQ report written: %s_latest.json (status=%s)", base, report["status"])
    return f"{base}_latest.json"


def read_latest(reports_dir: str, dataset: str) -> dict | None:
    path = to_fsspec_uri(f"{reports_dir}/{dataset}_latest.json")
    fs, p = fsspec.core.url_to_fs(path)
    if not fs.exists(p):
        return None
    with fs.open(p, "r") as fh:
        return json.load(fh)
