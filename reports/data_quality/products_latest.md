# Data Quality Report - `products`

- Run id: `full_load_20261121`
- Status: **passed**
- Generated at: 2026-11-20T20:28:24Z

## Row counts

| Metric | Value |
|---|---:|
| rows_in | 490 |
| rows_valid | 490 |
| rows_rejected | 0 |
| duplicates_in_batch | 0 |
| silver_rows_after_merge | 490 |

## Record rule violations

| Rule | Severity | Violations |
|---|---|---:|
| upc_not_null | reject | 0 |
| descrip_not_null | warn | 0 |

## Quarantine reasons (rows can have several)

| Reason | Rows |
|---|---:|

## Dataset checks

| Check | Severity | Observed | Threshold | Result |
|---|---|---|---|---|
| product_key_unique | error | 0 | 0 | PASS |
| min_products | error | 490 | 1 | PASS |

## Null counts (typed input)

| Column | Nulls |
|---|---:|
| upc | 0 |
| descrip | 0 |
| size_raw | 0 |
