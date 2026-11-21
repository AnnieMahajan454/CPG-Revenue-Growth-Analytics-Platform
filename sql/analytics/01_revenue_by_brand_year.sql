-- Revenue, units and gross margin by brand and year, with each brand's
-- share of the category in that year.
-- Partition pruning: filter on date_key so only the needed year partitions
-- are scanned.
SELECT
    p.brand,
    d.year,
    SUM(f.units_sold)                                   AS units,
    ROUND(SUM(f.revenue), 2)                            AS revenue,
    ROUND(SUM(f.gross_profit) / NULLIF(SUM(f.revenue), 0) * 100, 2) AS gross_margin_pct,
    ROUND(100.0 * SUM(f.revenue)
          / SUM(SUM(f.revenue)) OVER (PARTITION BY d.year), 2)        AS revenue_share_pct
FROM dw.fact_sales f
JOIN dw.dim_product p ON p.product_key = f.product_key
JOIN dw.dim_date    d ON d.date_key    = f.date_key
WHERE f.date_key BETWEEN 19900101 AND 19961231
GROUP BY p.brand, d.year
ORDER BY d.year, revenue DESC;
