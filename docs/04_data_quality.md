# Data Quality

## Design

Data quality is enforced in the Silver layer at two levels. Both are configured
in [`config/quality_rules.yaml`](../config/quality_rules.yaml) with no code
changes needed.

| Level | Evaluated on | Outcome when violated |
|---|---|---|
| **Record rules** | every typed row | `severity: reject` → the row goes to quarantine with a reason code. `severity: warn` → counted in the report, row kept. |
| **Dataset checks** | the whole batch after merging | `severity: error` → the batch is **not published** and `data_quality_gate` fails the run. `severity: warn` → reported only. |

Record rule types (compiled to Spark SQL by `pipeline/quality/rules.py`):

| Type | Example | Compiled expression (TRUE = pass) |
|---|---|---|
| `not_null` | `column: upc` | `` `upc` IS NOT NULL `` |
| `range` (inclusive; NULL fails) | `column: week, min: 1, max: 400` | `` `week` IS NOT NULL AND `week` >= 1 AND `week` <= 400 `` |
| `accepted_values` | `column: ok_flag, values: [1]` | `` `ok_flag` IN (1) `` |
| `expression` | `expr: "bundle_price > 0"` | as written |

Every expression is wrapped in `coalesce(expr, false)`, so a NULL never passes
silently. Column names are validated before they go into SQL.

Cast failures (for example `MOVE = "abc"`) are detected separately: a non-blank
raw value that becomes NULL after casting gets the reason `cast_error:<COLUMN>`.

## Sales rules and where they come from

| Rule | Severity | Origin |
|---|---|---|
| `store_not_null`, `upc_not_null` | reject | key integrity |
| `week_in_range` 1–400 | reject | DFF manual: 400 weeks |
| `ok_flag_is_1` | reject | DFF manual: `OK = 0` means "trash" |
| `price_positive` | reject | `PRICE = 0` marks weeks with no movement (all 1,850,703 zero-movement rows have zero price) |
| `profit_in_range` 0–99 | reject | original cleaning filter (`between(0, 99)`) |
| `qty_at_least_1`, `units_non_negative` | reject | arithmetic validity of `unit_price = PRICE/QTY` |
| `sale_code_known` | warn | manual documents B/C/S; G and L also appear |
| `price_plausible` ≤ $50 | warn | raw max is $26.02; anything far above that suggests a broken feed |

Dataset checks: at least 1 row in the batch; **reject rate ≤ 40%** (the
historical rate is about 29.5%, mostly zero-movement weeks); business key
unique after the merge; orphan UPCs (sales UPC missing from the product
master, warn); median gross margin within 5–30% (warn).

## Quarantine

`silver/sales_quarantine/` (partitioned by `_batch_id`) keeps:

- the **original raw text** of every source column (`raw_STORE`, `raw_PRICE`, …)
- `reject_reasons` (array, since a row can fail several rules) and `primary_reason`
- lineage (`_batch_id`, `_source_file`, `_ingest_seq`) and `_rejected_at`

Rejected rows are therefore never silently dropped. They can be analysed,
fixed and re-sent.

## Reports

Each Silver run writes `reports/data_quality/<dataset>_<run_id>.json` and `.md`,
plus `<dataset>_latest.*`. The loader also writes every result into
`etl.dq_results` so DQ history can be queried with SQL:

```sql
SELECT run_id, check_name, severity, passed, observed, threshold
FROM etl.dq_results WHERE dataset = 'sales' ORDER BY recorded_at DESC;
```

Committed reports from real runs:
[full-dataset load](../reports/data_quality/sales_full_load_20261121.md) (6,602,582 rows in,
4,654,156 valid, 1,948,426 quarantined) and the
[weeks 395–400 re-delivery](../reports/data_quality/sales_manual_redelivery_weeks_395_400.md)
run through Airflow (70,176 rows upserted).

## Gate behaviour

```
silver_transform ── writes staging + report ──► data_quality_gate
                                                  │ status = failed  → task fails (no retry), Silver untouched,
                                                  │                    batch stays unprocessed
                                                  └ passed / passed_with_warnings → gold_build
```

## Tests

- `tests/pipeline/test_rules.py`: the rule compiler, invalid configurations,
  dataset check maths, and that the project's rule file compiles.
- `tests/pipeline/test_pipeline_spark.py`:
  - cast errors, `OK = 0`, zero price, out-of-range margin and in-batch
    duplicates are quarantined with the right reasons, and raw values are kept
  - an orphan UPC is reported as a warning
  - a batch with a 100% reject rate is **not** published, stays unprocessed,
    and makes the gate fail
