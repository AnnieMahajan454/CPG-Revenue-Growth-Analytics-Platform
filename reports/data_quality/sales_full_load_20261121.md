# Data Quality Report - `sales`

- Run id: `full_load_20261121`
- Status: **passed**
- Generated at: 2026-11-20T20:29:32Z

## Row counts

| Metric | Value |
|---|---:|
| rows_in | 6,602,582 |
| rows_valid | 4,654,156 |
| rows_rejected | 1,948,426 |
| duplicates_in_batch | 0 |
| rows_superseded | 0 |
| orphan_rows | 0 |
| silver_rows_after_merge | 4,654,156 |

## Record rule violations

| Rule | Severity | Violations |
|---|---|---:|
| store_not_null | reject | 0 |
| upc_not_null | reject | 0 |
| week_in_range | reject | 0 |
| ok_flag_is_1 | reject | 141,285 |
| price_positive | reject | 1,851,380 |
| profit_in_range | reject | 53,627 |
| qty_at_least_1 | reject | 0 |
| units_non_negative | reject | 0 |
| sale_code_known | warn | 0 |
| price_plausible | warn | 0 |

## Quarantine reasons (rows can have several)

| Reason | Rows |
|---|---:|
| price_not_positive | 1,851,380 |
| ok_flag_not_1 | 141,285 |
| profit_out_of_range | 53,627 |

## Dataset checks

| Check | Severity | Observed | Threshold | Result |
|---|---|---|---|---|
| min_rows_in_batch | error | 6602582 | 1 | PASS |
| reject_rate_below_threshold | error | 0.295101 | 0.4 | PASS |
| silver_key_unique | error | 0 | 0 | PASS |
| orphan_products | warn | 0.0 | 0.0 | PASS |
| profit_median_sane | warn | 16.68 | [5, 30] | PASS |

## Null counts (typed input)

| Column | Nulls |
|---|---:|
| store_id | 0 |
| upc | 0 |
| week | 0 |
| units_sold | 0 |
| bundle_price | 0 |
| gross_margin_pct | 0 |
| sale_code_raw | 6,242,568 |
