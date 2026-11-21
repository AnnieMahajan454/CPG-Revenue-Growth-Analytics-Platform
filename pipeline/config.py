"""Configuration loading.

Reads YAML files from ``config/`` and resolves ``${VAR:-default}``
placeholders from the environment, so credentials and deployment-specific
paths never live in the repository.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = Path(os.environ.get("PIPELINE_CONFIG_DIR", PROJECT_ROOT / "config"))

_PLACEHOLDER = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def _resolve_env(value: Any) -> Any:
    """Recursively replace ${VAR} / ${VAR:-default} in strings."""
    if isinstance(value, dict):
        return {k: _resolve_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env(v) for v in value]
    if isinstance(value, str):
        def repl(m: re.Match) -> str:
            name, default = m.group(1), m.group(2)
            return os.environ.get(name, default if default is not None else "")
        return _PLACEHOLDER.sub(repl, value)
    return value


def load_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return _resolve_env(raw)


def _as_bool(v: Any) -> bool:
    return str(v).strip().lower() in {"1", "true", "yes", "on"}


def _resolve_path(p: str) -> str:
    """Relative local paths are anchored at the project root; URIs pass through."""
    if "://" in p:
        return p.rstrip("/")
    path = Path(p)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return str(path)


@dataclass(frozen=True)
class Settings:
    raw: dict
    rules: dict

    # ---- storage -------------------------------------------------------
    @property
    def lake_root(self) -> str:
        return _resolve_path(self.raw["storage"]["lake_root"])

    @property
    def landing_dir(self) -> str:
        return _resolve_path(self.raw["storage"]["landing_dir"])

    @property
    def reports_dir(self) -> str:
        return _resolve_path(self.raw["storage"]["reports_dir"])

    def layer_path(self, layer: str, table: str) -> str:
        return f"{self.lake_root}/{layer}/{table}"

    @property
    def state_dir(self) -> str:
        return f"{self.lake_root}/_state"

    # ---- sections ------------------------------------------------------
    @property
    def sources(self) -> dict:
        return self.raw["sources"]

    @property
    def spark(self) -> dict:
        return self.raw["spark"]

    @property
    def warehouse(self) -> dict:
        return self.raw["warehouse"]

    @property
    def aws_enabled(self) -> bool:
        return _as_bool(self.raw.get("aws", {}).get("enabled", False))

    @property
    def aws(self) -> dict:
        return self.raw.get("aws", {})


def load_settings(config_dir: Path | str | None = None) -> Settings:
    cdir = Path(config_dir) if config_dir else CONFIG_DIR
    return Settings(
        raw=load_yaml(cdir / "pipeline.yaml"),
        rules=load_yaml(cdir / "quality_rules.yaml"),
    )
