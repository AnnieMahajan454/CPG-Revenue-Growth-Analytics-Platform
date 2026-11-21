-- Store revenue year over year with LAG, limited to full calendar years
-- (1990-1996) so partial first/last years do not distort growth.
WITH store_year AS (
    SELECT f.store_key, d.year, SUM(f.revenue) AS revenue
    FROM dw.fact_sales f
    JOIN dw.dim_date d ON d.date_key = f.date_key
    WHERE d.year BETWEEN 1990 AND 1996
    GROUP BY f.store_key, d.year
)
SELECT store_key, year, ROUND(revenue, 2) AS revenue,
       ROUND(100 * (revenue / NULLIF(LAG(revenue) OVER w, 0) - 1), 1) AS yoy_growth_pct
FROM store_year
WINDOW w AS (PARTITION BY store_key ORDER BY year)
ORDER BY store_key, year;
