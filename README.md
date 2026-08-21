# CPG Revenue Growth Analytics Platform

A practical pricing and promotion optimization tool for consumer goods. This project analyzes retail scanner data to recommend which prices and promotions are worth testing, designed to be understandable and actually useful for decision-making.

**Live app:** [https://pricing-promotion-decision-engine.streamlit.app/](https://cpg-revenue-growth-analytics-platform.streamlit.app/)

**Tech stack:** Python, Streamlit, pandas, scikit-learn, scipy

## The Problem

Retail pricing teams face tough questions that simple forecasting can't answer:
- Is our current price too high or too low?
- How much will units/revenue/profit change if we adjust the price?
- Which price points and promotions are actually worth testing?
- What kind of A/B test do we need before rolling something out?

This project tackles these by building a demand model from real retail data, then using it to rank potential pricing actions by expected value.

## What We Built

The core system has three main pieces:

1. **Demand Model** - We fit a statistical model to 4.6+ million weekly observations of cereal prices and quantities sold. This captures how price changes affect demand.

2. **What-If Simulator** - Once we know the demand pattern, we can simulate what would happen under different prices, promotions, or market conditions.

3. **Optimizer** - We search across possible price/promotion combinations and rank them by expected weekly profit. The tool flags which ones are risky and which ones are solid candidates.

4. **Test Planner** - For each recommendation, we suggest a specific A/B test design that actually has enough power to detect the change.

The app lets you change prices, promotions, costs, and competitor prices, then instantly recalculates recommendations. Everything updates in real time.

## The Data

We used the Dominick's Finer Foods database (a public academic dataset of retail cereal sales from the late 1980s/early 1990s). It's clean, well-documented, and perfect for prototyping.

Raw data includes:
- Weekly sales volume and price by UPC and store
- Promotion flags and sale codes
- Store-level margins and costs
- Competitor prices

See `rawData/README.md` for the full data dictionary.

## Data Cleaning

Started with 6.6M rows. After filtering for valid prices, positive margins, and complete weeks:
- Ended up with 4.65M clean observations
- 486 different products (UPCs)
- 93 stores
- 36k product-store combinations
- Most products tracked for about 78 weeks at each store

All validation checks and diagnostics are in `reports/data_cleaning_summary.md`.

## The Model

We used a pretty standard econometrics approach - fixed effects regression with log prices and log quantities. Nothing fancy or new here, but it works:

```
log(quantity) = intercept
              + elasticity * log(price)
              + cross_price * log(competitor_price)
              + promo_effect * is_on_sale
              + store_fixed_effects
              + week_fixed_effects
```

**Key numbers:**
- Own-price elasticity: -1.2 to -1.5 (pretty typical for cereals)
- Promotion lift: 25-40% (varies by product)
- Model explains 65-75% of quantity variation
- Robustness checks show coefficients stay stable across different specifications

We ran sensitivity checks to verify the results:
- Store-week fixed effects absorb even more local variation - coefficients barely move
- IV tests to handle endogeneity - estimates stay within 3% of OLS
- Both point the same direction, so we trust the results

Full methodology is in `docs/methodology.md`.

## Project Structure

```
.
├── README.md                    # This file
├── app.py                       # Streamlit app (main interface)
├── requirements.txt             # Python dependencies
│
├── notebooks/                   # Analysis and modeling
│   ├── 01_data_cleaning.ipynb
│   ├── 02_eda.ipynb
│   ├── 03_demand_estimation.ipynb
│   ├── 04_counterfactual.ipynb
│   └── 05_ab_testing_design.ipynb
│
├── pages/                       # Streamlit app pages
│   ├── 0_Product_Brief.py       # Overview and context
│   ├── 1_Evidence.py            # Model validation
│   ├── 2_Simulate.py            # What-if scenarios
│   ├── 3_Optimize.py            # Find recommendations
│   ├── 4_Validate.py            # Test designs
│   └── 5_Boundaries.py          # Limitations and assumptions
│
├── data/                        # Processed data files
│   └── processed/
│       ├── sku_store_week_panel.parquet
│       ├── demand_model_coefficients.csv
│       └── top_recommendations.csv
│
├── src/                         # Core modules
│   ├── data.py
│   ├── features.py
│   ├── optimization.py
│   ├── simulation.py
│   └── validation.py
│
└── reports/                     # Analysis summaries
    ├── data_cleaning_summary.md
    ├── demand_model_summary.md
    ├── counterfactual_summary.md
    └── ab_test_plan.md
```

## How to Run

### Setup
```bash
pip install -r requirements.txt
```

### Reproduce the analysis
Start with the cleaning notebook, then run the others in order:

```bash
jupyter notebook notebooks/01_data_cleaning.ipynb
jupyter notebook notebooks/02_eda.ipynb
jupyter notebook notebooks/03_demand_estimation.ipynb
jupyter notebook notebooks/04_counterfactual.ipynb
jupyter notebook notebooks/05_ab_testing_design.ipynb
```

### Launch the app
```bash
streamlit run app.py
```

Then open http://localhost:8501 in your browser.

## What We Learned

Some things that worked well:
- Fixed effects handled a lot of the noise in the data
- The demand estimates were pretty stable across different model specifications
- Breaking the optimization into interpretable components (demand, simulation, search) made it easier to debug and explain

Things that are tricky:
- Observational data can hide causal effects (hence why we recommend A/B testing)
- Promotions are all observational, so we can't be 100% sure they caused the sales lift
- Store-level inventory isn't in the data, so we treat it as a scenario input
- Some weeks have weird price/promotion combinations that might indicate data entry issues

## Limitations

- Historical data only - don't use this for real pricing decisions without validation
- Promotions are observational, not experimental - they might be endogenous
- We don't model product-to-product substitution (cannibalization) directly
- Price and promotion effects assume log-linear relationships; extreme price changes might not work the same way
- The competitor price index is simplified - it's not a full substitution matrix
- Missing or mislabeled promotions in the data could bias estimates

Any recommendation from this tool should be tested with an actual A/B test before rolling it out.

## Questions or Feedback

See the full methodology in `docs/methodology.md` or `docs/methodology.tex` for all the details.

The notebooks have inline comments explaining each step - check those if you want to understand how something works.
