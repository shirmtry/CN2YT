from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import CleanupConfig, Config
from .models import Localization, UploadResult
from .library_index import assign_final_dir
from .utils import safe_name

MEDIA_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".flv", ".m4v"}
SUBTITLE_SUFFIXES = {".srt", ".ass", ".ssa", ".vtt"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
TEMP_PATTERNS = (".part", ".ytdl", ".tmp", ".temp", ".download", ".frag", ".partial")
PROTECTED_WORK_JSON = {"youtube_metadata.json", "source_info.json", "upload_result.json"}
DEBUG_JSON_NAMES = {"segments.json", "dubbing_report.json"}

CATEGORY_NAMES = {
    "1": "Film & Animation",
    "2": "Autos & Vehicles",
    "10": "Music",
    "15": "Pets & Animals",
    "17": "Sports",
    "19": "Travel & Events",
    "20": "Gaming",
    "22": "People & Blogs",
    "23": "Comedy",
    "24": "Entertainment",
    "25": "News & Politics",
    "26": "Howto & Style",
    "27": "Education",
    "28": "Science & Technology",
    "29": "Nonprofits & Activism",
}

_HASHTAG_CLEAN = re.compile(r"[^\w\u00C0-\u1EF9\u4e00-\u9fff]+", re.UNICODE)


@dataclass
class CleanupReport:
    source: str
    video_id: str
    freed_bytes: int = 0
    kept_files: list[str] = field(default_factory=list)
    deleted_files: list[str] = field(default_factory=list)
    videos_cleaned: int = 0
    final_dir: str | None = None
    final_video: str | None = None
    final_metadata: str | None = None
    thumbnail_path: str | None = None
    upload_result_path: str | None = None
    deferred: bool = False
    dry_run: bool = False
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "video_id": self.video_id,
            "freed_bytes": self.freed_bytes,
            "kept_files": self.kept_files,
            "deleted_files": self.deleted_files,
            "videos_cleaned": self.videos_cleaned,
            "final_dir": self.final_dir,
            "final_video": self.final_video,
            "final_metadata": self.final_metadata,
            "thumbnail_path": self.thumbnail_path,
            "upload_result_path": self.upload_result_path,
            "deferred": self.deferred,
            "dry_run": self.dry_run,
            "errors": self.errors,
        }


def work_dir_for(source: str, video_id: str, config: CleanupConfig) -> Path:
    return Path(config.work_root) / safe_name(source, 20) / safe_name(video_id, 60)


def final_dir_for(source: str, video_id: str, config: CleanupConfig) -> Path:
    root = Path(config.keep_final_in)
    if getattr(config, "numbered_final", False):
        return assign_final_dir(root, source, video_id)
    return root / safe_name(source, 20) / safe_name(video_id, 60)


def category_name(category_id: str | int) -> str:
    return CATEGORY_NAMES.get(str(category_id), "People & Blogs")


def _normalize_tag(value: str, max_length: int = 30) -> str | None:
    cleaned = _HASHTAG_CLEAN.sub("", str(value or "").strip().lstrip("#")).strip()
    if not cleaned:
        return None
    return cleaned[:max_length]


def _localization_value(localization: Localization | dict[str, Any], key: str, default: Any = "") -> Any:
    if isinstance(localization, dict):
        return localization.get(key, default)
    return getattr(localization, key, default)


def build_youtube_metadata(
    localization: Localization | dict[str, Any],
    config: CleanupConfig | Config,
    source_info: dict[str, Any],
    subtitles: dict[str, Any] | None = None,
    dubbing: dict[str, Any] | None = None,
    watermark: dict[str, Any] | None = None,
) -> dict[str, Any]:
    youtube = getattr(config, "youtube", None)
    category_id = str(
        getattr(config, "category_id", None)
        or (getattr(youtube, "category_id", None) if youtube is not None else None)
        or "22"
    )
    target_language = str(
        getattr(config, "target_language", None)
        or (
            getattr(getattr(config, "localizer", None), "target_language", None)
            if getattr(config, "localizer", None) is not None
            else None
        )
        or "vi"
    )
    title = str(_localization_value(localization, "title") or "")[:100]
    description = str(_localization_value(localization, "description") or "")[:5000]

    tags: list[str] = []
    seen_tags: set[str] = set()
    for raw in _localization_value(localization, "tags", []) or []:
        tag = _normalize_tag(str(raw))
        if not tag or tag.lower() in seen_tags:
            continue
        seen_tags.add(tag.lower())
        tags.append(tag)
        if len(tags) >= 15:
            break

    hashtags: list[str] = []
    seen_hashtags: set[str] = set()
    raw_hashtags = _localization_value(localization, "hashtags", []) or []
    if not raw_hashtags:
        raw_hashtags = tags
    for raw in raw_hashtags:
        tag = _normalize_tag(str(raw))
        if not tag or tag.lower() in seen_hashtags:
            continue
        seen_hashtags.add(tag.lower())
        hashtags.append(f"#{tag}")
        if len(hashtags) >= 15:
            break

    if hashtags:
        missing = [tag for tag in hashtags if tag.lower() not in description.lower()]
        if missing:
            extra = " ".join(missing)
            description = (description.rstrip() + "\n\n" + extra).strip()[:5000]

    provider_used = str(
        _localization_value(localization, "translation_provider") or "unknown"
    )
    translation_status = str(
        _localization_value(localization, "translation_status") or "ok"
    )
    language = str(_localization_value(localization, "language") or target_language)
    warnings = [
        str(item)
        for item in (_localization_value(localization, "translation_warnings", []) or [])
    ]

    payload: dict[str, Any] = {
        "title": title,
        "description": description,
        "tags": tags,
        "hashtags": hashtags,
        "category": category_name(category_id),
        "language": language,
        "translation_provider": provider_used,
        "translation_status": translation_status,
        "translation": {
            "provider_used": provider_used,
            "status": translation_status,
            "target_language": language,
            "warnings": warnings,
        },
        "source_platform": str(source_info.get("platform") or source_info.get("source") or ""),
        "source_url": str(source_info.get("url") or ""),
        "source_id": str(source_info.get("video_id") or ""),
        "source_author": str(source_info.get("author") or source_info.get("uploader") or ""),
    }
    if subtitles is not None:
        payload["subtitles"] = subtitles
    if dubbing is not None:
        payload["dubbing"] = dubbing
    if watermark is not None:
        payload["watermark"] = watermark
    return payload


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _find_edited(workdir: Path, final_dir: Path, edited_path: str | None) -> Path | None:
    if edited_path:
        candidate = Path(edited_path)
        if candidate.is_file():
            return candidate
    candidate = workdir / "edited.mp4"
    if candidate.is_file():
        return candidate
    candidate = final_dir / "edited.mp4"
    if candidate.is_file():
        return candidate
    return None


def _find_thumbnail(workdir: Path, final_dir: Path) -> Path | None:
    for directory in (workdir, final_dir):
        if not directory.is_dir():
            continue
        images = [
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
        ]
        if images:
            return max(images, key=lambda path: path.stat().st_size)
    return None


def _all_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.rglob("*") if path.is_file())


def _is_temp(path: Path) -> bool:
    lowered = path.name.lower()
    return any(pattern in lowered for pattern in TEMP_PATTERNS)


def _is_raw_metadata(path: Path) -> bool:
    name = path.name.lower()
    if name in PROTECTED_WORK_JSON:
        return False
    return name.endswith(".info.json") or name in ("metadata.json", "info.json")


def _debug_destination_name(path: Path) -> str | None:
    name = path.name.lower()
    if name in DEBUG_JSON_NAMES:
        return name
    if name.startswith("subs.") and path.suffix.lower() in SUBTITLE_SUFFIXES:
        return name
    if name == "subs_translated.ass":
        return "subs.vi.ass"
    return None


def _find_debug_files(workdir: Path, final_dir: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if not workdir.is_dir():
        return found
    for path in _all_files(workdir):
        destination = _debug_destination_name(path)
        if not destination:
            continue
        if destination in found and found[destination].name.lower() == destination:
            continue
        found[destination] = path
    return found


def _should_delete(path: Path, config: CleanupConfig) -> bool:
    if _is_temp(path):
        return config.delete_temp_files
    if config.delete_work_dir:
        return True
    suffix = path.suffix.lower()
    if suffix in SUBTITLE_SUFFIXES:
        return config.delete_subtitles
    if _is_raw_metadata(path):
        return config.delete_raw_metadata
    if suffix in IMAGE_SUFFIXES:
        return config.delete_thumbnail_source
    if suffix in MEDIA_SUFFIXES and not path.name.lower().startswith("edited"):
        return config.delete_raw_video
    return False


def _delete_plan(
    workdir: Path,
    config: CleanupConfig,
    retention_days: int,
    edited_source: Path | None,
) -> tuple[list[Path], bool]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days) if retention_days > 0 else None
    planned: list[Path] = []
    deferred = False
    for path in _all_files(workdir):
        if edited_source is not None and path.resolve() == edited_source.resolve():
            continue
        if not _should_delete(path, config):
            continue
        if cutoff is not None:
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            except OSError:
                mtime = datetime.now(timezone.utc)
            if mtime >= cutoff:
                deferred = True
                continue
        planned.append(path)
    return planned, deferred


def _remove_empty_dirs(directory: Path) -> None:
    if not directory.is_dir():
        return
    for path in sorted(directory.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass
    try:
        directory.rmdir()
    except OSError:
        pass


def cleanup_video(
    source: str,
    video_id: str,
    config: CleanupConfig | Config,
    *,
    workdir: Path | None = None,
    final_dir: Path | None = None,
    edited_path: str | None = None,
    metadata: Localization | dict[str, Any] | None = None,
    source_info: dict[str, Any] | None = None,
    upload_result: UploadResult | dict[str, Any] | None = None,
    subtitles: dict[str, Any] | None = None,
    dubbing: dict[str, Any] | None = None,
    watermark: dict[str, Any] | None = None,
    dry_run: bool = False,
    retention_days: int | None = None,
) -> CleanupReport:
    config = config.cleanup if isinstance(config, Config) else config
    report = CleanupReport(source=source, video_id=video_id, dry_run=dry_run)
    workdir = Path(workdir) if workdir is not None else work_dir_for(source, video_id, config)
    final_dir = Path(final_dir) if final_dir is not None else final_dir_for(source, video_id, config)
    report.final_dir = str(final_dir)
    retention = config.retention_days if retention_days is None else max(0, retention_days)

    if source_info is None:
        existing_source_info = _read_json(final_dir / "source_info.json") or _read_json(
            workdir / "source_info.json"
        )
        source_info = existing_source_info or {
            "platform": source,
            "video_id": video_id,
            "url": "",
            "author": "",
        }
    source_info = {
        "platform": source_info.get("platform") or source,
        "video_id": source_info.get("video_id") or video_id,
        "url": source_info.get("url") or "",
        "title": source_info.get("title") or "",
        "author": source_info.get("author") or source_info.get("uploader") or "",
    }

    edited = _find_edited(workdir, final_dir, edited_path)
    thumbnail = _find_thumbnail(workdir, final_dir)
    existing_metadata = _read_json(final_dir / "youtube_metadata.json") or _read_json(
        workdir / "youtube_metadata.json"
    )
    metadata_payload = (
        build_youtube_metadata(metadata, config, source_info, subtitles, dubbing, watermark)
        if metadata is not None
        else existing_metadata
    )

    upload_payload: dict[str, Any] | None = None
    if isinstance(upload_result, UploadResult):
        if not upload_result.dry_run:
            upload_payload = {
                "video_id": upload_result.video_id,
                "url": upload_result.url,
                "uploaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "dry_run": False,
            }
    elif isinstance(upload_result, dict):
        upload_payload = upload_result

    final_video_path = final_dir / "edited.mp4"
    metadata_path = final_dir / "youtube_metadata.json"
    source_info_path = final_dir / "source_info.json"
    upload_path = final_dir / "upload_result.json"

    thumbnail_destination: Path | None = None
    if thumbnail is not None and not config.delete_thumbnail_source:
        if thumbnail.parent.resolve() == final_dir.resolve():
            thumbnail_destination = thumbnail
        else:
            thumbnail_destination = final_dir / f"thumbnail{thumbnail.suffix.lower()}"

    debug_sources = (
        _find_debug_files(workdir, final_dir)
        if getattr(config, "keep_debug_files", True)
        else {}
    )
    debug_destinations = {
        name: final_dir / name for name in debug_sources
    }

    planned_final = [path for path in (final_video_path, metadata_path, source_info_path, upload_path) if path]
    if thumbnail_destination is not None:
        planned_final.append(thumbnail_destination)
    planned_final.extend(debug_destinations.values())

    if edited is None and not final_video_path.is_file():
        has_work_files = bool(_all_files(workdir)) if workdir.exists() else False
        if not has_work_files:
            if not dry_run and workdir.exists():
                _remove_empty_dirs(workdir)
            report.kept_files = [
                str(path)
                for path in (metadata_path, source_info_path, upload_path, thumbnail_destination)
                if path is not None and Path(path).is_file()
            ]
            return report
        report.errors.append("Khong tim thay edited.mp4 de giu lai.")
        report.kept_files = [str(path) for path in planned_final if path.is_file()]
        return report

    if dry_run:
        report.final_video = str(final_video_path if edited is not None or final_video_path.is_file() else "")
        report.final_metadata = str(metadata_path) if metadata_payload is not None else None
        report.thumbnail_path = str(thumbnail_destination) if thumbnail_destination else None
        report.upload_result_path = str(upload_path) if upload_payload else None
        debug_destination_set = set(debug_destinations.values())
        report.kept_files = [
            str(path)
            for path in planned_final
            if path.is_file() or path in debug_destination_set
        ]
        if edited is not None and edited.resolve() != final_video_path.resolve():
            report.kept_files.append(str(final_video_path))
        plan, deferred = _delete_plan(workdir, config, retention, edited)
        report.deleted_files = [str(path) for path in plan]
        report.freed_bytes = sum(path.stat().st_size for path in plan if path.is_file())
        report.deferred = deferred
        report.videos_cleaned = 1 if (plan or edited is not None) else 0
        return report

    if final_dir.resolve() == workdir.resolve() or (final_dir in workdir.parents):
        report.errors.append("final_dir nam trong workdir; dung de tranh mat ket qua.")
        return report

    try:
        final_dir.mkdir(parents=True, exist_ok=True)
        if metadata_payload is not None:
            _write_json(metadata_path, metadata_payload)
            report.final_metadata = str(metadata_path)
        _write_json(source_info_path, source_info)

        for name, source in debug_sources.items():
            destination = debug_destinations[name]
            try:
                if source.resolve() == destination.resolve():
                    continue
                if destination.exists():
                    destination.unlink()
                shutil.copy2(source, destination)
            except OSError as exc:
                report.errors.append(f"Khong giu duoc file debug {name}: {exc}")

        if edited is not None and edited.resolve() != final_video_path.resolve():
            if final_video_path.exists():
                final_video_path.unlink()
            shutil.move(str(edited), str(final_video_path))
        if final_video_path.is_file():
            report.final_video = str(final_video_path)
        else:
            report.errors.append("Khong the di chuyen edited.mp4 vao final.")
            return report

        if thumbnail_destination is not None:
            if thumbnail is not None and thumbnail.resolve() != thumbnail_destination.resolve():
                if thumbnail_destination.exists():
                    thumbnail_destination.unlink()
                shutil.copy2(thumbnail, thumbnail_destination)
            report.thumbnail_path = str(thumbnail_destination)

        if upload_payload is not None:
            _write_json(upload_path, upload_payload)
            report.upload_result_path = str(upload_path)

        report.kept_files = [
            str(path)
            for path in (
                final_video_path,
                metadata_path,
                source_info_path,
                upload_path,
                thumbnail_destination,
                *debug_destinations.values(),
            )
            if path is not None and Path(path).is_file()
        ]
    except OSError as exc:
        report.errors.append(f"Loi ghi final: {exc}")
        return report

    plan, deferred = _delete_plan(workdir, config, retention, None)
    for path in plan:
        try:
            size = path.stat().st_size
            path.unlink()
            report.freed_bytes += size
            report.deleted_files.append(str(path))
        except OSError as exc:
            report.errors.append(f"Khong xoa duoc {path}: {exc}")
    report.deferred = deferred
    if config.delete_work_dir:
        _remove_empty_dirs(workdir)
    report.videos_cleaned = 1 if (report.final_video or report.deleted_files) else 0
    return report


def cleanup_batch(
    batch_report_path: Path,
    config: CleanupConfig | Config,
    *,
    dry_run: bool = False,
    retention_days: int | None = None,
) -> CleanupReport:
    config = config.cleanup if isinstance(config, Config) else config
    report = CleanupReport(source="batch", video_id="", dry_run=dry_run)
    try:
        payload = json.loads(Path(batch_report_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report.errors.append(f"Khong doc duoc batch report: {exc}")
        return report
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        report.errors.append("Batch report khong co mang items.")
        return report
    for item in items:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "")
        video_id = str(item.get("video_id") or "")
        if not source or not video_id:
            continue
        child = cleanup_video(
            source,
            video_id,
            config,
            dry_run=dry_run,
            retention_days=retention_days,
        )
        report.freed_bytes += child.freed_bytes
        report.videos_cleaned += child.videos_cleaned
        report.kept_files.extend(child.kept_files)
        report.deleted_files.extend(child.deleted_files)
        report.errors.extend(child.errors)
        if child.final_video:
            report.final_video = child.final_video
        if child.final_metadata:
            report.final_metadata = child.final_metadata
        report.deferred = report.deferred or child.deferred
    return report
