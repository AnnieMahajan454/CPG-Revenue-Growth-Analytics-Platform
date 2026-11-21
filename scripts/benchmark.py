"""Benchmark the original pandas processing against the new pipeline.

Every measured step runs as a separate process; wall-clock time and the peak
proportional memory (PSS) of the whole process tree (Python + Spark's JVM)
are sampled with psutil every 0.2 s. Results are written to reports/benchmarks/.

Scenarios
---------
legacy        src.data.load_panel(rawData) + write the cleaned panel to
              Parquet - the original project's cleaning path
              (notebooks/01_data_cleaning.ipynb).
full          empty lake -> whole wcer.csv -> bronze, silver, gold (+ load
              when POSTGRES_PASSWORD is set), each stage timed separately.
incremental   empty lake -> weeks 1-300 (all stages), then a second delivery
              of weeks 301-400 timed separately, then a run with no new data.
parity        compare legacy cleaned panel vs Silver: rows, revenue,
              distinct UPCs/stores/weeks.

Usage (inside the Docker image):
    python scripts/benchmark.py --scenarios legacy full incremental parity
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "reports" / "benchmarks"
BENCH_LAKE = Path(os.environ.get("BENCH_ROOT", "/data/bench"))


def _pss(p: psutil.Process) -> int:
    """Proportional set size: shared pages are split between the processes
    sharing them, so summing over the process tree (Python + JVM + Python
    workers) does not double-count. Falls back to RSS where PSS is unavailable."""
    try:
        return p.memory_full_info().pss
    except (AttributeError, psutil.AccessDenied):
        return p.memory_info().rss


def measure(cmd: list[str], env: dict | None = None, label: str = "") -> dict:
    """Run cmd, sample RSS of the process tree, return timing + peak memory."""
    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, cwd=ROOT, env={**os.environ, **(env or {})},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    peak = 0
    stop = threading.Event()

    def sample():
        nonlocal peak
        try:
            p = psutil.Process(proc.pid)
        except psutil.NoSuchProcess:
            return
        while not stop.is_set():
            try:
                procs = [p] + p.children(recursive=True)
                peak = max(peak, sum(_pss(x) for x in procs))
            except psutil.Error:
                pass
            time.sleep(0.2)

    th = threading.Thread(target=sample, daemon=True)
    th.start()
    out, _ = proc.communicate()
    stop.set()
    th.join()
    secs = round(time.perf_counter() - t0, 2)
    res = {"label": label, "cmd": " ".join(cmd), "seconds": secs,
           "peak_pss_mb": round(peak / 2**20, 1), "exit_code": proc.returncode}
    print(f"  {label:<38} {secs:>8.2f}s  peak {res['peak_pss_mb']:>8.1f} MB  exit={proc.returncode}", flush=True)
    if proc.returncode != 0:
        print(out[-4000:])
        raise SystemExit(f"step failed: {label}")
    res["stdout_tail"] = out[-1500:]
    return res


def lake_env(name: str) -> dict:
    base = BENCH_LAKE / name
    return {"LAKE_ROOT": str(base / "lake"), "LANDING_DIR": str(base / "landing"),
            "DQ_REPORTS_DIR": str(base / "reports")}


def reset(name: str) -> dict:
    shutil.rmtree(BENCH_LAKE / name, ignore_errors=True)
    env = lake_env(name)
    Path(env["LANDING_DIR"]).mkdir(parents=True, exist_ok=True)
    return env


RAW = BENCH_LAKE / "raw"


def prepare_raw() -> None:
    """Copy rawData/ onto the same volume as the lake so legacy and pipeline
    read the source from identical storage (a Windows bind mount is slower)."""
    RAW.mkdir(parents=True, exist_ok=True)
    for f in ("wcer.csv", "upccer.csv"):
        src, dst = ROOT / "rawData" / f, RAW / f
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copyfile(src, dst)


def stage(env: dict, *args: str) -> None:
    subprocess.run([sys.executable, "scripts/stage_landing.py", "--source", str(RAW),
                    "--landing", env["LANDING_DIR"], *args],
                   cwd=ROOT, check=True, stdout=subprocess.DEVNULL)


def pipeline_stages(with_load: bool) -> list[str]:
    return ["bronze", "silver", "gold"] + (["load"] if with_load else [])


def run_stages(env: dict, prefix: str, with_load: bool) -> list[dict]:
    rows = []
    for st in pipeline_stages(with_load):
        rows.append(measure([sys.executable, "-m", "pipeline.run", "--stage", st,
                             "--run-id", f"bench-{prefix}-{st}"], env, f"{prefix}: {st}"))
    return rows


LEGACY_SNIPPET = """
import json, sys, time
from pathlib import Path
from src.data import load_panel
t = time.perf_counter()
panel = load_panel(Path(sys.argv[2]))
load_s = time.perf_counter() - t
out = Path(sys.argv[1]); out.parent.mkdir(parents=True, exist_ok=True)
panel.to_parquet(out, index=False)
print(json.dumps({'rows': len(panel), 'load_panel_seconds': round(load_s, 2),
                  'revenue': float(panel['revenue'].astype('float64').sum()),
                  'upcs': int(panel['UPC'].nunique()), 'stores': int(panel['STORE'].nunique()),
                  'weeks': int(panel['WEEK'].nunique())}))
"""


def scenario_legacy() -> dict:
    print("[legacy] pandas load_panel + parquet write")
    out = BENCH_LAKE / "legacy" / "sku_store_week_panel.parquet"
    r = measure([sys.executable, "-c", LEGACY_SNIPPET, str(out), str(RAW)], label="legacy: load_panel + to_parquet")
    r["result"] = json.loads(r["stdout_tail"].strip().splitlines()[-1])
    return r


def scenario_full(with_load: bool) -> dict:
    print("[full] whole file through the pipeline")
    env = reset("full")
    stage(env)
    if with_load:
        env["POSTGRES_DB"] = os.environ.get("BENCH_POSTGRES_DB", "cpg_dw")
    steps = run_stages(env, "full", with_load)
    return {"steps": steps, "total_seconds": round(sum(s["seconds"] for s in steps), 2)}


def scenario_incremental(with_load: bool) -> dict:
    print("[incremental] weeks 1-300, then 301-400, then no new data")
    env = reset("incremental")
    stage(env, "--weeks", "1-300")
    initial = run_stages(env, "initial weeks 1-300", with_load=False)
    stage(env, "--weeks", "301-400", "--no-products")
    delta = run_stages(env, "delta weeks 301-400", with_load=False)
    noop = run_stages(env, "no new data", with_load=False)
    return {"initial": initial, "delta": delta, "noop": noop,
            "initial_seconds": round(sum(s["seconds"] for s in initial), 2),
            "delta_seconds": round(sum(s["seconds"] for s in delta), 2),
            "noop_seconds": round(sum(s["seconds"] for s in noop), 2)}


def scenario_parity() -> dict:
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    legacy_path = BENCH_LAKE / "legacy" / "sku_store_week_panel.parquet"
    silver_path = Path(lake_env("full")["LAKE_ROOT"]) / "silver" / "sales"
    if not legacy_path.exists() or not silver_path.exists():
        raise SystemExit("parity needs the legacy and full scenarios to have run")
    lg = ds.dataset(legacy_path).to_table(columns=["UPC", "STORE", "WEEK", "revenue"])
    sv = ds.dataset(silver_path, partitioning="hive").to_table(columns=["upc", "store_id", "week", "revenue"])

    def stats(t, u, s, w):
        return {"rows": t.num_rows,
                "revenue": round(pc.sum(pc.cast(t["revenue"], "float64")).as_py(), 2),
                "upcs": len(pc.unique(t[u])), "stores": len(pc.unique(t[s])), "weeks": len(pc.unique(t[w]))}
    res = {"legacy": stats(lg, "UPC", "STORE", "WEEK"), "silver": stats(sv, "upc", "store_id", "week")}
    res["rows_match"] = res["legacy"]["rows"] == res["silver"]["rows"]
    res["revenue_rel_diff"] = abs(res["legacy"]["revenue"] - res["silver"]["revenue"]) / res["legacy"]["revenue"]
    print(f"[parity] {json.dumps(res)}")
    return res


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--scenarios", nargs="+", default=["legacy", "full", "incremental", "parity"],
                   choices=["legacy", "full", "incremental", "parity"])
    p.add_argument("--with-load", action="store_true", help="include the PostgreSQL load in 'full'")
    args = p.parse_args()

    results: dict = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "machine": {"platform": platform.platform(), "python": platform.python_version(),
                    "cpus": psutil.cpu_count(), "memory_gb": round(psutil.virtual_memory().total / 2**30, 1)},
        "spark": {"master": os.environ.get("SPARK_MASTER", "local[*]"),
                  "driver_memory": os.environ.get("SPARK_DRIVER_MEMORY", "3g")},
    }
    prepare_raw()
    for sc in args.scenarios:
        if sc == "legacy":
            results["legacy"] = scenario_legacy()
        elif sc == "full":
            results["full"] = scenario_full(args.with_load)
        elif sc == "incremental":
            results["incremental"] = scenario_incremental(args.with_load)
        elif sc == "parity":
            results["parity"] = scenario_parity()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for name in (f"results_{stamp}.json", "results_latest.json"):
        (OUT_DIR / name).write_text(json.dumps(results, indent=2))
    print(f"written {OUT_DIR / 'results_latest.json'}")


if __name__ == "__main__":
    main()
