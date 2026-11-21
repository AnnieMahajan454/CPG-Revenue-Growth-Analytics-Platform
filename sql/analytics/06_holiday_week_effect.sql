-- Average category revenue per store-week in holiday vs regular weeks.
WITH store_week AS (
    SELECT f.store_key, f.date_key, SUM(f.revenue) AS revenue
    FROM dw.fact_sales f
    GROUP BY f.store_key, f.date_key
)
SELECT COALESCE(d.holiday_name, '(regular week)') AS week_type,
       COUNT(*)                     AS store_weeks,
       ROUND(AVG(sw.revenue), 2)    AS avg_revenue_per_store_week
FROM store_week sw
JOIN dw.dim_date d ON d.date_key = sw.date_key
GROUP BY COALESCE(d.holiday_name, '(regular week)')
ORDER BY avg_revenue_per_store_week DESC;
