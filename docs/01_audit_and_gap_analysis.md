# Phase 1: Audit and Gap Analysis

This audit covers the repository as it was before the data engineering upgrade
(commit `abff6fc`, "Revise README for clarity and updates"). Every number below
comes from the repository's own files or from re-running its code. Nothing is
estimated.

## 1. What the project was

The project is a **pricing and promotion decision engine** for ready-to-eat cereal.
It uses the Dominick's Finer Foods (DFF) scanner dataset from the Kilts Center,
University of Chicago Booth. The workflow lives in notebooks:

| Step | Artifact | What it does |
|---|---|---|
| Cleaning | `notebooks/01_data_cleaning.ipynb` | Loads `wcer.csv` (6,602,582 rows) and `upccer.csv` (490 rows) with pandas, runs diagnostics, filters to 4,654,156 rows and writes `sku_store_week_panel.parquet` |
| EDA | `02_eda.ipynb` | Brand mapping (DESCRIP rules plus manufacturer-block cross-check), size parsing, aggregation to a brand × size × store × week panel (2,690,548 rows) |
| Modelling | `03`, `04`, `05`, `07`, `08` | Log-log fixed-effects demand model (β_own = −1.73), counterfactual price/promotion optimisation, A/B test sizing, cannibalisation and IV robustness checks |
| Serving | `app.py` + `pages/` (7 Streamlit pages) | Interactive simulator/optimiser driven by frozen coefficients and small CSV/Parquet artifacts in `data/processed/` |
| Library | `src/` (10 modules, ~1,700 lines) | `data.py` (pandas loaders/filters), `validation.py` (16 assertions), `features.py` (size/brand parsing), `simulation.py`, `optimization.py`, `scenario.py`, `upload.py`, `plots.py`, `theme.py` |
| Tests | `tests/` (4 files) | **60 tests, all passing** when re-run during the audit |

The raw data is not committed because of its academic licence. `rawData/README.md`
holds a detailed data dictionary.

## 2. Reusable components

| Component | Reused how |
|---|---|
| `src/features.py` (`parse_size`, `extract_brand`, `manufacturer_code`, `clean_descrip`) | Called directly by the Silver product standardisation. A regression test checks that the pipeline reproduces the original `brand_mapping.csv` exactly (486/486 brands and confidence levels). |
| Brand cross-check logic from `02_eda.ipynb` §4 | Ported as-is to `pipeline/silver/product_standardize.py` |
| Cleaning rules from `01_data_cleaning.ipynb` / `src/data.py` (`OK = 1`, `PROFIT ∈ [0, 99]`, `PRICE > 0`, SALE code map, `unit_price = PRICE/QTY`, `unit_cost`, revenue formula, WEEK → date) | Re-expressed as configurable rules (`config/quality_rules.yaml`) and Spark transformations. The benchmark parity check confirms the same row count as the original. |
| `src/validation.py` checks (uniqueness, join coverage, SALE codes, PROFIT sanity range) | Became dataset-level checks in the DQ framework |
| Data dictionary and known anomalies (`rawData/README.md`) | Drove the quarantine reason codes (zero-price weeks, `OK = 0`, undocumented `G`/`L` codes, Latin-1 encoding) |
| Streamlit app, notebooks and the modelling modules | Kept unchanged. They are the analytics consumers of the platform. |

## 3. Gaps against the target (data engineering platform)

| Area | Before | Gap |
|---|---|---|
| Ingestion | `pd.read_csv` of one file inside a notebook | No landing zone, no raw layer, no lineage metadata, no batch concept, Parquet input not supported |
| Processing | Single-process pandas, whole file in memory, re-run from scratch | No distributed engine, no incremental processing, no protection against processing the same file twice |
| Data quality | Assertions in `src/validation.py`, called only from a notebook | Rules are not configurable, rejected rows are dropped instead of kept, no machine-readable reports, nothing stops a bad batch from flowing downstream |
| Modelling for analytics | Wide denormalised panel files | No star schema, no conformed dimensions, no fact table with a declared grain |
| Warehouse / SQL | None | No relational warehouse, keys, indexes or SQL analytics layer |
| Orchestration | Run notebooks in order by hand | No scheduler, dependencies, retries or run logging |
| Environment | `requirements.txt` only | No Docker, no environment-based configuration, no logging configuration |
| Cloud | None | No S3 or Glue path |
| Testing | 60 unit tests for the modelling/app code | No tests for ingestion, transformation or data quality |

### Things that cannot be built honestly from this data

- **`Dim_Customer`**: DFF has no customer or loyalty identifiers. The finest grain
  is the store. The platform models **`dim_store`** as the customer-facing
  dimension (the retail outlet a CPG brand sells into) and does not invent
  customer data.
- **Promotion calendar and spend**: the data has a weekly promotion code per
  product and store (`SALE`), not promotion events, costs or mechanics. So
  `dim_promotion` is a small, code-level dimension, and promotion effectiveness
  is descriptive (promoted weeks compared with the same product-store pair's
  regular weeks), not causal.

## 4. Issues found in the existing repository

These were corrected or documented. None of them changed model results.

1. **README numbers did not match the project's own reports.**
   - The README said own-price elasticity was "−1.2 to −1.5". `reports/demand_model_summary.md` reports **−1.73** (sensitivity grid −1.90 / −1.73 / −1.50).
   - The README said promotion lift was "25–40%". The report gives θ = 0.427, which implies **about +53%**.
   - The README listed scikit-learn, which is not used. `linearmodels` is used.
   - The project structure listed files that are not committed (`sku_store_week_panel.parquet`, `demand_model_coefficients.csv`).
2. `src/data.py` duplicates the notebook's cleaning code but is not imported anywhere. The notebook re-implements it inline.
3. The cleaning log label says `0 ≤ PROFIT < 99`, but the code uses `between(0, 99)`, which is inclusive. The pipeline follows the code.
4. `rawData/README.md` and `docs/DEPLOY.md` refer to `pricing_promotion_decision_engine_plan.tex/.pdf`, which is not in the repository.
5. No logging, no environment configuration and no container definition.

## 5. Decisions

| Decision | Reason |
|---|---|
| Keep the DFF cereal data and do not switch datasets | It is real, large enough (6.6M rows) and messy in documented ways (28% zero-price weeks, trash flags, undocumented codes, Latin-1 bytes, inconsistent size text). Those are exactly the problems a data quality layer is for. |
| Add a new `pipeline/` package and leave `src/`, the notebooks and the app untouched | Avoids rewriting working, tested code. The pipeline imports from `src/` where logic already exists. |
| PySpark in local mode, inside Docker | Spark scales the same code to a cluster (or AWS Glue). Docker avoids the Windows/Hadoop native-library problems and gives one reproducible runtime for Airflow, the CLI and the tests. |
| PostgreSQL as the warehouse, Redshift DDL as an optional variant | Runs locally at no cost. Redshift needs different physical design (dist/sort keys), which is documented in `aws/redshift/schema.sql`. |
| Simulate incremental delivery by splitting the real file by week range | The source is a single historical extract. Splitting it by week (`scripts/stage_landing.py`) is a transparent way to exercise incremental loads with real rows. No synthetic records are added. |
| Do not add Kafka, Kubernetes, dbt, Delta Lake and similar tools | They are not needed for a 6.6M-row batch workload. Dynamic partition overwrite plus a small state file gives idempotent, incremental behaviour that can be fully explained. |

The target architecture and folder structure are in [02_architecture.md](02_architecture.md).
