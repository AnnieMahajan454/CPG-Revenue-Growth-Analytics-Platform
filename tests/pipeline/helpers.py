"""Shared test data and writers for the pipeline tests."""
from __future__ import annotations

from pathlib import Path

SALES_HEADER = "STORE,UPC,WEEK,MOVE,QTY,PRICE,SALE,PROFIT,OK,PRICE_HEX,PROFIT_HEX"
# Real rows from the DFF product master (upccer.csv).
PRODUCTS_CSV = (
    "COM_CODE,UPC,DESCRIP,SIZE,CASE,NITEM\n"
    "311,3800000110,KELLOGGS CORN FLAKES,12 OZ,24,2506101\n"
    "311,3800000000,RICE KRISPIES HOLIDA,15 OZ,12,2507601\n"
    "311,3800000101,~KELLOGGS CORN FLAKE,7 OZ,14,2507941\n"
    "311,3000002390,QUAKER MULTIGRAIN,18 OZ,9,2500631\n"
)


def write_sales(landing: Path, name: str, rows: list[str]) -> Path:
    p = landing / name
    p.write_text(SALES_HEADER + "\n" + "\n".join(rows) + "\n", encoding="latin-1")
    return p


def write_products(landing: Path, text: str = PRODUCTS_CSV) -> Path:
    p = landing / "upccer.csv"
    p.write_text(text, encoding="latin-1")
    return p
