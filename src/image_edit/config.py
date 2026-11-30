from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def config_path() -> Path:
    explicit = os.environ.get("IMAGE_EDIT_CONFIG")
    if explicit:
        return Path(explicit).expanduser()
    runtime = Path(sys.prefix)
    if runtime.name == "venv" and runtime.parent.name == "image-edit-skill":
        return runtime.parent / "config.json"
    if os.name == "nt":
        directory = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        directory = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return directory / "image-edit-skill" / "config.json"


def setting(name: str, default: str | None = None) -> str | None:
    if value := os.environ.get(name):
        return value
    path = config_path()
    if not path.is_file():
        return default
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    value = data.get(name, default)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"Expected a string for {name} in {path}")
    return value or default
