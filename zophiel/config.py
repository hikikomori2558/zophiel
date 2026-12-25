from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import yaml

ROOT = Path(__file__).resolve().parents[1]

_settings_cache: Dict[str, Any] = {}


def load_yaml(rel_path: str) -> Any:
    with open(ROOT / rel_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def settings() -> Dict[str, Any]:
    """settings.yaml с кэшем на процесс (скрипты однократные — этого достаточно)."""
    if not _settings_cache:
        _settings_cache.update(load_yaml("config/settings.yaml"))
    return _settings_cache


def load_sources() -> Dict[str, Any]:
    return load_yaml("config/sources.yaml")


def load_keywords() -> Dict[str, Any]:
    return load_yaml("config/keywords.yaml")


def db_path() -> Path:
    return ROOT / settings()["paths"]["db"]


def raw_dir() -> Path:
    return ROOT / settings()["paths"]["raw"]
