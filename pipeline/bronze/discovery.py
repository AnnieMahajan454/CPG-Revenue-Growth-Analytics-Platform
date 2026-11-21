"""Landing-zone file discovery (no Spark import, so Airflow checks stay cheap)."""
from __future__ import annotations

import fsspec

from ..config import Settings
from ..state import StateStore, file_sha256, to_fsspec_uri

# Expected source columns (Dominick's Finer Foods file layout).
SOURCE_COLUMNS: dict[str, dict[str, list[str]]] = {
    "sales": {
        "required": ["STORE", "UPC", "WEEK", "MOVE", "QTY", "PRICE", "SALE", "PROFIT", "OK"],
        "optional": ["PRICE_HEX", "PROFIT_HEX"],
    },
    "products": {
        "required": ["COM_CODE", "UPC", "DESCRIP", "SIZE", "CASE", "NITEM"],
        "optional": [],
    },
}


def discover_files(settings: Settings, dataset: str) -> list[str]:
    fs, root = fsspec.core.url_to_fs(to_fsspec_uri(settings.landing_dir))
    found: set[str] = set()
    for pattern in settings.sources[dataset]["patterns"]:
        found.update(fs.glob(f"{root.rstrip('/')}/{pattern}"))
    prefix = "s3a://" if settings.landing_dir.startswith("s3a://") else ""
    return sorted(prefix + p if prefix and not p.startswith(prefix) else p for p in found)


def pending_files(settings: Settings, store: StateStore) -> list[str]:
    """Files in landing that are not yet ingested (used by the Airflow short-circuit)."""
    known = store.load()["files"]
    return [p for ds in SOURCE_COLUMNS for p in discover_files(settings, ds)
            if file_sha256(p) not in known]
