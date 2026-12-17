from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

APP_DIR_NAME = "CN2YT"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def source_project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _env_data_override() -> str:
    return (os.environ.get("CN2YT_HOME") or os.environ.get("CN2YT_DATA_DIR") or "").strip()


def app_data_root() -> Path:
    override = _env_data_override()
    if override:
        return Path(os.path.expandvars(override)).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if not base:
            base = str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_DIR_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_DIR_NAME


def project_root() -> Path:
    override = _env_data_override()
    if override:
        return app_data_root()
    if is_frozen():
        return app_data_root()
    return source_project_root()


def resource_root() -> Path:
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
    return source_project_root()


def resource_path(*parts: str) -> Path:
    path = resource_root()
    for part in parts:
        path = path / part
    return path


def initialize_runtime_data(root: str | Path | None = None) -> dict[str, Any]:
    target = Path(root).expanduser().resolve() if root is not None else project_root()
    target.mkdir(parents=True, exist_ok=True)
    created_dirs: list[str] = []
    copied: list[str] = []
    for rel in (
        "config",
        "assets",
        "data/work",
        "data/library",
        "data/logs",
        "data/final",
        "secrets",
        "logs",
    ):
        directory = target / rel
        if not directory.exists():
            directory.mkdir(parents=True, exist_ok=True)
            created_dirs.append(rel)
        else:
            directory.mkdir(parents=True, exist_ok=True)
    resources = (
        ("config/config.example.yaml", "config/config.yaml"),
        ("assets/watermark.png", "assets/watermark.png"),
        (".env.example", ".env"),
        (".env.example", ".env.example"),
    )
    for source_rel, dest_rel in resources:
        source = resource_path(*source_rel.split("/"))
        destination = target / dest_rel
        if source.is_file() and not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            copied.append(dest_rel)
    return {
        "root": str(target),
        "created_dirs": created_dirs,
        "copied": copied,
    }
