"""Logging setup shared by every pipeline stage.

Logs go to stdout (captured by Airflow task logs / docker logs) and to a
rotating file under ``logs/``. Every record carries the pipeline run id so a
single run can be traced across stages.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
from pathlib import Path

from .config import PROJECT_ROOT

_FORMAT = "%(asctime)s | %(levelname)-7s | run=%(run_id)s | %(name)s | %(message)s"


class _RunIdFilter(logging.Filter):
    def __init__(self, run_id: str):
        super().__init__()
        self.run_id = run_id

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "run_id"):
            record.run_id = self.run_id
        return True


def setup_logging(run_id: str = "-", level: str | None = None) -> None:
    level = (level or os.environ.get("LOG_LEVEL", "INFO")).upper()
    log_dir = Path(os.environ.get("LOG_DIR", PROJECT_ROOT / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)

    fmt = logging.Formatter(_FORMAT)
    run_filter = _RunIdFilter(run_id)

    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    stream.addFilter(run_filter)
    root.addHandler(stream)

    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "pipeline.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    file_handler.addFilter(run_filter)
    root.addHandler(file_handler)

    # Spark / py4j are very chatty at INFO.
    for noisy in ("py4j", "pyspark"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
