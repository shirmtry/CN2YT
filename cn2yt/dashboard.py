from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
import webbrowser
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
import yaml

from . import __version__
from .config import (
    PROJECT_ROOT,
    WATERMARK_POSITIONS,
    Config,
    ConfigError,
    WatermarkConfig,
    resolve_path,
)
from .dashboard_ui import render_page
from .dubbing import probe_duration_ms
from .library_index import load_index
from .link_parser import parse_video_ids
from .localizer import Localizer
from .models import (
    BLOCKED_STATUSES,
    STATUS_BLOCKED_LICENSE,
    STATUS_FAILED,
    Candidate,
)
from .orchestrator import Pipeline
from .reason_codes import classify_status, reason_fields, stored_status_info
from .runtime_paths import is_frozen
from .state import StateDB, iso, utc_now
from .subtitles import (
    SubtitleError,
    build_ass_file,
    build_srt_file,
    detect_content_rect,
    extract_hardsub_segments,
    load_segments_file,
    mask_original_subtitle_and_burn,
    resolve_subtitle_margin_v,
    translate_segments_with_memory,
    verify_burned_subtitles,
    write_segments_json,
)
from .utils import detect_platform, safe_name

JOBS: dict[str, dict[str, Any]] = {}
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_VIDEO_KEYS: set[str] = set()
_ACTIVE_JOB_ID: str | None = None
MAX_PASTE_CHARS = 200_000
DEMO_EXCLUDED_IDS = {"7714996039913160441", "dQw4w9WgXcQ", "NGpPTQlztBo"}
_VALID_STATUS_FILTERS = {
    "all", "*", "ready", "partial", "blocked", "failed", "processing", "other",
    "blocked_failed", "skipped",
}
_VALID_SORTS = {
    "stt", "stt_asc", "stt_desc", "time", "created", "created_at", "updated",
    "updated_at", "title", "name", "duration", "length", "id", "video_id",
}


def _duration_text(seconds: Any) -> str:
    try:
        value = float(seconds or 0.0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    total = int(round(value))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _string_list(value: Any, limit: int = 20) -> list[str]:
    items: list[str] = []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return items
    for item in value:
        text = str(item or "").strip()
        if text and text not in items:
            items.append(text)
        if len(items) >= limit:
            break
    return items


def _video_key(item: dict[str, Any]) -> str:
    platform = str(item.get("platform") or "douyin").lower()
    if platform in ("", "unknown"):
        platform = detect_platform(str(item.get("url") or "")) or "douyin"
    return f"{platform}:{item.get('video_id', '')}"


class RerunSourceMissingError(ValueError):
    pass


def _reason_for_row(row: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(row, dict):
        return reason_fields({})
    return reason_fields(
        classify_status(
            row.get("status"),
            row.get("error"),
            stored=stored_status_info(row),
            retry_at=row.get("next_retry_at"),
        )
    )


def _find_state_row(
    config: Config, video_id: str
) -> tuple[str | None, dict[str, Any] | None]:
    try:
        with StateDB(config.state.db_path) as state:
            rows = [
                row
                for row in state.all_videos()
                if str(row.get("video_id") or "") == str(video_id)
            ]
    except Exception:
        return None, None
    if not rows:
        return None, None
    rows.sort(key=lambda row: (0 if row.get("platform") == "douyin" else 1, str(row.get("video_key") or "")))
    row = rows[0]
    return str(row.get("video_key") or ""), row


def _state_rows_by_key(config: Config) -> dict[str, dict[str, Any]]:
    try:
        with StateDB(config.state.db_path) as state:
            return {str(row["video_key"]): row for row in state.all_videos()}
    except Exception:
        return {}

PLACEHOLDER_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360" viewBox="0 0 640 360">'
    '<defs><linearGradient id="g" x1="0" x2="1" y1="0" y2="1">'
    '<stop offset="0" stop-color="#312e81"/><stop offset="1" stop-color="#7c3aed"/>'
    "</linearGradient></defs>"
    '<rect width="640" height="360" fill="url(#g)"/>'
    '<text x="320" y="188" text-anchor="middle" fill="rgba(255,255,255,.82)" '
    'font-family="Segoe UI,Arial" font-size="34" font-weight="700">cn2yt</text>'
    "</svg>"
)


async def _read_optional_json(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(400, "JSON khong hop le.") from exc
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise HTTPException(400, "Payload phai la object JSON.")
    return payload


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _find_video_dir(config: Config, video_id: str) -> Path | None:
    root = config.cleanup.keep_final_in
    if not root.is_dir():
        return None
    safe_id = safe_name(video_id, 60)
    for directory in root.glob("*/*"):
        if not directory.is_dir():
            continue
        name = directory.name
        if name == safe_id or name.endswith(f"__{safe_id}"):
            return directory
        info = directory / "source_info.json"
        if info.is_file():
            payload = _load_json(info)
            if str(payload.get("video_id") or "") == video_id:
                return directory
    return None


def ensure_thumbnail(
    directory: Path | None,
    video_file: Path | None = None,
    ffmpeg_path: str = "ffmpeg",
) -> Path | None:
    if directory is None or not directory.is_dir():
        return None
    for name in ("thumbnail.jpg", "thumbnail.png", "cover.jpg", "thumbnail.webp"):
        path = directory / name
        if path.is_file() and path.stat().st_size > 0:
            return path
    video = video_file or (directory / "edited.mp4")
    if not video.is_file():
        return None
    output = directory / "thumbnail.jpg"
    for seek in ("1", "0"):
        try:
            subprocess.run(
                [
                    ffmpeg_path,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    seek,
                    "-i",
                    str(video),
                    "-vf",
                    "scale=320:180:force_original_aspect_ratio=decrease,"
                    "pad=320:180:(ow-iw)/2:(oh-ih)/2",
                    "-frames:v",
                    "1",
                    "-q:v",
                    "3",
                    str(output),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        try:
            if output.is_file() and output.stat().st_size > 0:
                return output
        except OSError:
            pass
        try:
            output.unlink(missing_ok=True)
        except OSError:
            pass
    return None


def _status_group(status: str) -> str:
    value = (status or "").strip().lower()
    if value in ("ready", "uploaded") or value.startswith("ready"):
        return "ready"
    if "partial" in value:
        return "partial"
    if value.startswith("blocked"):
        return "blocked"
    if "failed" in value or value in ("error", "failed_dubbing"):
        return "failed"
    if value in (
        "processing",
        "queued",
        "discovered",
        "downloaded",
        "edited",
        "pending",
        "new",
    ) or "processing" in value:
        return "processing"
    return "other"


def _last_strategy_for(
    config: Config, meta: dict[str, Any], video_id: str
) -> str:
    attempts = meta.get("download_attempts")
    if isinstance(attempts, list) and attempts:
        for item in reversed(attempts):
            if isinstance(item, dict) and item.get("strategy"):
                return str(item["strategy"])
    info = meta.get("info") if isinstance(meta.get("info"), dict) else {}
    extractor = str(info.get("extractor") or "")
    if extractor:
        return extractor
    diag_path = (
        config.app.workdir
        / "douyin"
        / safe_name(video_id, 60)
        / "download_diagnostics.json"
    )
    if diag_path.is_file():
        diag = _load_json(diag_path)
        diag_attempts = diag.get("attempts")
        if isinstance(diag_attempts, list) and diag_attempts:
            last = diag_attempts[-1]
            if isinstance(last, dict) and last.get("strategy"):
                return str(last["strategy"])
        if diag.get("provider"):
            return str(diag["provider"])
    return ""


def _path_exists_nonempty(value: Any) -> bool:
    if not value:
        return False
    try:
        path = Path(str(value))
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def collect_videos(config: Config) -> list[dict[str, Any]]:
    index = load_index(config.cleanup.keep_final_in)
    reverse = {value: key for key, value in index.items()}
    state_rows: dict[str, dict[str, Any]] = {}
    try:
        with StateDB(config.state.db_path) as state:
            state_rows = {row["video_key"]: row for row in state.all_videos()}
    except Exception:
        state_rows = {}
    videos: list[dict[str, Any]] = []
    root = config.cleanup.keep_final_in
    for video_file in root.glob("*/*/edited.mp4"):
        directory = video_file.parent
        name = directory.name
        video_id = name.split("__", 1)[1] if "__" in name else name
        source = directory.parent.name
        metadata = _load_json(directory / "youtube_metadata.json")
        source_info = _load_json(directory / "source_info.json")
        if source_info.get("video_id"):
            video_id = str(source_info["video_id"])
        row = state_rows.get(f"{source}:{video_id}") or state_rows.get(f"douyin:{video_id}")
        status = str(row["status"]) if row else "ready"
        stt = name.split("__", 1)[0] if "__" in name else reverse.get(video_id, "")
        dubbing = metadata.get("dubbing") if isinstance(metadata.get("dubbing"), dict) else {}
        report = _load_json(directory / "dubbing_report.json")
        merged_dubbing: dict[str, Any] = dict(report)
        merged_dubbing.update(dubbing or {})
        translation = (
            metadata.get("translation") if isinstance(metadata.get("translation"), dict) else {}
        )
        display_status = status
        reason = str((row or {}).get("error") or "")
        dubbing_status = str(merged_dubbing.get("status") or "")
        mask_fix = metadata.get("mask_fix") if isinstance(metadata.get("mask_fix"), dict) else {}
        mask_fixed = bool(mask_fix.get("fixed"))
        if status in ("ready", "uploaded") and dubbing_status == "partial":
            display_status = "partial"
            parts = []
            for failure in merged_dubbing.get("failed_phrases") or []:
                if isinstance(failure, dict):
                    parts.append(
                        f"phrase {failure.get('phrase_index')} "
                        f"{failure.get('error_code')} retries={failure.get('retries')}"
                    )
            if not parts:
                parts = [
                    str(item)[:120] for item in (merged_dubbing.get("warnings") or [])[:2]
                ]
            reason = "Dubbing partial: " + (
                "; ".join(parts) if parts else "xem dubbing_report.json"
            )
        elif status in ("ready", "uploaded") and dubbing_status in ("failed", "no_segments"):
            display_status = "failed_dubbing"
            reason = f"Dubbing {dubbing_status}: " + "; ".join(
                str(item)[:120] for item in (merged_dubbing.get("warnings") or [])[:2]
            )
        if not reason and mask_fixed:
            reason = str(mask_fix.get("note") or "Da fix mask theo OCR bbox")
        segments: list[Any] = []
        segments_path = directory / "segments.json"
        if segments_path.is_file():
            try:
                payload = json.loads(segments_path.read_text(encoding="utf-8"))
                if isinstance(payload, list):
                    segments = payload
            except (OSError, ValueError):
                segments = []
        phrases_count = (
            merged_dubbing.get("phrases_count")
            if merged_dubbing.get("phrases_count") is not None
            else merged_dubbing.get("segments_count")
        )
        if phrases_count is None and segments:
            phrases_count = len(segments)
        trimmed_count = merged_dubbing.get("trimmed_count")
        if trimmed_count is None:
            trimmed_count = sum(
                1
                for item in merged_dubbing.get("segments") or []
                if isinstance(item, dict) and item.get("trimmed")
            )
        sub_info = metadata.get("subtitles") if isinstance(metadata.get("subtitles"), dict) else {}
        state_meta = (row or {}).get("meta") if isinstance((row or {}).get("meta"), dict) else {}
        state_sub = (
            state_meta.get("subtitles") if isinstance(state_meta.get("subtitles"), dict) else {}
        )
        ensure_thumbnail(directory, video_file, config.editor.ffmpeg_path)
        has_thumbnail = any(
            (directory / candidate).is_file()
            for candidate in ("thumbnail.jpg", "thumbnail.png", "cover.jpg", "thumbnail.webp")
        )
        duration_s = round(
            probe_duration_ms(video_file, config.editor.ffprobe_path) / 1000, 2
        )
        voice_used = str(
            merged_dubbing.get("voice_used") or merged_dubbing.get("voice") or ""
        )
        provider = str(
            translation.get("provider_used") or metadata.get("translation_provider") or ""
        )
        warnings: list[str] = []
        for source_warnings in (
            merged_dubbing.get("warnings"),
            sub_info.get("warnings"),
            translation.get("warnings"),
        ):
            for warning in _string_list(source_warnings):
                if warning not in warnings:
                    warnings.append(warning)
        notes: list[str] = []
        if reason:
            notes.append(reason)
        if mask_fixed:
            mask_note = str(mask_fix.get("note") or "Da fix mask theo OCR bbox")
            if reason != mask_note and not any("fix mask" in note.casefold() for note in notes):
                notes.append(f"Đã fix mask: {mask_note}")
        status_info = reason_fields(classify_status(display_status, reason))
        local_path_value = (row or {}).get("local_path")
        source_exists = (
            _path_exists_nonempty(local_path_value)
            if local_path_value
            else _path_exists_nonempty(directory / "edited_zh.mp4")
        )
        final_exists = _path_exists_nonempty(video_file)
        ocr_ran = bool(
            sub_info.get("segments_count")
            or sub_info.get("mode")
            or state_sub.get("segments_count")
            or state_sub.get("mode")
            or segments
        )
        translation_ran = bool(
            sub_info.get("translation_status") in ("ok", "fallback_original")
            or sub_info.get("translation_provider")
            or translation.get("provider_used")
            or metadata.get("translation_provider")
        )
        dubbing_ran = bool(dubbing or report) and bool(
            dubbing_status or merged_dubbing.get("segments")
        )
        voice_mapping = (
            merged_dubbing.get("voice_mapping")
            or merged_dubbing.get("speaker_voice_mapping")
            or {}
        )
        if not isinstance(voice_mapping, dict):
            voice_mapping = {}
        speaker_count = int(
            merged_dubbing.get("speaker_count")
            or len(merged_dubbing.get("speakers") or {})
            if isinstance(merged_dubbing.get("speakers"), dict)
            else merged_dubbing.get("speaker_count") or 0
        )
        videos.append(
            {
                "stt": stt,
                "video_id": video_id,
                "source": source,
                "platform": source,
                "url": source_info.get("url") or (row or {}).get("source_url") or "",
                "title": metadata.get("title") or (row or {}).get("title") or video_id,
                "duration": duration_s,
                "duration_s": duration_s,
                "duration_text": _duration_text(duration_s),
                "status": display_status,
                "state_status": status,
                "status_group": _status_group(display_status),
                "reason": reason,
                "reason_code": status_info["reason_code"],
                "reason_message": status_info["reason_message"],
                "action_hint": status_info["action_hint"],
                "can_approve": status_info["can_approve"],
                "can_retry_download": status_info["can_retry_download"],
                "needs_approval": status_info["can_approve"],
                "manual_action_required": bool(
                    status_info["can_approve"] or status_info["can_retry_download"]
                ),
                "last_strategy": _last_strategy_for(config, state_meta, video_id),
                "source_exists": source_exists,
                "final_exists": final_exists,
                "ocr_ran": ocr_ran,
                "translation_ran": translation_ran,
                "dubbing_ran": dubbing_ran,
                "speaker_count": speaker_count,
                "voice_mapping": voice_mapping,
                "notes": notes,
                "warnings": warnings,
                "translation_provider": provider,
                "provider": provider,
                "source_gender": str(merged_dubbing.get("source_gender") or ""),
                "voice_used": voice_used,
                "voice": voice_used,
                "dubbing_status": dubbing_status,
                "phrases_count": phrases_count if phrases_count is not None else 0,
                "segments_count": len(segments),
                "trimmed_count": trimmed_count or 0,
                "target_language": sub_info.get("target_language")
                or state_sub.get("target_language", ""),
                "mask_mode": sub_info.get("mask_mode") or state_sub.get("mask_mode") or "",
                "ocr_mode": sub_info.get("ocr_mode") or state_sub.get("ocr_mode") or "",
                "mask_fixed": mask_fixed,
                "folder": str(directory),
                "files": sorted(path.name for path in directory.iterdir() if path.is_file()),
                "thumbnail_url": f"/media/{video_id}/thumbnail.jpg",
                "has_thumbnail": has_thumbnail,
                "has_file": True,
                "has_video": True,
                "source_info": source_info,
                "youtube_metadata": metadata,
                "created_at": (row or {}).get("updated_at", ""),
                "updated_at": (row or {}).get("updated_at", ""),
            }
        )

    known_ids = {item["video_id"] for item in videos}
    for key, row in state_rows.items():
        source, _, video_id = key.partition(":")
        if not video_id or video_id in known_ids:
            continue
        status = str(row.get("status") or "")
        if status in ("ready", "uploaded", "skipped"):
            continue
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        localization = meta.get("localization") if isinstance(meta.get("localization"), dict) else {}
        dubbing = meta.get("dubbing") if isinstance(meta.get("dubbing"), dict) else {}
        mask_fix = meta.get("mask_fix") if isinstance(meta.get("mask_fix"), dict) else {}
        state_reason = str(row.get("error") or "")
        state_notes = [state_reason] if state_reason else []
        if mask_fix.get("fixed"):
            mask_note = str(mask_fix.get("note") or "Da fix mask theo OCR bbox")
            if state_reason != mask_note:
                state_notes.append(f"Đã fix mask: {mask_note}")
        duration_s = round(float(row.get("duration") or 0), 2)
        state_voice = str(dubbing.get("voice_used") or dubbing.get("voice") or "")
        state_provider = str(localization.get("translation_provider") or "")
        state_info = _reason_for_row(row)
        source_exists = _path_exists_nonempty(row.get("local_path"))
        final_exists = _path_exists_nonempty(row.get("edited_path"))
        state_sub = meta.get("subtitles") if isinstance(meta.get("subtitles"), dict) else {}
        state_voice_mapping = (
            dubbing.get("voice_mapping")
            or dubbing.get("speaker_voice_mapping")
            or {}
        )
        if not isinstance(state_voice_mapping, dict):
            state_voice_mapping = {}
        state_speaker_count = int(
            dubbing.get("speaker_count")
            or (len(dubbing.get("speakers") or {}) if isinstance(dubbing.get("speakers"), dict) else 0)
        )
        videos.append(
            {
                "stt": reverse.get(video_id, ""),
                "video_id": video_id,
                "source": source,
                "platform": source,
                "url": row.get("source_url") or "",
                "title": row.get("title") or video_id,
                "duration": duration_s,
                "duration_s": duration_s,
                "duration_text": _duration_text(duration_s),
                "status": status or "failed",
                "state_status": status or "failed",
                "status_group": _status_group(status or "failed"),
                "reason": state_reason,
                "reason_code": state_info["reason_code"],
                "reason_message": state_info["reason_message"],
                "action_hint": state_info["action_hint"],
                "can_approve": state_info["can_approve"],
                "can_retry_download": state_info["can_retry_download"],
                "needs_approval": state_info["can_approve"],
                "manual_action_required": bool(
                    state_info["can_approve"] or state_info["can_retry_download"]
                ),
                "last_strategy": _last_strategy_for(config, meta, video_id),
                "source_exists": source_exists,
                "final_exists": final_exists,
                "ocr_ran": bool(state_sub.get("segments_count") or state_sub.get("mode")),
                "translation_ran": bool(
                    state_sub.get("translation_status") in ("ok", "fallback_original")
                    or state_sub.get("translation_provider")
                    or state_provider
                ),
                "dubbing_ran": bool(dubbing) and bool(dubbing.get("status") or dubbing.get("segments")),
                "speaker_count": state_speaker_count,
                "voice_mapping": state_voice_mapping,
                "notes": state_notes,
                "warnings": _string_list(dubbing.get("warnings")),
                "translation_provider": state_provider,
                "provider": state_provider,
                "source_gender": str(dubbing.get("source_gender") or ""),
                "voice_used": state_voice,
                "voice": state_voice,
                "dubbing_status": str(dubbing.get("status") or ""),
                "phrases_count": 0,
                "segments_count": 0,
                "trimmed_count": 0,
                "target_language": "",
                "mask_mode": "",
                "ocr_mode": "",
                "mask_fixed": bool(mask_fix.get("fixed")),
                "folder": "",
                "files": [],
                "thumbnail_url": f"/media/{video_id}/thumbnail.jpg",
                "has_thumbnail": False,
                "has_file": False,
                "has_video": False,
                "source_info": {},
                "youtube_metadata": {},
                "created_at": row.get("updated_at", ""),
                "updated_at": row.get("updated_at", ""),
            }
        )

    def sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
        stt = str(item.get("stt") or "")
        if stt.isdigit():
            return (0, int(stt), str(item.get("video_id") or ""))
        return (1, 0, str(item.get("video_id") or ""))

    videos.sort(key=sort_key)
    return videos


def filter_videos(
    videos: list[dict[str, Any]],
    *,
    status: str = "all",
    q: str = "",
    sort: str = "stt",
) -> list[dict[str, Any]]:
    filtered = list(videos)
    status_value = (status or "all").strip().lower()
    if status_value and status_value not in ("all", "*"):
        if status_value == "blocked_failed":
            filtered = [
                item
                for item in filtered
                if _status_group(str(item.get("status") or "")) in ("blocked", "failed")
            ]
        elif status_value == "skipped":
            filtered = [
                item
                for item in filtered
                if _status_group(str(item.get("status") or "")) == "other"
                or str(item.get("status") or "").lower() == "skipped"
            ]
        else:
            filtered = [
                item
                for item in filtered
                if _status_group(str(item.get("status") or "")) == status_value
                or str(item.get("status") or "").lower() == status_value
            ]
    query = (q or "").strip().casefold()
    if query:
        def matches(item: dict[str, Any]) -> bool:
            extra = " ".join(
                [
                    *(str(note) for note in (item.get("notes") or [])),
                    *(str(warning) for warning in (item.get("warnings") or [])),
                ]
            )
            haystack = (
                " ".join(
                    str(item.get(key) or "")
                    for key in (
                        "title",
                        "video_id",
                        "stt",
                        "source",
                        "platform",
                        "reason",
                        "voice_used",
                        "voice",
                        "translation_provider",
                        "provider",
                        "source_gender",
                        "mask_mode",
                        "ocr_mode",
                        "status",
                        "dubbing_status",
                        "url",
                    )
                )
                + " "
                + extra
            ).casefold()
            return query in haystack

        filtered = [item for item in filtered if matches(item)]
    sort_value = (sort or "stt").strip().lower()
    if sort_value in ("time", "created", "created_at", "updated", "updated_at"):
        filtered.sort(
            key=lambda item: (
                str(item.get("updated_at") or item.get("created_at") or ""),
                str(item.get("video_id") or ""),
            ),
            reverse=True,
        )
    elif sort_value in ("title", "name"):
        filtered.sort(key=lambda item: str(item.get("title") or "").casefold())
    elif sort_value in ("duration", "length"):
        filtered.sort(
            key=lambda item: float(item.get("duration") or 0.0), reverse=True
        )
    elif sort_value in ("id", "video_id"):
        filtered.sort(key=lambda item: str(item.get("video_id") or ""))
    elif sort_value == "stt_desc":
        def stt_desc_key(item: dict[str, Any]) -> tuple[int, int, str]:
            stt = str(item.get("stt") or "")
            if stt.isdigit():
                return (0, -int(stt), str(item.get("video_id") or ""))
            return (1, 0, str(item.get("video_id") or "").lower())

        filtered.sort(key=stt_desc_key)
    else:
        def stt_key(item: dict[str, Any]) -> tuple[int, int, str]:
            stt = str(item.get("stt") or "")
            if stt.isdigit():
                return (0, int(stt), str(item.get("video_id") or ""))
            return (1, 0, str(item.get("video_id") or ""))

        filtered.sort(key=stt_key)
    return filtered


def video_stats(videos: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, Any] = {
        "total": len(videos),
        "ready": 0,
        "partial": 0,
        "blocked": 0,
        "failed": 0,
        "processing": 0,
        "skipped": 0,
        "other": 0,
        "blocked_failed": 0,
        "by_status": {},
    }
    for item in videos:
        group = _status_group(str(item.get("status") or ""))
        counts[group] = int(counts.get(group, 0)) + 1
        if group == "other":
            counts["skipped"] += 1
        raw = str(item.get("status") or "unknown")
        counts["by_status"][raw] = int(counts["by_status"].get(raw, 0)) + 1
    counts["blocked_failed"] = int(counts["blocked"]) + int(counts["failed"])
    return counts


def _existing_video_info(config: Config) -> tuple[set[str], dict[str, str], int]:
    ids: set[str] = set()
    stt_by_id: dict[str, str] = {}
    max_stt = 0
    index = load_index(config.cleanup.keep_final_in)
    for stt, video_id in index.items():
        value = str(video_id or "")
        if not value:
            continue
        ids.add(value)
        stt_by_id[value] = str(stt)
        if str(stt).isdigit():
            max_stt = max(max_stt, int(stt))
    root = config.cleanup.keep_final_in
    if root.is_dir():
        for directory in root.glob("*/*"):
            if not directory.is_dir():
                continue
            name = directory.name
            if "__" in name:
                stt, video_id = name.split("__", 1)
                ids.add(video_id)
                if stt.isdigit():
                    stt_by_id.setdefault(video_id, stt)
                    max_stt = max(max_stt, int(stt))
            else:
                ids.add(name)
    try:
        with StateDB(config.state.db_path) as state:
            for row in state.all_videos():
                video_id = str(row.get("video_id") or "")
                if video_id:
                    ids.add(video_id)
    except Exception:
        pass
    return ids, stt_by_id, max_stt


def _entries_from_payload(
    payload: Any, default_platform: str = "douyin"
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    if isinstance(payload, list):
        payload = {"video_ids": payload}
    if not isinstance(payload, dict):
        payload = {"text": str(payload or "")}
    platform = str(payload.get("platform") or default_platform or "douyin").lower()
    raw_entries = payload.get("entries")
    if isinstance(raw_entries, list) and raw_entries and not payload.get("text"):
        entries: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        duplicates = 0
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            video_id = str(item.get("video_id") or "").strip()
            url = str(item.get("normalized_url") or item.get("url") or "").strip()
            entry_platform = str(item.get("platform") or platform).lower()
            if not url and video_id:
                url = (
                    f"https://www.douyin.com/video/{video_id}"
                    if entry_platform == "douyin"
                    else video_id
                )
            if not video_id or not url:
                continue
            key = (entry_platform, video_id)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            entry = dict(item)
            entry["video_id"] = video_id
            entry["normalized_url"] = url
            entry["platform"] = entry_platform
            entries.append(entry)
        return entries, [], duplicates
    text = payload.get("text")
    if not text:
        for key in ("raw", "input", "urls", "video_ids", "ids"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                text = value
                break
            if isinstance(value, list) and value:
                lines = []
                for item in value:
                    if isinstance(item, dict):
                        lines.append(
                            str(
                                item.get("normalized_url")
                                or item.get("url")
                                or item.get("video_id")
                                or ""
                            )
                        )
                    else:
                        lines.append(str(item))
                text = "\n".join(lines)
                break
    parsed = parse_video_ids(str(text or ""), default_platform=platform)
    return parsed.entries, parsed.invalid, parsed.duplicates


def _new_job_item(
    video_id: str,
    url: str,
    platform: str,
    source: str = "",
    title_hint: str = "",
) -> dict[str, Any]:
    return {
        "video_id": video_id,
        "url": url,
        "platform": platform,
        "source": source,
        "title_hint": title_hint,
        "status": "queued",
        "error": "",
        "reason_code": "",
        "reason_message": "",
        "action_hint": "",
        "can_approve": False,
        "can_retry_download": False,
        "needs_approval": False,
        "state_status": "",
    }


def _start_background_job(
    config: Config,
    logger: logging.Logger,
    items: list[dict[str, Any]],
    *,
    duplicates: int = 0,
    invalid: list[dict[str, Any]] | None = None,
    on_claimed: Any = None,
) -> tuple[str, list[dict[str, Any]], int]:
    global _ACTIVE_JOB_ID
    run_id = uuid.uuid4().hex[:12]
    claimed_keys: list[str] = []
    runnable: list[dict[str, Any]] = []
    dup = duplicates
    with _ACTIVE_LOCK:
        if _ACTIVE_JOB_ID is not None:
            raise HTTPException(
                409,
                "Dang co batch job khac chay. Vui long cho job do hoan tat.",
            )
        for item in items:
            key = _video_key(item)
            if key in _ACTIVE_VIDEO_KEYS:
                dup += 1
                item["status"] = "duplicate"
                item["error"] = "Video dang duoc xu ly trong job khac."
                continue
            _ACTIVE_VIDEO_KEYS.add(key)
            claimed_keys.append(key)
            runnable.append(item)
        if not runnable:
            raise HTTPException(409, "Video dang duoc xu ly trong job khac.")
        _ACTIVE_JOB_ID = run_id
    try:
        if on_claimed is not None:
            on_claimed(runnable)
        JOBS[run_id] = {
            "run_id": run_id,
            "status": "queued",
            "total": len(runnable),
            "completed": 0,
            "current": "",
            "items": runnable,
            "duplicates": dup,
            "invalid": invalid or [],
            "created_at": iso(),
            "detail": "",
        }
        thread = threading.Thread(
            target=_run_enqueue_job,
            args=(config, logger, run_id, runnable, claimed_keys),
            daemon=True,
        )
        thread.start()
    except Exception:
        with _ACTIVE_LOCK:
            for key in claimed_keys:
                _ACTIVE_VIDEO_KEYS.discard(key)
            if _ACTIVE_JOB_ID == run_id:
                _ACTIVE_JOB_ID = None
        JOBS.pop(run_id, None)
        raise
    return run_id, runnable, dup


def _run_enqueue_job(
    config: Config,
    logger: logging.Logger,
    run_id: str,
    items: list[dict[str, Any]],
    claimed_keys: list[str] | None = None,
) -> None:
    global _ACTIVE_JOB_ID
    job = JOBS[run_id]
    job["status"] = "running"
    job["started_at"] = iso()
    pipeline: Pipeline | None = None
    try:
        pipeline = Pipeline(config, logger, dry_run=None)
        for index, item in enumerate(job["items"]):
            item["status"] = "processing"
            job["current"] = item["video_id"]
            try:
                platform = str(item.get("platform") or "douyin").lower()
                if platform == "unknown" or not platform:
                    platform = detect_platform(str(item.get("url") or "")) or "douyin"
                stats = pipeline.run_url(
                    str(item["url"]),
                    platform,
                    title_override=str(item.get("title_hint") or ""),
                )
                row = None
                try:
                    row = pipeline.state.get(f"{platform}:{item['video_id']}")
                except Exception:
                    row = None
                status = str((row or {}).get("status") or "")
                if not status:
                    if getattr(stats, "uploaded", 0):
                        status = "uploaded"
                    elif getattr(stats, "ready", 0):
                        status = "ready"
                    else:
                        status = "done"
                item["status"] = status
                item["error"] = str((row or {}).get("error") or "")[:300]
                if row is not None:
                    info = _reason_for_row(row)
                    item.update(info)
                    item["needs_approval"] = info["can_approve"]
                    item["state_status"] = status
                else:
                    item.update(reason_fields(classify_status(status, item["error"])))
                item["result"] = stats.as_dict() if hasattr(stats, "as_dict") else {}
            except Exception as exc:
                item["status"] = "failed"
                item["error"] = str(exc)[:300]
                item.update(reason_fields(classify_status("failed", str(exc))))
                item["needs_approval"] = False
            job["completed"] = index + 1
        with _ACTIVE_LOCK:
            for key in claimed_keys or []:
                _ACTIVE_VIDEO_KEYS.discard(key)
            if _ACTIVE_JOB_ID == run_id:
                _ACTIVE_JOB_ID = None
        job["status"] = "done"
    except Exception as exc:
        job["status"] = "failed"
        job["detail"] = str(exc)[:500]
    finally:
        job["current"] = ""
        job["finished_at"] = iso()
        if pipeline is not None:
            try:
                pipeline.close()
            except Exception:
                pass
        if claimed_keys:
            with _ACTIVE_LOCK:
                for key in claimed_keys:
                    _ACTIVE_VIDEO_KEYS.discard(key)
        with _ACTIVE_LOCK:
            if _ACTIVE_JOB_ID == run_id:
                _ACTIVE_JOB_ID = None


def _find_rerun_source(
    config: Config, directory: Path, source: str, video_id: str
) -> Path | None:
    candidates = [
        directory / "edited_zh.mp4",
        directory / "edited_pre_sub.mp4",
        directory / "source.mp4",
        directory / "raw.mp4",
    ]
    workdirs = [
        config.app.workdir / safe_name(source, 20) / safe_name(video_id, 60),
        config.app.workdir / source / video_id,
    ]
    for workdir in workdirs:
        if workdir.is_dir():
            for path in sorted(workdir.glob("*.mp4")):
                if path.name.startswith("edited"):
                    continue
                candidates.append(path)
    for path in candidates:
        if path.is_file() and path.stat().st_size > 0:
            return path
    return None


def _mux_audio(
    video_path: Path, audio_source: Path, output_path: Path, ffmpeg_path: str
) -> bool:
    try:
        result = subprocess.run(
            [
                ffmpeg_path,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(video_path),
                "-i",
                str(audio_source),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0?",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(output_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and output_path.is_file()


def rerun_mask_for_video(
    config: Config,
    logger: logging.Logger,
    video_id: str,
    *,
    reextract: bool = False,
) -> dict[str, Any]:
    directory = _find_video_dir(config, video_id)
    if directory is None:
        raise LookupError("Khong tim thay video trong thu muc final.")
    source = directory.parent.name
    source_info = _load_json(directory / "source_info.json")
    if source_info.get("platform"):
        source = str(source_info["platform"])
    source_video = _find_rerun_source(config, directory, source, video_id)
    if source_video is None:
        raise RerunSourceMissingError(
            "Khong con video goc sach (edited_zh.mp4/video raw) de rerun mask; "
            "can re-run tu dau (tai lai video)."
        )
    cfg = config.subtitles
    log = logger.getChild("rerun_mask")
    segments_path = directory / "segments.json"
    segments = []
    old_segments = []
    if segments_path.is_file():
        try:
            old_segments = load_segments_file(segments_path)
        except Exception:
            old_segments = []
    if not reextract and segments_path.is_file():
        segments = list(old_segments)
    if reextract or not segments:
        segments = extract_hardsub_segments(
            source_video,
            config=cfg,
            logger=log,
            debug_path=directory / "ocr_debug.json",
        )
        if not segments:
            raise ValueError("OCR khong tim thay phu de trong video goc.")
        localizer = Localizer(config, logger)
        translation = translate_segments_with_memory(
            segments,
            localizer,
            cfg.target_language,
            memory_segments=old_segments,
            logger=log,
        )
        if translation.status != "ok" and not any(
            segment.text_translated and segment.text_translated != segment.text_src
            for segment in segments
        ):
            raise ValueError("Dich phu de that bai; khong the rerun mask.")
        build_srt_file(segments, directory / "subs.zh.srt", use_translation=False)
        build_srt_file(segments, directory / f"subs.{cfg.target_language}.srt")
        write_segments_json(segments, segments_path)
    elif not any(
        (segment.text_translated or "").strip() for segment in segments
    ):
        localizer = Localizer(config, logger)
        translation = translate_segments_with_memory(
            segments,
            localizer,
            cfg.target_language,
            memory_segments=old_segments,
            logger=log,
        )
        if translation.status != "ok" and not any(
            segment.text_translated and segment.text_translated != segment.text_src
            for segment in segments
        ):
            raise ValueError("Khong co ban dich phu de de burn.")

    import cv2

    capture = cv2.VideoCapture(str(source_video))
    if not capture.isOpened():
        raise ValueError("Khong mo duoc video goc de rerun mask.")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    capture.release()
    try:
        content_rect: tuple[int, int, int, int] | None = detect_content_rect(source_video)
    except SubtitleError:
        content_rect = None
    margin_v, placement = resolve_subtitle_margin_v(
        cfg, width, height, content_rect, has_mask=True
    )
    ass_path = build_ass_file(
        segments,
        directory / f"subs.{cfg.target_language}.ass",
        cfg,
        play_res=(width, height),
        margin_v=margin_v,
    )
    edited_path = directory / "edited.mp4"
    backup_path = directory / "edited_old_mask.mp4"
    if edited_path.is_file() and not backup_path.is_file():
        shutil.copy2(edited_path, backup_path)
    burned_tmp = directory / "edited_rerun_burn.mp4"
    final_tmp = directory / "edited_rerun_final.mp4"
    result_info: dict[str, Any] = {}
    try:
        mask_original_subtitle_and_burn(
            source_video,
            burned_tmp,
            ass_path,
            cfg,
            ffmpeg_path=config.editor.ffmpeg_path,
            crf=config.editor.crf,
            preset=config.editor.preset,
            segments=segments,
            content_rect=content_rect,
            logger=log,
        )
        final_video = burned_tmp
        if backup_path.is_file() and not reextract:
            if _mux_audio(burned_tmp, backup_path, final_tmp, config.editor.ffmpeg_path):
                final_video = final_tmp
        verification: dict[str, Any] = {}
        if cfg.verify_after_burn:
            try:
                verification = verify_burned_subtitles(
                    final_video, segments, cfg, content_rect=content_rect, logger=log
                )
            except Exception as exc:
                verification = {"ok": True, "skipped": True, "reason": str(exc)[:200]}
        os.replace(final_video, edited_path)
        metadata = _load_json(directory / "youtube_metadata.json")
        info = metadata.get("subtitles") if isinstance(metadata.get("subtitles"), dict) else {}
        info.update(
            {
                "mode": "hardsub_ocr",
                "source_language": "zh",
                "target_language": cfg.target_language,
                "segments_count": len(segments),
                "mask_mode": cfg.mask_mode if cfg.mask_original else "none",
                "ocr_mode": cfg.ocr_mode,
                "mask_feather_px": cfg.mask_feather_px,
                "mask_blur_sigma": cfg.mask_blur_sigma,
                "content_rect": list(content_rect) if content_rect else None,
                "subtitle_placement": placement,
                "subtitle_margin_v": margin_v,
                "source": "ocr",
                "source_srt": "subs.zh.srt",
                "srt": f"subs.{cfg.target_language}.srt",
                "ass": ass_path.name,
                "segments_json": "segments.json",
                "ocr_debug": "ocr_debug.json" if reextract else info.get("ocr_debug", "ocr_debug.json"),
                "burned_path": edited_path.name,
                "post_burn_check": verification,
                "segments_with_bbox": sum(1 for seg in segments if seg.bbox),
            }
        )
        metadata["subtitles"] = info
        metadata["mask_fix"] = {
            "fixed": True,
            "fixed_at": iso(),
            "note": f"Rerun mask mode={cfg.mask_mode}",
            "backup": backup_path.name,
            "content_rect": list(content_rect) if content_rect else None,
            "subtitle_placement": placement,
            "subtitle_margin_v": margin_v,
            "post_burn_check_ok": bool(verification.get("ok", True)),
            "source_video": source_video.name,
        }
        (directory / "youtube_metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        try:
            with StateDB(config.state.db_path) as state:
                row = state.get(f"{source}:{video_id}") or state.get(
                    f"douyin:{video_id}"
                )
                if row is not None:
                    state_meta = dict(row.get("meta") or {})
                    state_meta["subtitles"] = info
                    state.update(row["video_key"], meta=state_meta)
        except Exception as exc:
            log.warning("Khong cap nhat duoc metadata DB cho %s: %s", video_id, exc)
        for candidate in ("thumbnail.jpg",):
            try:
                (directory / candidate).unlink(missing_ok=True)
            except OSError:
                pass
        ensure_thumbnail(directory, edited_path, config.editor.ffmpeg_path)
        result_info = {
            "ok": True,
            "video_id": video_id,
            "mask_mode": cfg.mask_mode if cfg.mask_original else "none",
            "ocr_mode": cfg.ocr_mode,
            "segments_count": len(segments),
            "backup": backup_path.name if backup_path.is_file() else "",
            "source_video": source_video.name,
            "post_burn_check": verification,
        }
    finally:
        for leftover in (burned_tmp, final_tmp):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass
    return result_info


WATERMARK_ASSETS_DIR = PROJECT_ROOT / "assets"
_WATERMARK_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".svg"}


def _watermark_relative_path(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)


def _watermark_dict(config: Config) -> dict[str, Any]:
    wm = config.watermark
    assets: list[dict[str, str]] = []
    if WATERMARK_ASSETS_DIR.is_dir():
        for item in sorted(WATERMARK_ASSETS_DIR.iterdir()):
            if item.is_file() and item.suffix.lower() in _WATERMARK_IMAGE_SUFFIXES:
                assets.append({
                    "name": item.name,
                    "path": f"assets/{item.name}",
                    "url": f"/api/watermark/asset/{item.name}",
                })
    return {
        "enabled": bool(wm.enabled),
        "type": wm.type,
        "image_path": _watermark_relative_path(wm.image_path),
        "position": wm.position,
        "opacity": float(wm.opacity),
        "scale": float(wm.scale),
        "margin_percent": float(wm.margin_percent),
        "start_seconds": float(wm.start_seconds),
        "end_seconds": wm.end_seconds,
        "text": wm.text,
        "font_path": _watermark_relative_path(wm.font_path) if wm.font_path else "",
        "text_color": wm.text_color,
        "crf": int(wm.crf),
        "preset": wm.preset,
        "positions": list(WATERMARK_POSITIONS),
        "assets": assets,
    }


def _watermark_config_from_payload(payload: dict[str, Any], existing: WatermarkConfig) -> WatermarkConfig:
    def pick(name: str, default: Any) -> Any:
        return payload.get(name, default)

    end_raw = pick("end_seconds", existing.end_seconds)
    end_seconds: float | None
    if end_raw in (None, ""):
        end_seconds = None
    else:
        try:
            end_seconds = float(end_raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError("watermark.end_seconds phai la so hoac null.") from exc
    try:
        cfg = WatermarkConfig(
            enabled=bool(pick("enabled", existing.enabled)),
            type=str(pick("type", existing.type) or existing.type).lower().strip(),
            image_path=resolve_path(pick("image_path", _watermark_relative_path(existing.image_path)) or None),
            position=str(pick("position", existing.position) or existing.position).lower().strip(),
            opacity=float(pick("opacity", existing.opacity)),
            scale=float(pick("scale", existing.scale)),
            margin_percent=float(pick("margin_percent", existing.margin_percent)),
            start_seconds=float(pick("start_seconds", existing.start_seconds)),
            end_seconds=end_seconds,
            text=str(pick("text", existing.text) or existing.text),
            font_path=resolve_path(pick("font_path", _watermark_relative_path(existing.font_path) if existing.font_path else None) or None),
            text_color=str(pick("text_color", existing.text_color) or existing.text_color),
            crf=int(pick("crf", existing.crf)),
            preset=str(pick("preset", existing.preset) or existing.preset),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Gia tri watermark khong hop le: {exc}") from exc
    cfg.validate()
    return cfg


def _save_watermark_config_file(path: Path, wm: WatermarkConfig) -> None:
    if not path.is_file():
        raise ConfigError(f"Khong tim thay file config de luu watermark: {path}")
    raw_block = {
        "enabled": bool(wm.enabled),
        "type": wm.type,
        "image_path": _watermark_relative_path(wm.image_path) if wm.image_path else "",
        "position": wm.position,
        "opacity": float(wm.opacity),
        "scale": float(wm.scale),
        "margin_percent": float(wm.margin_percent),
        "start_seconds": float(wm.start_seconds),
        "end_seconds": wm.end_seconds,
        "text": wm.text,
        "font_path": _watermark_relative_path(wm.font_path) if wm.font_path else "",
        "text_color": wm.text_color,
        "crf": int(wm.crf),
        "preset": wm.preset,
    }
    dump = yaml.safe_dump({"watermark": raw_block}, allow_unicode=True, sort_keys=False).splitlines()
    lines = path.read_text(encoding="utf-8").splitlines()
    start_index = next((i for i, line in enumerate(lines) if line.startswith("watermark:")), None)
    if start_index is not None:
        end_index = len(lines)
        for i in range(start_index + 1, len(lines)):
            line = lines[i]
            if line.strip() and not line.startswith((" ", "\t")):
                end_index = i
                break
        lines = lines[:start_index] + dump + [""] + lines[end_index:]
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(dump)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _open_directory(directory: Path) -> None:
    if os.name == "nt":
        os.startfile(str(directory))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(directory)])
    else:
        subprocess.Popen(["xdg-open", str(directory)])


def create_app(
    config: Config,
    logger: logging.Logger,
    *,
    on_shutdown: Callable[[], Any] | None = None,
    on_open_data_folder: Callable[[Path], Any] | None = None,
) -> FastAPI:
    app = FastAPI(title="cn2yt dashboard")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(render_page(config.dashboard.refresh_seconds))

    @app.get("/api/app/info")
    def app_info() -> JSONResponse:
        return JSONResponse(
            {
                "version": __version__,
                "frozen": is_frozen(),
                "app_root": str(PROJECT_ROOT),
                "config_path": str(config.path),
                "log_dir": str(config.app.log_dir),
                "workdir": str(config.app.workdir),
                "library_dir": str(config.app.library_dir),
                "final_dir": str(config.cleanup.keep_final_in),
                "watermark_asset": _watermark_dict(config).get("image_path", ""),
            }
        )

    @app.post("/api/app/open-data-folder")
    def app_open_data_folder() -> JSONResponse:
        directory = Path(PROJECT_ROOT)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            if on_open_data_folder is not None:
                on_open_data_folder(directory)
            else:
                _open_directory(directory)
        except Exception as exc:
            raise HTTPException(500, "Khong mo duoc thu muc du lieu.") from exc
        return JSONResponse({"ok": True, "path": str(directory)})

    @app.post("/api/app/shutdown")
    def app_shutdown() -> JSONResponse:
        if on_shutdown is None:
            raise HTTPException(400, "Tinh nang tat ung dung khong kha dung trong che do nay.")
        try:
            on_shutdown()
        except Exception as exc:
            raise HTTPException(500, "Khong the tat ung dung.") from exc
        logger.info("Nhan yeu cau tat ung dung tu dashboard.")
        return JSONResponse({"ok": True})

    @app.get("/api/watermark")
    def watermark_get() -> JSONResponse:
        return JSONResponse(_watermark_dict(config))

    @app.post("/api/watermark/settings")
    async def watermark_settings(request: Request) -> JSONResponse:
        payload = await _read_optional_json(request)
        try:
            wm = _watermark_config_from_payload(payload, config.watermark)
            _save_watermark_config_file(Path(config.path), wm)
        except ConfigError as exc:
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"Khong luu duoc config watermark: {exc}") from exc
        config.watermark = wm
        if isinstance(config.raw, dict):
            config.raw["watermark"] = payload
        logger.info(
            "Cap nhat watermark: enabled=%s type=%s position=%s opacity=%s scale=%s",
            wm.enabled, wm.type, wm.position, wm.opacity, wm.scale,
        )
        return JSONResponse({"ok": True, "watermark": _watermark_dict(config)})

    @app.post("/api/watermark/upload")
    async def watermark_upload(request: Request) -> JSONResponse:
        payload = await _read_optional_json(request)
        filename = str(payload.get("filename") or "watermark.png").strip()
        encoded = str(payload.get("content_base64") or "")
        if "," in encoded and encoded.split(",", 1)[0].startswith("data:"):
            encoded = encoded.split(",", 1)[1]
        suffix = Path(filename).suffix.lower()
        if suffix not in _WATERMARK_IMAGE_SUFFIXES:
            raise HTTPException(400, "Chi ho tro logo .png/.jpg/.jpeg/.webp/.svg.")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise HTTPException(400, "File logo base64 khong hop le.") from exc
        if not raw or len(raw) > 3 * 1024 * 1024:
            raise HTTPException(400, "File logo rong hoac qua 3MB.")
        if suffix == ".svg":
            if b"<svg" not in raw.lower():
                raise HTTPException(400, "File SVG khong hop le.")
        else:
            try:
                from io import BytesIO
                from PIL import Image
                img = Image.open(BytesIO(raw))
                img.verify()
            except Exception as exc:
                raise HTTPException(400, f"Anh logo khong hop le: {exc}") from exc
        WATERMARK_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(raw).hexdigest()[:12]
        safe_name = f"watermark_{digest}{suffix}"
        target = WATERMARK_ASSETS_DIR / safe_name
        target.write_bytes(raw)
        return JSONResponse({
            "ok": True,
            "name": safe_name,
            "path": f"assets/{safe_name}",
            "url": f"/api/watermark/asset/{safe_name}",
        })

    @app.get("/api/watermark/asset/{filename}")
    def watermark_asset(filename: str) -> Response:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", filename or ""):
            raise HTTPException(400, "Ten asset khong hop le.")
        path = (WATERMARK_ASSETS_DIR / filename).resolve()
        if WATERMARK_ASSETS_DIR.resolve() not in path.parents or not path.is_file():
            raise HTTPException(404, "Khong tim thay asset watermark.")
        suffix = path.suffix.lower()
        if suffix not in _WATERMARK_IMAGE_SUFFIXES:
            raise HTTPException(404, "Khong tim thay asset watermark.")
        media = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}[suffix]
        return FileResponse(
            path,
            media_type=media,
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=3600",
            },
        )

    @app.get("/api/videos")
    def videos(status: str = "all", q: str = "", sort: str = "stt") -> JSONResponse:
        status_value = (status or "all").strip().lower()
        if status_value not in _VALID_STATUS_FILTERS:
            raise HTTPException(400, "Bo loc trang thai khong hop le.")
        sort_value = (sort or "stt").strip().lower()
        if sort_value not in _VALID_SORTS:
            raise HTTPException(400, "Kieu sap xep khong hop le.")
        if len(q or "") > 200:
            raise HTTPException(400, "Tu khoa tim kiem qua dai.")
        all_videos = collect_videos(config)
        return JSONResponse(
            filter_videos(all_videos, status=status_value, q=q, sort=sort_value)
        )

    @app.get("/api/stats")
    def stats() -> JSONResponse:
        payload = video_stats(collect_videos(config))
        cookie_configured = bool(config.douyin_cookie_configured())
        payload["douyin_cookie_configured"] = cookie_configured
        payload["douyin_cookie_source"] = (
            "cookies_file"
            if config.cookie_for("douyin")
            else ("cookies_from_browser" if config.browser_for("douyin") else "none")
        )
        return JSONResponse(payload)

    @app.get("/api/videos/{video_id}")
    def video_detail(video_id: str) -> JSONResponse:
        for item in collect_videos(config):
            if item["video_id"] == video_id:
                return JSONResponse(item)
        raise HTTPException(404, "video not found")

    @app.get("/media/{video_id}/edited.mp4")
    def media(video_id: str) -> FileResponse:
        directory = _find_video_dir(config, video_id)
        if directory is None or not (directory / "edited.mp4").is_file():
            raise HTTPException(404, "video not found")
        return FileResponse(directory / "edited.mp4", media_type="video/mp4")

    @app.get("/media/{video_id}/thumbnail.jpg")
    def thumbnail(video_id: str) -> Response:
        directory = _find_video_dir(config, video_id)
        if directory is None:
            raise HTTPException(404, "video not found")
        video_file = directory / "edited.mp4"
        existing_thumb = any(
            (directory / candidate).is_file()
            for candidate in ("thumbnail.jpg", "thumbnail.png", "cover.jpg", "thumbnail.webp")
        )
        if not video_file.is_file() and not existing_thumb:
            raise HTTPException(404, "video not found")
        path = ensure_thumbnail(directory, video_file, config.editor.ffmpeg_path)
        if path is not None and path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            suffix = path.suffix.lower()
            media_type = "image/jpeg" if suffix in (".jpg", ".jpeg") else f"image/{suffix.lstrip('.')}"
            return FileResponse(path, media_type=media_type)
        return Response(content=PLACEHOLDER_SVG, media_type="image/svg+xml")

    @app.post("/api/parse-input")
    async def parse_input(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            raw = await request.body()
            payload = {"text": raw.decode("utf-8", errors="replace")}
        if not isinstance(payload, dict):
            payload = {"text": str(payload or "")}
        text = payload.get("text")
        if text is None:
            text = payload.get("raw") or payload.get("input") or ""
        text_value = str(text or "")
        if len(text_value) > MAX_PASTE_CHARS:
            raise HTTPException(400, "Noi dung paste qua dai.")
        parsed = parse_video_ids(
            text_value,
            default_platform=str(payload.get("platform") or "douyin").lower(),
        )
        ids, stt_by_id, max_stt = _existing_video_info(config)
        state_rows = _state_rows_by_key(config)
        row_by_id: dict[str, dict[str, Any]] = {}
        for key in sorted(state_rows):
            row = state_rows[key]
            vid = str(row.get("video_id") or "")
            if vid and (vid not in row_by_id or row.get("platform") == "douyin"):
                row_by_id[vid] = row
        next_stt = max_stt + 1
        entries: list[dict[str, Any]] = []
        for entry in parsed.entries:
            item = dict(entry)
            video_id = str(item.get("video_id") or "")
            existing = video_id in ids
            item["already_exists"] = existing
            if existing:
                item["stt_preview"] = stt_by_id.get(video_id, "")
            else:
                item["stt_preview"] = str(next_stt)
                stt_by_id[video_id] = str(next_stt)
                ids.add(video_id)
                next_stt += 1
            row = row_by_id.get(video_id)
            if row is not None:
                info = _reason_for_row(row)
                state_status = str(row.get("status") or "")
                override = bool(row.get("license_override"))
                if state_status == "blocked_license":
                    expected_action = "approve"
                    expected_label = "Video đã bị license gate — cần approve sau khi kiểm tra"
                elif info["can_retry_download"]:
                    expected_action = "retry"
                    expected_label = "Video bị chặn tải/lỗi — cần Thử lại tải hoặc kiểm tra cookie"
                elif state_status in ("ready", "uploaded") or state_status.startswith("ready"):
                    expected_action = "exists"
                    expected_label = f"Đã có trong hệ thống ({state_status})"
                elif state_status in (
                    "discovered",
                    "downloaded",
                    "edited",
                    "processing",
                    "queued",
                    "pending",
                    "new",
                ) or override:
                    expected_action = "run"
                    expected_label = (
                        "Sẽ chạy lại pipeline (đã approve license)"
                        if override
                        else "Sẽ chạy pipeline"
                    )
                else:
                    expected_action = "exists"
                    expected_label = f"Đã có trong hệ thống ({state_status or 'unknown'})"
                item.update(
                    {
                        "state_status": state_status,
                        "license_override": override,
                        "reason_code": info["reason_code"],
                        "reason_message": info["reason_message"],
                        "action_hint": info["action_hint"],
                        "can_approve": info["can_approve"],
                        "can_retry_download": info["can_retry_download"],
                        "needs_approval": info["can_approve"],
                        "expected_action": expected_action,
                        "expected_label": expected_label,
                    }
                )
            else:
                item.update(
                    {
                        "state_status": "",
                        "license_override": False,
                        "reason_code": "",
                        "reason_message": "",
                        "action_hint": "run",
                        "can_approve": False,
                        "can_retry_download": False,
                        "needs_approval": False,
                        "expected_action": "exists" if existing else "run",
                        "expected_label": (
                            "Đã có trong danh sách"
                            if existing
                            else "Sẽ chạy dry-run"
                        ),
                    }
                )
            entries.append(item)
        warnings = list(parsed.warnings)
        existing_count = sum(1 for item in entries if item.get("already_exists"))
        if existing_count:
            warnings.append(f"{existing_count} video da ton tai trong he thong.")
        return JSONResponse(
            {
                "entries": entries,
                "invalid": parsed.invalid,
                "duplicates": parsed.duplicates,
                "warnings": warnings,
                "total": len(entries),
            }
        )

    @app.post("/api/enqueue")
    async def enqueue(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            raw = await request.body()
            payload = {"text": raw.decode("utf-8", errors="replace")}
        if not isinstance(payload, dict):
            payload = {"text": str(payload or "")}
        run_now = bool(payload.get("run", True))
        retry_requested = bool(payload.get("retry", False))
        entries, invalid, duplicates = _entries_from_payload(payload)
        if not entries:
            raise HTTPException(
                400,
                "Khong co video hop le de them vao hang doi."
                + (f" ({len(invalid)} dong khong nhan dien duoc)" if invalid else ""),
            )
        job_items: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for entry in entries:
            platform = str(entry.get("platform") or "douyin").lower()
            url = str(entry.get("normalized_url") or entry.get("url") or "")
            video_id = str(entry.get("video_id") or "")
            if not video_id or not url:
                continue
            key = (platform, video_id)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            job_items.append(
                _new_job_item(
                    video_id,
                    url,
                    platform,
                    str(entry.get("source") or ""),
                    str(entry.get("title_hint") or ""),
                )
            )
        if not job_items:
            raise HTTPException(400, "Khong co video hop le de them vao hang doi.")

        if not run_now:
            added = 0
            new_items: list[dict[str, Any]] = []
            all_items: list[dict[str, Any]] = []
            try:
                with StateDB(config.state.db_path) as state:
                    for item in job_items:
                        candidate = Candidate(
                            platform=item["platform"],
                            video_id=item["video_id"],
                            url=item["url"],
                            title=item.get("title_hint") or "",
                        )
                        existing = state.get(candidate.key)
                        if existing is not None:
                            duplicates += 1
                            info = _reason_for_row(existing)
                            item.update(info)
                            state_status = str(existing.get("status") or "")
                            item["state_status"] = state_status
                            item["license_override"] = bool(existing.get("license_override"))
                            item["needs_approval"] = info["can_approve"]
                            item["status"] = (
                                "blocked_license" if info["can_approve"] else (state_status or "duplicate")
                            )
                            item["error"] = info["reason_message"] or "Video da co trong hang doi/he thong."
                            item["expected_action"] = (
                                "approve" if info["can_approve"] else ("retry" if info["can_retry_download"] else "exists")
                            )
                            item["expected_label"] = (
                                "Video đã bị license gate — cần approve"
                                if info["can_approve"]
                                else (
                                    "Video bị chặn tải — cần Thử lại tải"
                                    if info["can_retry_download"]
                                    else "Đã có trong hệ thống"
                                )
                            )
                            all_items.append(item)
                            continue
                        if state.add_candidate(candidate):
                            added += 1
                            item["state_status"] = "discovered"
                            item["action_hint"] = "run"
                            item["expected_action"] = "run"
                            item["expected_label"] = "Sẽ chạy dry-run"
                            new_items.append(item)
                            all_items.append(item)
            except Exception as exc:
                raise HTTPException(500, "Khong ghi duoc hang doi.") from exc
            needs_approval = sum(1 for item in all_items if item.get("needs_approval"))
            if added == 0:
                if any(
                    item.get("needs_approval") or item.get("can_retry_download")
                    for item in all_items
                ):
                    deferred_items = [
                        item for item in all_items if item not in new_items
                    ]
                    return JSONResponse(
                        {
                            "run_id": None,
                            "status": "needs_approval" if needs_approval else "needs_action",
                            "total": len(all_items),
                            "added": 0,
                            "items": all_items,
                            "invalid": invalid,
                            "duplicates": duplicates,
                            "needs_approval": needs_approval,
                            "deferred": deferred_items,
                        }
                    )
                raise HTTPException(409, "Tat ca video da co trong hang doi/he thong.")
            deferred_items = [item for item in all_items if item not in new_items]
            run_id = uuid.uuid4().hex[:12]
            JOBS[run_id] = {
                "run_id": run_id,
                "status": "added",
                "total": len(new_items),
                "completed": 0,
                "current": "",
                "items": new_items,
                "duplicates": duplicates,
                "invalid": invalid,
                "created_at": iso(),
                "detail": "",
                "added": added,
            }
            return JSONResponse(
                {
                    "run_id": run_id,
                    "status": "added",
                    "total": len(new_items),
                    "added": added,
                    "queued": len(new_items),
                    "items": new_items,
                    "deferred": deferred_items,
                    "needs_approval": needs_approval,
                    "invalid": invalid,
                    "duplicates": duplicates,
                }
            )

        state_rows = _state_rows_by_key(config)
        runnable: list[dict[str, Any]] = []
        deferred: list[dict[str, Any]] = []
        retry_keys: list[str] = []
        for item in job_items:
            key = _video_key(item)
            row = state_rows.get(key)
            if row is None:
                item.update(
                    {
                        "status": "queued",
                        "error": "",
                        "needs_approval": False,
                        "can_approve": False,
                        "can_retry_download": False,
                        "action_hint": "run",
                        "reason_code": "",
                        "reason_message": "",
                        "state_status": "",
                        "expected_action": "run",
                        "expected_label": "Sẽ chạy dry-run",
                    }
                )
                runnable.append(item)
                continue
            info = _reason_for_row(row)
            state_status = str(row.get("status") or "")
            item.update(info)
            item["needs_approval"] = info["can_approve"]
            item["state_status"] = state_status
            item["license_override"] = bool(row.get("license_override"))
            if state_status == STATUS_BLOCKED_LICENSE:
                item["status"] = "blocked_license"
                item["error"] = info["reason_message"] or "Video dang bi license gate chan."
                item["expected_action"] = "approve"
                item["expected_label"] = "Video đã bị license gate — cần approve sau khi kiểm tra"
                deferred.append(item)
                continue
            if (
                state_status in BLOCKED_STATUSES or state_status == STATUS_FAILED
            ) and info["can_retry_download"]:
                if retry_requested:
                    item.update(
                        {
                            "status": "queued",
                            "error": "",
                            "needs_approval": False,
                            "expected_action": "retry",
                            "expected_label": "Thử lại tải",
                            "retried": True,
                        }
                    )
                    runnable.append(item)
                    retry_keys.append(key)
                    continue
                item["status"] = state_status or STATUS_FAILED
                item["error"] = info["reason_message"] or "Video bi chan tai."
                item["expected_action"] = "retry"
                item["expected_label"] = "Cần Thử lại tải hoặc kiểm tra cookie"
                deferred.append(item)
                continue
            if state_status in ("ready", "uploaded") or state_status.startswith("ready"):
                item["status"] = state_status
                item["error"] = ""
                item["action_hint"] = ""
                item["expected_action"] = "exists"
                item["expected_label"] = f"Đã có trong hệ thống ({state_status})"
                deferred.append(item)
                continue
            item["status"] = "queued"
            item["error"] = ""
            item["expected_action"] = "run"
            item["expected_label"] = (
                "Sẽ chạy lại pipeline (đã approve license)"
                if item.get("license_override")
                else "Sẽ chạy pipeline"
            )
            runnable.append(item)

        if not runnable:
            needs_approval = sum(1 for item in deferred if item.get("needs_approval"))
            needs_action = any(item.get("can_retry_download") for item in deferred)
            if needs_approval:
                response_status = "needs_approval"
            elif needs_action:
                response_status = "needs_action"
            elif deferred and all(item.get("expected_action") == "exists" for item in deferred):
                response_status = "exists"
            else:
                response_status = "needs_action"
            return JSONResponse(
                {
                    "run_id": None,
                    "status": response_status,
                    "total": len(job_items),
                    "queued": 0,
                    "items": job_items,
                    "deferred": deferred,
                    "needs_approval": needs_approval,
                    "invalid": invalid,
                    "duplicates": duplicates,
                }
            )

        def _reset_retry_keys(claimed: list[dict[str, Any]]) -> None:
            claimed_keys = {_video_key(entry) for entry in claimed}
            keys = [key for key in retry_keys if key in claimed_keys]
            if not keys:
                return
            with StateDB(config.state.db_path) as state:
                for key in keys:
                    state.reset(key)
                    state.audit(key, "retry_download", "via enqueue retry=true")

        run_id, queued_items, dup_total = _start_background_job(
            config,
            logger,
            runnable,
            duplicates=duplicates,
            invalid=invalid,
            on_claimed=_reset_retry_keys,
        )
        needs_approval = sum(1 for item in job_items if item.get("needs_approval"))
        return JSONResponse(
            {
                "run_id": run_id,
                "status": "queued",
                "total": len(job_items),
                "queued": len(queued_items),
                "items": job_items,
                "deferred": deferred,
                "needs_approval": needs_approval,
                "invalid": invalid,
                "duplicates": dup_total,
            }
        )

    @app.post("/api/videos/{video_id}/approve")
    async def approve_video(video_id: str, request: Request) -> JSONResponse:
        payload = await _read_optional_json(request)
        if payload.get("confirm") is not True:
            raise HTTPException(
                400,
                "Can gui confirm=true de xac nhan quyen su dung/tai ban truoc khi approve.",
            )
        key, row = _find_state_row(config, video_id)
        if row is None or key is None:
            raise HTTPException(404, "video not found")
        current_status = str(row.get("status") or "")
        if current_status != STATUS_BLOCKED_LICENSE:
            raise HTTPException(
                409,
                f"Chi approve video dang blocked_license (hien tai: {current_status or 'unknown'}).",
            )
        run_after = bool(payload.get("run_after", False))
        note = str(payload.get("note") or "").strip()[:500]
        if run_after:
            with _ACTIVE_LOCK:
                if _ACTIVE_JOB_ID is not None:
                    raise HTTPException(
                        409,
                        "Dang co batch job khac chay. Vui long cho job do hoan tat.",
                    )
        with StateDB(config.state.db_path) as state:
            if not state.approve(key, note=note):
                raise HTTPException(404, "video not found")
            updated = state.get(key) or {}
        result: dict[str, Any] = {
            "id": video_id,
            "video_id": video_id,
            "approved": True,
            "license_override": True,
            "state_status": str(updated.get("status") or ""),
            "run_id": None,
            "status": "ready",
            "items": [],
        }
        url = str(row.get("source_url") or f"https://www.douyin.com/video/{video_id}")
        platform = str(row.get("platform") or "douyin")
        title = str(row.get("title") or "")
        if run_after:
            item = _new_job_item(video_id, url, platform, "approve", title)
            item.update(
                {
                    "state_status": str(updated.get("status") or "discovered"),
                    "license_override": True,
                    "action_hint": "run",
                    "expected_action": "run",
                    "expected_label": "Sẽ chạy lại pipeline (đã approve license)",
                }
            )
            run_id, queued_items, _ = _start_background_job(
                config, logger, [item]
            )
            result.update(
                {
                    "status": "queued",
                    "run_id": run_id,
                    "total": len(queued_items),
                    "items": [dict(entry) for entry in queued_items],
                }
            )
        else:
            item = _new_job_item(video_id, url, platform, "approve", title)
            item.update(
                {
                    "status": str(updated.get("status") or "discovered"),
                    "state_status": str(updated.get("status") or "discovered"),
                    "license_override": True,
                    "action_hint": "run",
                    "expected_action": "run",
                    "expected_label": "Sẵn sàng chạy batch",
                }
            )
            result["items"] = [dict(item)]
            result["total"] = 1
        return JSONResponse(result)

    @app.post("/api/videos/approve-all")
    async def approve_all_videos(request: Request) -> JSONResponse:
        payload = await _read_optional_json(request)
        if payload.get("confirm") is not True:
            raise HTTPException(
                400,
                "Can gui confirm=true de xac nhan quyen su dung/tai ban truoc khi approve.",
            )
        note = str(
            payload.get("note")
            or "user requested completion; rights confirmed by user"
        ).strip()[:500]
        run_after = bool(payload.get("run_after", False))
        requested_ids = payload.get("ids")
        ids_filter: set[str] | None = None
        if isinstance(requested_ids, list):
            ids_filter = {str(item).strip() for item in requested_ids if str(item).strip()}
        elif requested_ids is not None:
            raise HTTPException(400, "ids phai la mang JSON.")
        if run_after:
            with _ACTIVE_LOCK:
                if _ACTIVE_JOB_ID is not None:
                    raise HTTPException(
                        409,
                        "Dang co batch job khac chay. Vui long cho job do hoan tat.",
                    )
        legal_warning = (
            "CANH BAO PHAP LY: user xac nhan da tu xac minh quyen su dung/tai ban "
            "cho cac video duoc approve hang loat."
        )
        logger.warning(legal_warning)
        approved_rows: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        with StateDB(config.state.db_path) as state:
            rows = state.all_videos()
            for row in rows:
                if str(row.get("status") or "") != STATUS_BLOCKED_LICENSE:
                    continue
                vid = str(row.get("video_id") or "")
                if vid in DEMO_EXCLUDED_IDS:
                    continue
                if ids_filter is not None and vid not in ids_filter:
                    continue
                key = str(row.get("video_key") or "")
                if not state.approve(key, note=note):
                    continue
                approved_rows.append(row)
                item = _new_job_item(
                    vid,
                    str(row.get("source_url") or f"https://www.douyin.com/video/{vid}"),
                    str(row.get("platform") or "douyin"),
                    "approve-all",
                    str(row.get("title") or ""),
                )
                item.update(
                    {
                        "status": "queued" if run_after else "discovered",
                        "state_status": "discovered",
                        "license_override": True,
                        "action_hint": "run",
                        "expected_action": "run",
                        "expected_label": "Sẽ chạy lại pipeline (đã approve license)",
                    }
                )
                items.append(item)
        if not approved_rows:
            raise HTTPException(404, "Khong co video blocked_license phu hop de approve.")
        result: dict[str, Any] = {
            "approved": len(approved_rows),
            "ids": [str(row.get("video_id") or "") for row in approved_rows],
            "note": note,
            "run_id": None,
            "status": "ready",
            "items": [dict(item) for item in items],
            "license_override": True,
        }
        if run_after:
            run_id, queued_items, _ = _start_background_job(config, logger, items)
            result.update(
                {
                    "status": "queued",
                    "run_id": run_id,
                    "items": [dict(item) for item in queued_items],
                }
            )
        return JSONResponse(result)

    @app.post("/api/videos/{video_id}/retry")
    async def retry_video(video_id: str, request: Request) -> JSONResponse:
        payload = await _read_optional_json(request)
        force = bool(payload.get("force", True))
        key, row = _find_state_row(config, video_id)
        if row is None or key is None:
            raise HTTPException(404, "video not found")
        current_status = str(row.get("status") or "")
        if current_status == STATUS_BLOCKED_LICENSE:
            raise HTTPException(
                409,
                "Video dang blocked_license; hay dung Approve & Chạy tiếp (/approve).",
            )
        if current_status not in BLOCKED_STATUSES and current_status != STATUS_FAILED:
            raise HTTPException(
                409,
                f"Chi retry video bi chan tai hoac failed (hien tai: {current_status or 'unknown'}).",
            )
        next_retry = str(row.get("next_retry_at") or "")
        if not force and next_retry and next_retry > iso(utc_now()):
            raise HTTPException(
                409,
                f"Video dang cho backoff den {next_retry}; gui force=true de thu lai ngay.",
            )
        with _ACTIVE_LOCK:
            if _ACTIVE_JOB_ID is not None:
                raise HTTPException(
                    409,
                    "Dang co batch job khac chay. Vui long cho job do hoan tat.",
                )
        with StateDB(config.state.db_path) as state:
            state.reset(key)
            state.audit(key, "retry_download", "manual retry via dashboard")
            updated = state.get(key) or {}
        url = str(row.get("source_url") or f"https://www.douyin.com/video/{video_id}")
        platform = str(row.get("platform") or "douyin")
        title = str(row.get("title") or "")
        item = _new_job_item(video_id, url, platform, "retry", title)
        item.update(
            {
                "state_status": str(updated.get("status") or "discovered"),
                "license_override": bool(row.get("license_override")),
                "action_hint": "run",
                "expected_action": "retry",
                "expected_label": "Thử lại tải",
            }
        )
        run_id, queued_items, _ = _start_background_job(config, logger, [item])
        return JSONResponse(
            {
                "id": video_id,
                "video_id": video_id,
                "status": "queued",
                "reset": True,
                "state_status": str(updated.get("status") or "discovered"),
                "run_id": run_id,
                "total": len(queued_items),
                "items": [dict(entry) for entry in queued_items],
            }
        )

    @app.post("/api/run")
    async def run(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(400, "JSON khong hop le.") from exc
        if not isinstance(payload, dict):
            raise HTTPException(400, "Payload phai la object JSON.")
        urls = payload.get("urls")
        if urls is not None and not isinstance(urls, list):
            raise HTTPException(400, "'urls' phai la mang.")
        run_id = uuid.uuid4().hex[:12]
        JOBS[run_id] = {
            "run_id": run_id,
            "status": "queued",
            "detail": "",
            "total": 0,
            "completed": 0,
            "current": "",
            "items": [],
            "created_at": iso(),
        }

        def worker() -> None:
            job = JOBS[run_id]
            job["status"] = "running"
            pipeline: Pipeline | None = None
            try:
                pipeline = Pipeline(config, logger, dry_run=None)
                if payload.get("url") or payload.get("text") or payload.get("video_ids"):
                    entries, _, _ = _entries_from_payload(payload)
                    for entry in entries[:1]:
                        platform = str(entry.get("platform") or "douyin")
                        job["total"] = 1
                        job["items"] = [
                            {
                                "video_id": entry.get("video_id", ""),
                                "url": entry.get("normalized_url", ""),
                                "platform": platform,
                                "status": "processing",
                                "error": "",
                            }
                        ]
                        job["current"] = str(entry.get("video_id") or "")
                        stats = pipeline.run_url(
                            str(entry.get("normalized_url") or entry.get("raw") or ""),
                            platform,
                        )
                        job["items"][0]["status"] = "ready"
                        job["completed"] = 1
                        job["current"] = ""
                else:
                    if payload.get("urls_file"):
                        urls_file = Path(str(payload["urls_file"]))
                    else:
                        urls = payload.get("urls") or []
                        urls_file = (
                            config.state.db_path.parent
                            / "dashboard_urls"
                            / f"{run_id}.txt"
                        )
                        urls_file.parent.mkdir(parents=True, exist_ok=True)
                        urls_file.write_text(
                            "\n".join(str(url) for url in urls), encoding="utf-8"
                        )
                    stats = pipeline.run_batch(urls_file, None)
                    job["total"] = int(getattr(stats, "total", 0))
                    job["completed"] = int(getattr(stats, "processed", 0))
                job.update(status="done", detail=stats.as_dict())
            except Exception as exc:
                job.update(status="failed", detail=str(exc)[:500])
            finally:
                job["current"] = ""
                job["finished_at"] = iso()
                if pipeline is not None:
                    try:
                        pipeline.close()
                    except Exception:
                        pass

        threading.Thread(target=worker, daemon=True).start()
        return JSONResponse({"run_id": run_id})

    @app.post("/api/videos/{video_id}/rerun-mask")
    def rerun_mask(video_id: str, reextract: bool = False) -> JSONResponse:
        lock_key = f"rerun:{video_id}"
        with _ACTIVE_LOCK:
            if lock_key in _ACTIVE_VIDEO_KEYS or any(
                key.rsplit(":", 1)[-1] == video_id for key in _ACTIVE_VIDEO_KEYS
            ):
                raise HTTPException(409, "Video dang duoc xu ly.")
            _ACTIVE_VIDEO_KEYS.add(lock_key)
        try:
            try:
                result = rerun_mask_for_video(
                    config, logger, video_id, reextract=reextract
                )
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc
            except RerunSourceMissingError as exc:
                raise HTTPException(400, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(500, str(exc)[:400]) from exc
        finally:
            with _ACTIVE_LOCK:
                _ACTIVE_VIDEO_KEYS.discard(lock_key)
        return JSONResponse(result)

    @app.post("/api/videos/{video_id}/open-folder")
    def open_folder(video_id: str) -> JSONResponse:
        directory = _find_video_dir(config, video_id)
        if directory is None:
            raise HTTPException(404, "video not found")
        try:
            _open_directory(directory)
        except Exception as exc:
            raise HTTPException(500, "Khong mo duoc folder.") from exc
        return JSONResponse({"ok": True})

    @app.get("/api/status/{run_id}")
    def status(run_id: str) -> JSONResponse:
        if run_id not in JOBS:
            raise HTTPException(404, "run not found")
        job = JOBS[run_id]
        total = int(job.get("total") or 0)
        completed = int(job.get("completed") or 0)
        payload = dict(job)
        payload["progress"] = round(completed / total, 4) if total > 0 else 0.0
        return JSONResponse(payload)

    return app


def run_dashboard(
    config: Config,
    logger: logging.Logger,
    *,
    port: int | None = None,
    host: str | None = None,
    open_browser: bool = True,
) -> None:
    import uvicorn

    actual_host = host or config.dashboard.host
    actual_port = port or config.dashboard.port
    server_holder: dict[str, Any] = {}

    def request_shutdown() -> None:
        server = server_holder.get("server")
        if server is not None:
            server.should_exit = True

    app = create_app(config, logger, on_shutdown=request_shutdown)
    server = uvicorn.Server(
        uvicorn.Config(app, host=actual_host, port=actual_port, log_level="info")
    )
    server_holder["server"] = server
    if open_browser:
        browser_host = "127.0.0.1" if actual_host in ("0.0.0.0", "::") else actual_host
        threading.Timer(
            1.0,
            lambda: webbrowser.open(f"http://{browser_host}:{actual_port}"),
        ).start()
    server.run()
