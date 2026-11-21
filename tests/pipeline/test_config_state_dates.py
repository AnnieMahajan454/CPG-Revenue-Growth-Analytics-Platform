"""Unit tests for config loading, the state store and the date dimension (no Spark)."""
from __future__ import annotations

from datetime import date

import pandas as pd

from pipeline.config import _resolve_env, load_settings
from pipeline.gold.dates import build_dim_date, easter, week_start
from pipeline.silver.product_standardize import _classify_brand, standardize_products
from pipeline.state import StateStore, file_sha256, merge_sorted, to_fsspec_uri


# ---- config ---------------------------------------------------------------
def test_env_placeholders(monkeypatch):
    monkeypatch.setenv("CPG_TEST_VAR", "from-env")
    monkeypatch.delenv("CPG_MISSING", raising=False)
    out = _resolve_env({"a": "${CPG_TEST_VAR:-x}", "b": ["${CPG_MISSING:-fallback}"], "c": 3,
                        "d": "${CPG_MISSING}"})
    assert out == {"a": "from-env", "b": ["fallback"], "c": 3, "d": ""}


def test_settings_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("LAKE_ROOT", str(tmp_path / "lake"))
    s = load_settings()
    assert s.layer_path("silver", "sales").endswith("lake/silver/sales")
    monkeypatch.setenv("LAKE_ROOT", "s3a://bucket/prefix/")
    s = load_settings()
    assert s.lake_root == "s3a://bucket/prefix"
    assert s.state_dir == "s3a://bucket/prefix/_state"


def test_password_only_from_environment(monkeypatch):
    text = open("config/pipeline.yaml", encoding="utf-8").read()
    assert "password: ${POSTGRES_PASSWORD:-}" in text  # no default secret in the repo
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    assert load_settings().warehouse["password"] == ""
    monkeypatch.setenv("POSTGRES_PASSWORD", "s3cret")
    assert load_settings().warehouse["password"] == "s3cret"


# ---- state ----------------------------------------------------------------
def test_state_roundtrip_and_history(tmp_path):
    store = StateStore(str(tmp_path / "_state"))
    st = store.load()
    assert st["files"] == {} and st["pending_gold_years"] == []
    with store.transaction() as st:
        st["pending_gold_years"] = [1990]
    assert store.load()["pending_gold_years"] == [1990]
    store.append_history({"stage": "bronze", "status": "success"})
    store.append_history({"stage": "silver", "status": "failed"})
    assert [h["stage"] for h in store.read_history()] == ["bronze", "silver"]


def test_transaction_not_saved_on_error(tmp_path):
    store = StateStore(str(tmp_path / "_state"))
    try:
        with store.transaction() as st:
            st["pending_load_years"] = [1991]
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert store.load()["pending_load_years"] == []


def test_file_hash_is_content_based(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "renamed.csv"
    a.write_text("x,y\n1,2\n")
    b.write_text("x,y\n1,2\n")
    assert file_sha256(str(a)) == file_sha256(str(b))


def test_helpers():
    assert merge_sorted([1992, 1990], [1991, 1990]) == [1990, 1991, 1992]
    assert to_fsspec_uri("s3a://b/k") == "s3://b/k"
    assert to_fsspec_uri("/local/p") == "/local/p"


# ---- date dimension -------------------------------------------------------
def test_week_epoch_and_last_week():
    assert week_start(1) == date(1989, 9, 14)
    assert week_start(400) == date(1997, 5, 8)  # matches DFF manual decode table


def test_easter_known_dates():
    assert easter(1990) == date(1990, 4, 15)
    assert easter(1996) == date(1996, 4, 7)


def test_holiday_weeks_match_dff_manual():
    d = build_dim_date().set_index("week_id")
    # DFF manual week decode table: 7 Halloween, 11 Thanksgiving, 15 Christmas, 16 New-Year
    assert d.loc[7, "holiday_name"] == "Halloween"
    assert d.loc[11, "holiday_name"] == "Thanksgiving"
    assert d.loc[15, "holiday_name"] == "Christmas"
    assert d.loc[16, "holiday_name"] == "New Year"
    assert not d.loc[1, "is_holiday_week"]
    assert len(d) == 400 and d["date_key"].is_unique
    assert d.loc[1, "date_key"] == 19890914


# ---- product standardisation ----------------------------------------------
def test_brand_decision_table():
    assert _classify_brand("Post", "Post") == ("Post", "descrip_rule", "high")
    assert _classify_brand("Unknown", "Nabisco") == ("Nabisco", "manufacturer_block", "medium")
    assert _classify_brand("Quaker", "Unknown") == ("Quaker", "descrip_rule", "medium")
    assert _classify_brand("Post", "Kellogg's") == ("Post", "descrip_rule", "low")
    assert _classify_brand("Unknown", "Unknown") == ("Unknown", "unknown", "low")


def test_standardize_products_uses_manufacturer_block():
    # Real DFF rows. RICE KRISPIES HOLIDA has no brand keyword; its manufacturer
    # block (38000) is otherwise all Kellogg's, so the brand is inferred.
    pdf = pd.DataFrame({
        "upc": [3800000110, 3800000000, 3800000101, 3000002390],
        "descrip": ["KELLOGGS CORN FLAKES", "RICE KRISPIES HOLIDA", "~KELLOGGS CORN FLAKE", "QUAKER MULTIGRAIN"],
        "size_raw": ["12 OZ", "10 OZ", "18 OZ", "2/20 O"],
    })
    out = standardize_products(pdf).set_index("upc")
    assert out.loc[3800000000, "brand"] == "Kellogg's"
    assert out.loc[3800000000, "brand_source"] == "manufacturer_block"
    assert out.loc[3800000000, "brand_confidence"] == "medium"
    assert out.loc[3800000110, "brand_confidence"] == "high"
    assert bool(out.loc[3800000101, "is_discontinued"])
    assert not bool(out.loc[3800000110, "is_discontinued"])
    assert out.loc[3800000110, "size_oz"] == 12.0
    assert out.loc[3000002390, "size_kind"] == "oz_bundle"
    assert out.loc[3000002390, "brand"] == "Quaker"


def test_standardize_products_matches_original_brand_mapping():
    """Regression: the pipeline reproduces the original project's brand_mapping.csv."""
    ref = pd.read_csv("data/processed/brand_mapping.csv")
    pdf = ref.rename(columns={"UPC": "upc", "DESCRIP": "descrip", "SIZE": "size_raw"})[["upc", "descrip", "size_raw"]]
    out = standardize_products(pdf)
    merged = out.merge(ref, left_on="upc", right_on="UPC")
    assert len(merged) == len(ref)
    assert (merged["brand"] == merged["brand_final"]).all()
    assert (merged["brand_confidence_x"] == merged["brand_confidence_y"]).all()
