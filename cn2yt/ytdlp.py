from __future__ import annotations

import importlib.util
import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .errors import PipelineError


class YtDlpError(PipelineError):
    pass


def find_ytdlp(explicit_path: str = "") -> list[str]:
    if explicit_path:
        candidate = Path(explicit_path)
        if candidate.is_file():
            return [str(candidate)]
        found = shutil.which(explicit_path)
        if found:
            return [found]
        raise YtDlpError(f"Khong tim thay yt-dlp tai '{explicit_path}'.")
    found = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
    if found:
        return [found]
    if importlib.util.find_spec("yt_dlp") is None:
        raise YtDlpError(
            "yt-dlp chua duoc cai dat. Chay: pip install yt-dlp (hoac pip install -r requirements.txt)."
        )
    return [sys.executable, "-m", "yt_dlp"]


def _redacted_command(args: list[str]) -> list[str]:
    redacted: list[str] = []
    hide_next = False
    for arg in args:
        if hide_next:
            redacted.append("<redacted>")
            hide_next = False
            continue
        redacted.append(arg)
        if arg in ("--cookies", "--username", "--password", "--video-password", "--add-header"):
            hide_next = True
    return redacted


def run_ytdlp(
    args: list[str],
    *,
    timeout: int = 300,
    cwd: Path | None = None,
    logger: logging.Logger | None = None,
) -> subprocess.CompletedProcess[str]:
    command = args
    log = logger or logging.getLogger("cn2yt.ytdlp")
    log.debug("Chay lenh: %s", " ".join(_redacted_command(command)))
    try:
        return subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise YtDlpError(f"Khong chay duoc yt-dlp: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise YtDlpError(f"yt-dlp vuot qua thoi gian cho phep ({timeout}s).") from exc


def parse_json_output(result: subprocess.CompletedProcess[str], context: str) -> dict[str, Any]:
    stdout = (result.stdout or "").strip()
    if result.returncode != 0 and not stdout:
        tail = (result.stderr or "").strip().splitlines()[-8:]
        raise YtDlpError(f"{context} that bai (exit={result.returncode}): {' | '.join(tail)}")
    try:
        parsed = json.loads(stdout)
    except ValueError as exc:
        tail = (result.stderr or "").strip().splitlines()[-8:]
        raise YtDlpError(f"{context}: khong doc duoc JSON tu yt-dlp: {' | '.join(tail)}") from exc
    if not isinstance(parsed, dict):
        raise YtDlpError(f"{context}: ket qua yt-dlp khong phai object JSON.")
    return parsed
