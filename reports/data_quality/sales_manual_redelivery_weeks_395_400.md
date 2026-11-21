# Data Quality Report - `sales`

- Run id: `manual_redelivery_weeks_395_400`
- Status: **passed**
- Generated at: 2026-11-21T05:23:50Z

## Row counts

| Metric | Value |
|---|---:|
| rows_in | 97,023 |
| rows_valid | 70,176 |
| rows_rejected | 26,847 |
| duplicates_in_batch | 0 |
| rows_superseded | 70,176 |
| orphan_rows | 0 |
| silver_rows_after_merge | 251,308 |

## Record rule violations

| Rule | Severity | Violations |
|---|---|---:|
| store_not_null | reject | 0 |
| upc_not_null | reject | 0 |
| week_in_range | reject | 0 |
| ok_flag_is_1 | reject | 0 |
| price_positive | reject | 26,340 |
| profit_in_range | reject | 507 |
| qty_at_least_1 | reject | 0 |
| units_non_negative | reject | 0 |
| sale_code_known | warn | 0 |
| price_plausible | warn | 0 |

## Quarantine reasons (rows can have several)

| Reason | Rows |
|---|---:|
| price_not_positive | 26,340 |
| profit_out_of_range | 507 |

## Dataset checks

| Check | Severity | Observed | Threshold | Result |
|---|---|---|---|---|
| min_rows_in_batch | error | 97023 | 1 | PASS |
| reject_rate_below_threshold | error | 0.276708 | 0.4 | PASS |
| silver_key_unique | error | 0 | 0 | PASS |
| orphan_products | warn | 0.0 | 0.0 | PASS |
| profit_median_sane | warn | 20.32 | [5, 30] | PASS |

## Null counts (typed input)

| Column | Nulls |
|---|---:|
| store_id | 0 |
| upc | 0 |
| week | 0 |
| units_sold | 0 |
| bundle_price | 0 |
| gross_margin_pct | 0 |
| sale_code_raw | 90,879 |
