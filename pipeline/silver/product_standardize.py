"""Product master standardisation (pure pandas, no Spark).

Re-uses the brand and size parsing that already existed in the analytics
layer (``src/features.py``) and the DESCRIP-rule vs manufacturer-block brand
cross-check from ``notebooks/02_eda.ipynb`` section 4, so the pipeline
produces the same brand mapping as the original analysis.
"""
from __future__ import annotations

import pandas as pd

from src.features import clean_descrip, extract_brand, manufacturer_code, parse_size


def _classify_brand(rule: str, block: str) -> tuple[str, str, str]:
    """Same decision table as notebooks/02_eda.ipynb section 4."""
    if rule != "Unknown" and rule == block:
        return rule, "descrip_rule", "high"
    if rule == "Unknown" and block != "Unknown":
        return block, "manufacturer_block", "medium"
    if rule != "Unknown" and block == "Unknown":
        return rule, "descrip_rule", "medium"
    if rule != "Unknown":  # rule and block disagree
        return rule, "descrip_rule", "low"
    return "Unknown", "unknown", "low"


def standardize_products(pdf: pd.DataFrame) -> pd.DataFrame:
    """Derive clean description, size, brand and status flags (pure pandas)."""
    out = pdf.copy()
    descrip = out["descrip"].fillna("")
    out["descrip_clean"] = descrip.map(clean_descrip)
    parsed = out["size_raw"].map(lambda s: parse_size(s if pd.notna(s) else None))
    out["size_oz"] = parsed.map(lambda t: t[0]).astype("float64")
    out["size_kind"] = parsed.map(lambda t: t[1])
    out["manufacturer_code"] = manufacturer_code(out["upc"].astype("int64")).astype("int64")

    out["_brand_rule"] = out["descrip"].map(lambda d: extract_brand(d)[0])
    known = out[out["_brand_rule"] != "Unknown"]
    block = (known.groupby("manufacturer_code")["_brand_rule"]
             .agg(lambda s: s.value_counts().idxmax()))
    out["_block_brand"] = out["manufacturer_code"].map(block).fillna("Unknown")
    classified = [_classify_brand(r, b) for r, b in zip(out["_brand_rule"], out["_block_brand"])]
    out["brand"] = [c[0] for c in classified]
    out["brand_source"] = [c[1] for c in classified]
    out["brand_confidence"] = [c[2] for c in classified]

    # DFF description control characters (rawData/README section 3.5).
    out["is_discontinued"] = descrip.str.contains("~", regex=False)
    out["is_trial_size"] = descrip.str.contains("<", regex=False)
    out["is_combo_store_only"] = descrip.str.contains("#", regex=False)
    return out.drop(columns=["_brand_rule", "_block_brand"])
