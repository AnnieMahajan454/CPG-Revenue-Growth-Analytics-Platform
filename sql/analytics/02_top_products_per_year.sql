-- Top 5 products by revenue in each year (window function ranking).
WITH product_year AS (
    SELECT d.year, f.product_key,
           SUM(f.revenue)    AS revenue,
           SUM(f.units_sold) AS units
    FROM dw.fact_sales f
    JOIN dw.dim_date d ON d.date_key = f.date_key
    GROUP BY d.year, f.product_key
),
ranked AS (
    SELECT py.*, RANK() OVER (PARTITION BY year ORDER BY revenue DESC) AS rnk
    FROM product_year py
)
SELECT r.year, r.rnk, p.descrip_clean, p.brand, p.size_oz,
       ROUND(r.revenue, 2) AS revenue, r.units
FROM ranked r
JOIN dw.dim_product p ON p.product_key = r.product_key
WHERE r.rnk <= 5
ORDER BY r.year, r.rnk;
