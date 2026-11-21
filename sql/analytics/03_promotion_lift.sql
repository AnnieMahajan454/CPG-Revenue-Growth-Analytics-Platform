-- Promotion effectiveness: average weekly units in promoted weeks vs the
-- same product-store pair's non-promoted weeks (within-pair baseline).
-- Descriptive only: promotions in this data were not randomised.
WITH baseline AS (
    SELECT product_key, store_key,
           AVG(units_sold) AS base_units,
           AVG(unit_price) AS base_price
    FROM dw.fact_sales
    WHERE promo_key = 0
    GROUP BY product_key, store_key
    HAVING COUNT(*) >= 4
)
SELECT pr.promo_type,
       COUNT(*)                                                     AS promo_store_weeks,
       ROUND(AVG(f.units_sold), 2)                                  AS avg_units_promo,
       ROUND(AVG(b.base_units), 2)                                  AS avg_units_baseline,
       ROUND(100 * (AVG(f.units_sold) / NULLIF(AVG(b.base_units), 0) - 1), 1) AS unit_lift_pct,
       ROUND(100 * AVG(f.unit_price / NULLIF(b.base_price, 0) - 1), 1)        AS avg_price_change_pct
FROM dw.fact_sales f
JOIN baseline b         ON b.product_key = f.product_key AND b.store_key = f.store_key
JOIN dw.dim_promotion pr ON pr.promo_key = f.promo_key
WHERE f.promo_key <> 0
GROUP BY pr.promo_type
ORDER BY unit_lift_pct DESC;
