-- Point lookup typical of a dashboard drill-down: weekly sales of one
-- product across all stores for one year. Served by the
-- (product_key, date_key) index; see docs/benchmarks.md for the plan.
SELECT d.week_start_date,
       SUM(f.units_sold)        AS units,
       ROUND(SUM(f.revenue), 2) AS revenue,
       BOOL_OR(f.is_promo)      AS any_store_promo
FROM dw.fact_sales f
JOIN dw.dim_date d ON d.date_key = f.date_key
WHERE f.product_key = 1600062760          -- example UPC; change as needed
  AND f.date_key BETWEEN 19940101 AND 19941231
GROUP BY d.week_start_date
ORDER BY d.week_start_date;
