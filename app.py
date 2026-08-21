"""Pricing & Promotion Decision Engine — Streamlit MVP entry / Overview."""
from __future__ import annotations
import sys
from pathlib import Path

import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.simulation import load_top_recommendations
from src.theme import (
    apply_page_theme, page_intro,
    sidebar_brand, section_header,
)

st.set_page_config(
    page_title='Pricing & Promotion Decision Engine',
    page_icon='📊',
    layout='wide',
)

apply_page_theme()

# ---- Sidebar (branded) ----
sidebar_brand(
    name='Pricing Engine',
    tag='Decision product for pricing teams',
)

# ---- Hero ----
page_intro(
    icon='',
    kicker='Pricing Optimization Tool',
    title='Find better prices to test.',
    tagline='Analyze pricing data, generate test candidates, and validate results before rollout.',
)

section_header(
    'How it works',
    caption='Three simple steps',
)
c1, c2, c3 = st.columns(3)
with c1:
    st.markdown('**1. Optimize**')
    st.caption('See pricing recommendations for each product and store.')
    st.page_link('pages/3_Optimize.py', label='View recommendations')
with c2:
    st.markdown('**2. Validate**')
    st.caption('Check if your A/B test is long enough.')
    st.page_link('pages/4_Validate.py', label='Run validation')
with c3:
    st.markdown('**3. Test Your Data**')
    st.caption('Upload your own data and get recommendations.')
    st.page_link('pages/6_Upload.py', label='Upload data')

st.divider()

# ---- Load data ----
@st.cache_data
def _load_data():
    return load_top_recommendations()

top_df = _load_data()

# ---- Top-10 table ----
section_header(
    'Top-10 pricing candidates',
    caption='Ready to test. Click on Optimize to explore more or Upload to use your own data.',
)

home_show_technical = st.toggle('Show technical columns', value=False, key='home_tech',
                                help='Adds promo flag, observed/test quantities, '
                                     'observed/test profit, and percent lift.')

decision_cols = {
    'brand_final':           'Brand',
    'STORE':                 'Store',
    'mean_p':                'Current price ($)',
    'opt_price':             'Test price ($)',
    'profit_lift_abs':       'Expected lift ($/wk)',
    'opt_hits_upper':        'At price ceiling?',
}
technical_cols = {
    'size_oz_rounded':       'Size (oz)',
    'opt_promo':             'Promo (model)',
    'baseline_q':            'Observed units/wk',
    'opt_q':                 'Test units/wk',
    'baseline_profit':       'Observed profit ($/wk)',
    'opt_profit':            'Test profit ($/wk)',
    'profit_lift_pct':       'Lift (%)',
}
display_cols = {**decision_cols, **technical_cols} if home_show_technical else decision_cols
top_view = top_df.rename(columns=display_cols)[list(display_cols.values())]
st.dataframe(top_view.style.format({
    'Size (oz)':                       '{:.2f}',
    'Current price ($)':               '{:.2f}',
    'Test price ($)':                  '{:.2f}',
    'Expected lift ($/wk)':            '${:.0f}',
    'Observed units/wk':               '{:.1f}',
    'Test units/wk':                   '{:.1f}',
    'Observed profit ($/wk)':          '${:.0f}',
    'Test profit ($/wk)':              '${:.0f}',
    'Lift (%)':                        '{:.0f}%',
}), width='stretch', hide_index=True)

st.markdown('---')
st.caption(
    "Data: Dominick's Finer Foods Cereals, 1989–1996. "
    'Sample academic dataset used for demonstration.'
)
