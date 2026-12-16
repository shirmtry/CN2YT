from __future__ import annotations

import json
import re
from pathlib import Path

from .utils import safe_name

_INDEX_NAME = "index.json"


def _index_path(final_root: Path) -> Path:
    return Path(final_root) / _INDEX_NAME


def load_index(final_root: Path) -> dict[str, str]:
    path = _index_path(final_root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items()}


def save_index(final_root: Path, index: dict[str, str]) -> None:
    path = _index_path(final_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")


def find_existing(final_root: Path, source: str, video_id: str) -> Path | None:
    source_root = Path(final_root) / safe_name(source, 20)
    if not source_root.is_dir():
        return None
    for directory in source_root.iterdir():
        if not directory.is_dir():
            continue
        if directory.name == safe_name(video_id, 60) or directory.name.endswith(
            f"__{safe_name(video_id, 60)}"
        ):
            return directory
    return None


def assign_final_dir(final_root: Path, source: str, video_id: str) -> Path:
    existing = find_existing(final_root, source, video_id)
    if existing is not None:
        return existing
    index = load_index(final_root)
    used = set()
    for key, value in index.items():
        if key.isdigit():
            used.add(int(key))
        if value == video_id:
            return Path(final_root) / safe_name(source, 20) / f"{key}__{safe_name(video_id, 60)}"
    source_root = Path(final_root) / safe_name(source, 20)
    if source_root.is_dir():
        for directory in source_root.iterdir():
            match = re.match(r"(\d+)__", directory.name)
            if match:
                used.add(int(match.group(1)))
    number = 1
    while number in used:
        number += 1
    directory = source_root / f"{number}__{safe_name(video_id, 60)}"
    index[str(number)] = video_id
    save_index(final_root, index)
    return directory
