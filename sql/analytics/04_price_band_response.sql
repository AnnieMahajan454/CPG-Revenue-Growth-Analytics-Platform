-- How weekly unit volume responds to price relative to each product's
-- typical (median) price at that store: a simple, explainable view of
-- price sensitivity without a regression model.
WITH pair_median AS (
    SELECT product_key, store_key,
           PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY unit_price) AS median_price,
           AVG(units_sold) AS avg_units
    FROM dw.fact_sales
    GROUP BY product_key, store_key
    HAVING COUNT(*) >= 20
),
banded AS (
    SELECT f.units_sold / NULLIF(m.avg_units, 0) AS units_index,
           CASE
             WHEN f.unit_price < 0.85 * m.median_price THEN '1: >15% below median'
             WHEN f.unit_price < 0.95 * m.median_price THEN '2: 5-15% below'
             WHEN f.unit_price <= 1.05 * m.median_price THEN '3: within +/-5%'
             WHEN f.unit_price <= 1.15 * m.median_price THEN '4: 5-15% above'
             ELSE '5: >15% above median'
           END AS price_band
    FROM dw.fact_sales f
    JOIN pair_median m ON m.product_key = f.product_key AND m.store_key = f.store_key
)
SELECT price_band, COUNT(*) AS store_weeks, ROUND(AVG(units_index)::numeric, 3) AS avg_units_index
FROM banded
GROUP BY price_band
ORDER BY price_band;
