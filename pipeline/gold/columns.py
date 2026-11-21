"""Gold column contracts shared by the Spark build and the (Spark-free) warehouse loader."""

FACT_COLUMNS = [
    "date_key", "store_key", "product_key", "promo_key", "week_id",
    "units_sold", "bundle_qty", "bundle_price", "unit_price", "unit_cost",
    "gross_margin_pct", "revenue", "cost_of_goods", "gross_profit", "is_promo", "year",
]
