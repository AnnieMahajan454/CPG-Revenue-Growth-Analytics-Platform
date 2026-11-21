"""Copy source files from rawData/ into the landing zone.

The Dominick's data is a single historical extract, but a real feed arrives
in periodic batches. To exercise incremental processing with the real data,
this script can deliver ``wcer.csv`` in week ranges, e.g.::

    # initial load: weeks 1-300 (plus the product master)
    python scripts/stage_landing.py --weeks 1-300
    python -m pipeline.run --stage all
    # next delivery: weeks 301-400 only
    python scripts/stage_landing.py --weeks 301-400 --no-products
    python -m pipeline.run --stage all

Rows are copied verbatim (no cleaning); only the week filter is applied.
``--format parquet`` writes the slice as Parquet (all columns as strings) to
exercise the Parquet ingestion path.
"""
from __future__ import annotations

import argparse
import csv
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.config import load_settings  # noqa: E402


def parse_weeks(spec: str | None) -> tuple[int, int] | None:
    if not spec:
        return None
    lo, hi = (int(x) for x in spec.split("-"))
    if lo > hi:
        raise SystemExit("--weeks must be LOW-HIGH")
    return lo, hi


def stage_sales(src: Path, landing: Path, weeks: tuple[int, int] | None, fmt: str) -> Path:
    if weeks is None and fmt == "csv":
        dest = landing / "wcer.csv"
        shutil.copyfile(src, dest)
        return dest
    lo, hi = weeks or (1, 10_000)
    name = f"wcer_weeks_{lo:03d}_{min(hi, 999):03d}"
    tmp = landing / f".{name}.csv.tmp"
    with open(src, newline="", encoding="latin-1") as fin, \
            open(tmp, "w", newline="", encoding="latin-1") as fout:
        reader = csv.reader(fin)
        writer = csv.writer(fout)
        header = next(reader)
        writer.writerow(header)
        wi = header.index("WEEK")
        n = 0
        for row in reader:
            if lo <= int(row[wi]) <= hi:
                writer.writerow(row)
                n += 1
    if fmt == "parquet":
        import pyarrow.csv as pacsv
        import pyarrow.parquet as pq
        cols = pacsv.ConvertOptions(column_types={c: "string" for c in header},
                                    strings_can_be_null=False)
        table = pacsv.read_csv(tmp, read_options=pacsv.ReadOptions(encoding="latin-1"),
                               convert_options=cols)
        dest = landing / f"{name}.parquet"
        pq.write_table(table, dest)
        tmp.unlink()
    else:
        dest = landing / f"{name}.csv"
        tmp.replace(dest)  # atomic rename: the pipeline never sees a partial file
    print(f"staged {n:,} sales rows (weeks {lo}-{hi}) -> {dest}")
    return dest


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--source", default=str(ROOT / "rawData"))
    p.add_argument("--landing", default=None, help="defaults to LANDING_DIR from config")
    p.add_argument("--weeks", default=None, help="week range LOW-HIGH (default: whole file)")
    p.add_argument("--format", choices=["csv", "parquet"], default="csv")
    p.add_argument("--no-products", action="store_true", help="do not copy upccer.csv")
    args = p.parse_args()

    src = Path(args.source)
    landing = Path(args.landing or load_settings().landing_dir)
    landing.mkdir(parents=True, exist_ok=True)
    if not (src / "wcer.csv").exists():
        raise SystemExit(f"{src / 'wcer.csv'} not found - see rawData/README.md for the download")
    if not args.no_products:
        shutil.copyfile(src / "upccer.csv", landing / "upccer.csv")
        print(f"staged product master -> {landing / 'upccer.csv'}")
    stage_sales(src / "wcer.csv", landing, parse_weeks(args.weeks), args.format)


if __name__ == "__main__":
    main()
