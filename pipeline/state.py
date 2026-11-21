"""Pipeline state: ingestion manifest and partition-level change tracking.

The state is a small JSON document stored next to the data lake
(``<lake_root>/_state/pipeline_state.json``), so it lives wherever the data
lives (local disk or S3).

It answers three questions that make the pipeline incremental and idempotent:

1. *Has this source file already been ingested?*  Files are identified by
   SHA-256 content hash, so re-dropping the same file is a no-op even if it
   is renamed.
2. *Which Bronze batches has Silver not processed yet?*  Silver reads only
   those batches instead of the full Bronze history.
3. *Which year partitions changed downstream?*  Each stage records the
   partitions it rewrote as "dirty" for the next stage (Silver -> Gold ->
   warehouse load), so later stages also touch only what changed.
"""
from __future__ import annotations

import hashlib
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

import fsspec

log = logging.getLogger(__name__)

_EMPTY_STATE: dict = {
    "files": {},                 # sha256 -> {dataset, path, batch_id, rows, ingested_at}
    "bronze_batches": {},        # dataset -> [batch_id, ...] (in ingestion order)
    "silver_processed": {},      # dataset -> [batch_id, ...]
    "pending_gold_years": [],    # years Silver rewrote and Gold has not rebuilt yet
    "pending_load_years": [],    # years Gold rebuilt and the warehouse has not reloaded yet
    "dims_dirty": False,         # dimensions need rebuild/reload
    "dims_pending_load": False,
}


def to_fsspec_uri(path: str) -> str:
    """Spark uses s3a://, fsspec/s3fs uses s3:// for the same object."""
    return "s3://" + path[len("s3a://"):] if path.startswith("s3a://") else path


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_sha256(path: str, chunk: int = 8 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with fsspec.open(to_fsspec_uri(path), "rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


class StateStore:
    def __init__(self, state_dir: str):
        self.state_dir = state_dir
        self.path = f"{state_dir}/pipeline_state.json"
        self.history_path = f"{state_dir}/run_history.jsonl"
        self._fs, self._fs_path = fsspec.core.url_to_fs(to_fsspec_uri(self.path))
        self._fs.makedirs(self._fs._parent(self._fs_path), exist_ok=True)

    # -- persistence ------------------------------------------------------
    def load(self) -> dict:
        if not self._fs.exists(self._fs_path):
            return json.loads(json.dumps(_EMPTY_STATE))
        with self._fs.open(self._fs_path, "r") as fh:
            state = json.load(fh)
        for k, v in _EMPTY_STATE.items():  # forward-compatible defaults
            state.setdefault(k, json.loads(json.dumps(v)))
        return state

    def save(self, state: dict) -> None:
        # Write-then-rename so a crash never leaves a half-written state file.
        tmp = self._fs_path + ".tmp"
        with self._fs.open(tmp, "w") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
        self._fs.mv(tmp, self._fs_path)

    @contextmanager
    def transaction(self) -> Iterator[dict]:
        """Load state, let the caller mutate it, save only if no exception."""
        state = self.load()
        yield state
        self.save(state)

    # -- run history ------------------------------------------------------
    def append_history(self, record: dict) -> None:
        fs, p = fsspec.core.url_to_fs(to_fsspec_uri(self.history_path))
        line = json.dumps(record, default=str) + "\n"
        if fs.exists(p):
            with fs.open(p, "r") as fh:
                existing = fh.read()
        else:
            existing = ""
        with fs.open(p, "w") as fh:  # S3 objects cannot be appended to in place
            fh.write(existing + line)

    def read_history(self) -> list[dict]:
        fs, p = fsspec.core.url_to_fs(to_fsspec_uri(self.history_path))
        if not fs.exists(p):
            return []
        with fs.open(p, "r") as fh:
            return [json.loads(line) for line in fh if line.strip()]


def merge_sorted(existing: list, new) -> list:
    return sorted(set(existing) | set(new))
