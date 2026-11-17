"""File locations, both from source and in the installed layout ({app}\\python\\pythonw.exe)."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from . import APP_NAME

IS_WINDOWS = sys.platform == "win32"
EXE = ".exe" if IS_WINDOWS else ""


def package_dir() -> Path:
    return Path(__file__).resolve().parent


def install_root() -> Path:
    return Path(sys.executable).resolve().parent.parent


def data_dir() -> Path:
    override = os.environ.get("BEP_ASSISTANT_DATA_DIR")
    if override:
        base = Path(override)
    elif IS_WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP_NAME
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "bep-assistant"
    base.mkdir(parents=True, exist_ok=True)
    return base


def sub(name: str) -> Path:
    d = data_dir() / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def exports_dir() -> Path:
    docs = Path.home() / "Documents"
    d = (docs if docs.is_dir() else Path.home()) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_llama_server() -> Path | None:
    candidates = [os.environ.get("BEP_ASSISTANT_LLAMA_SERVER"),
                  str(install_root() / "engine" / f"llama-server{EXE}")]
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c)
    found = shutil.which("llama-server")
    return Path(found) if found else None
