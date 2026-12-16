from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any


def file_sha256(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _probe(path: Path, ffprobe_path: str) -> tuple[dict[str, Any] | None, str]:
    try:
        proc = subprocess.run(
            [
                ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=format_name,duration,size,bit_rate:stream=index,codec_type,codec_name,codec_long_name,width,height",
                "-of",
                "json",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"ffprobe error: {exc}"
    if proc.returncode != 0:
        return None, (proc.stderr or "ffprobe failed").strip()[:300]
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        return None, f"ffprobe JSON error: {exc}"
    if not isinstance(data, dict):
        return None, "ffprobe returned non-object"
    return data, ""


def _decode(path: Path, ffmpeg_path: str, *, full_decode: bool, timeout: int) -> tuple[bool, str]:
    command = [ffmpeg_path, "-v", "error", "-i", str(path)]
    if not full_decode:
        command += ["-map", "0:v:0", "-frames:v", "60"]
    command += ["-f", "null", "-"]
    try:
        proc = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"ffmpeg decode error: {exc}"
    if proc.returncode != 0:
        return False, (proc.stderr or "ffmpeg decode failed").strip()[:300]
    stderr = (proc.stderr or "").strip()
    if stderr:
        return False, stderr[:300]
    return True, ""


def validate_media_file(
    path: str | Path,
    *,
    ffprobe_path: str = "ffprobe",
    ffmpeg_path: str = "ffmpeg",
    require_audio: bool = False,
    full_decode: bool = True,
    timeout: int = 300,
    include_sha256: bool = True,
) -> dict[str, Any]:
    """Validate a downloaded media file; never trust extension/exit code alone."""
    file_path = Path(path)
    result: dict[str, Any] = {
        "valid": False,
        "reason_code": "download_media_invalid",
        "reason": "",
        "path": str(file_path),
        "exists": file_path.is_file(),
        "size_bytes": 0,
        "format": "",
        "duration_s": 0.0,
        "has_video": False,
        "has_audio": False,
        "video_codec": "",
        "audio_codec": "",
        "width": 0,
        "height": 0,
        "decode_ok": False,
        "decode_mode": "full" if full_decode else "sample_60_frames",
        "sha256": "",
    }
    if not file_path.is_file():
        result["reason"] = "file khong ton tai"
        return result
    try:
        size = file_path.stat().st_size
    except OSError as exc:
        result["reason"] = f"khong doc duoc file: {exc}"
        return result
    result["size_bytes"] = size
    if size <= 0:
        result["reason"] = "file rong (0 byte)"
        return result
    try:
        head = file_path.open("rb").read(32)
    except OSError as exc:
        result["reason"] = f"khong mo duoc file: {exc}"
        return result
    if b"<html" in head.lower() or head.lstrip().startswith((b"{", b"[")):
        result["reason"] = "file la HTML/JSON, khong phai media"
        return result

    probe, probe_err = _probe(file_path, ffprobe_path)
    if probe is None:
        result["reason"] = f"ffprobe khong nhan dien duoc media: {probe_err}"
        return result
    fmt = probe.get("format") if isinstance(probe.get("format"), dict) else {}
    format_name = str(fmt.get("format_name") or "")
    result["format"] = format_name
    if not any(token in format_name.lower() for token in ("mp4", "mov", "m4a", "3gp", "matroska", "webm")):
        result["reason"] = f"container khong ho tro/khong hop le: {format_name or 'unknown'}"
        return result
    try:
        duration = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    result["duration_s"] = round(duration, 3)
    if duration <= 0:
        result["reason"] = "duration khong hop le (<= 0)"
        return result
    streams = probe.get("streams") if isinstance(probe.get("streams"), list) else []
    videos = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"]
    audios = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"]
    result["has_video"] = bool(videos)
    result["has_audio"] = bool(audios)
    if videos:
        result["video_codec"] = str(videos[0].get("codec_name") or "")
        try:
            result["width"] = int(videos[0].get("width") or 0)
            result["height"] = int(videos[0].get("height") or 0)
        except (TypeError, ValueError):
            pass
    if audios:
        result["audio_codec"] = str(audios[0].get("codec_name") or "")
    if not result["has_video"]:
        result["reason"] = "khong co video stream"
        return result
    if require_audio and not result["has_audio"]:
        result["reason"] = "khong co audio stream"
        return result
    decode_ok, decode_err = _decode(
        file_path, ffmpeg_path, full_decode=full_decode, timeout=timeout
    )
    result["decode_ok"] = decode_ok
    if not decode_ok:
        result["reason"] = f"khong decode duoc media: {decode_err}"
        return result
    if include_sha256:
        try:
            result["sha256"] = file_sha256(file_path)
        except OSError as exc:
            result["reason"] = f"khong tinh duoc sha256: {exc}"
            return result
    result["valid"] = True
    result["reason_code"] = ""
    result["reason"] = "ok"
    return result


def validation_sidecar_path(path: str | Path) -> Path:
    file_path = Path(path)
    return file_path.with_name(file_path.name + ".validation.json")


def save_validation(path: str | Path, report: dict[str, Any]) -> None:
    try:
        stat = Path(path).stat()
        payload = dict(report)
        payload["_size"] = stat.st_size
        payload["_mtime_ns"] = stat.st_mtime_ns
        target = validation_sidecar_path(path)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


def load_cached_validation(path: str | Path) -> dict[str, Any] | None:
    file_path = Path(path)
    target = validation_sidecar_path(file_path)
    if not file_path.is_file() or not target.is_file():
        return None
    try:
        stat = file_path.stat()
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("_size") != stat.st_size or data.get("_mtime_ns") != stat.st_mtime_ns:
        return None
    data.pop("_size", None)
    data.pop("_mtime_ns", None)
    return data
