-- =====================================================================
-- Reporting marts (materialized views) refreshed after each load.
-- They pre-aggregate the 4.6M-row fact table into small tables that
-- dashboards (e.g. the existing Streamlit app or Power BI) can query fast.
-- =====================================================================

-- Brand x month performance
CREATE MATERIALIZED VIEW IF NOT EXISTS dw.mv_brand_month_sales AS
SELECT
    p.brand,
    d.year,
    d.month,
    SUM(f.units_sold)                                      AS units,
    ROUND(SUM(f.revenue), 2)                               AS revenue,
    ROUND(SUM(f.gross_profit), 2)                          AS gross_profit,
    ROUND(SUM(f.revenue) FILTER (WHERE f.is_promo), 2)     AS promo_revenue,
    ROUND(SUM(f.revenue) FILTER (WHERE f.is_promo)
          / NULLIF(SUM(f.revenue), 0), 4)                  AS promo_revenue_share,
    COUNT(DISTINCT f.product_key)                          AS active_products,
    COUNT(DISTINCT f.store_key)                            AS active_stores
FROM dw.fact_sales f
JOIN dw.dim_product p ON p.product_key = f.product_key
JOIN dw.dim_date    d ON d.date_key    = f.date_key
GROUP BY p.brand, d.year, d.month
WITH NO DATA;

CREATE UNIQUE INDEX IF NOT EXISTS ux_mv_brand_month ON dw.mv_brand_month_sales (brand, year, month);

-- Promotion effectiveness: for each product-store pair, compare average
-- weekly units in promoted weeks against the same pair's non-promoted
-- weeks (a within-pair baseline, so store size and product popularity
-- do not bias the comparison). Descriptive, not causal.
CREATE MATERIALIZED VIEW IF NOT EXISTS dw.mv_promo_effectiveness AS
WITH pair_baseline AS (
    SELECT product_key, store_key,
           AVG(units_sold)  AS base_units,
           AVG(unit_price)  AS base_price
    FROM dw.fact_sales
    WHERE promo_key = 0
    GROUP BY product_key, store_key
    HAVING COUNT(*) >= 4
),
promo_weeks AS (
    SELECT f.product_key, f.store_key, f.promo_key, f.units_sold, f.unit_price
    FROM dw.fact_sales f
    WHERE f.promo_key <> 0
)
SELECT
    p.brand,
    pr.promo_type,
    COUNT(*)                                                    AS promo_store_weeks,
    ROUND(AVG(w.units_sold), 2)                                 AS avg_units_promo,
    ROUND(AVG(b.base_units), 2)                                 AS avg_units_baseline,
    ROUND(AVG(w.units_sold) / NULLIF(AVG(b.base_units), 0) - 1, 4) AS unit_lift,
    ROUND(AVG(w.unit_price / NULLIF(b.base_price, 0)) - 1, 4)   AS avg_price_change
FROM promo_weeks w
JOIN pair_baseline b   ON b.product_key = w.product_key AND b.store_key = w.store_key
JOIN dw.dim_product p  ON p.product_key = w.product_key
JOIN dw.dim_promotion pr ON pr.promo_key = w.promo_key
GROUP BY p.brand, pr.promo_type
WITH NO DATA;

CREATE UNIQUE INDEX IF NOT EXISTS ux_mv_promo_eff ON dw.mv_promo_effectiveness (brand, promo_type);
