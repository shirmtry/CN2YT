from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import Config
from .discovery.youtube import canonical_youtube_url
from .douyin import normalize_douyin_url
from .link_parser import parse_video_ids
from .utils import derive_video_id, detect_platform, read_text_file, safe_name

SOURCE_CHOICES = ("youtube", "bilibili", "douyin", "xiaohongshu", "kuaishou")


class BatchFileError(ValueError):
    pass


@dataclass
class BatchItem:
    url: str
    source: str
    video_id: str
    title_override: str = ""


@dataclass
class BatchResultItem:
    url: str
    source: str
    video_id: str
    status: str
    reason: str = ""
    title_override: str = ""

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "url": self.url,
            "source": self.source,
            "video_id": self.video_id,
            "status": self.status,
            "reason": self.reason,
        }
        if self.title_override:
            payload["title_override"] = self.title_override
        return payload


@dataclass
class BatchReport:
    started_at: str
    finished_at: str = ""
    source: str = ""
    urls_file: str = ""
    total: int = 0
    processed: int = 0
    uploaded: int = 0
    ready: int = 0
    blocked_license: int = 0
    blocked_other: int = 0
    failed: int = 0
    skipped: int = 0
    duplicates: int = 0
    cleanup_freed_bytes: int = 0
    cleanup_videos: int = 0
    items: list[BatchResultItem] = field(default_factory=list)
    report_path: str = ""

    def add(self, item: BatchResultItem) -> None:
        self.items.append(item)

    def as_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "source": self.source,
            "urls_file": self.urls_file,
            "total": self.total,
            "processed": self.processed,
            "uploaded": self.uploaded,
            "ready": self.ready,
            "blocked_license": self.blocked_license,
            "blocked_other": self.blocked_other,
            "failed": self.failed,
            "skipped": self.skipped,
            "duplicates": self.duplicates,
            "cleanup": {
                "freed_bytes": self.cleanup_freed_bytes,
                "videos_cleaned": self.cleanup_videos,
            },
            "items": [item.as_dict() for item in self.items],
        }


def normalize_batch_url(url: str, source: str) -> str:
    parsed = urlparse(url.strip())
    if not parsed.scheme or not parsed.netloc:
        raise BatchFileError(f"URL khong hop le: {url}")
    if source == "youtube":
        return canonical_youtube_url(url)
    path = parsed.path.rstrip("/")
    if source == "douyin":
        return normalize_douyin_url(url)
    if source == "bilibili":
        return f"https://www.bilibili.com{path}" if path else url
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


def _coerce_item(raw: Any, default_source: str | None, index: int) -> tuple[BatchItem, str]:
    if isinstance(raw, str):
        url = raw.strip()
        extra: dict[str, Any] = {}
    elif isinstance(raw, dict):
        url = str(raw.get("url") or raw.get("source_url") or "").strip()
        extra = raw
    else:
        raise BatchFileError(f"Item #{index} phai la URL string hoac object.")
    if not url:
        raise BatchFileError(f"Item #{index} thieu 'url'.")

    detected = detect_platform(url)
    if default_source:
        source = default_source
        if detected not in ("unknown", source):
            raise BatchFileError(
                f"Item #{index}: URL duoc nhan dien la '{detected}', khong khop --source {source}."
            )
    else:
        source = detected
        if source == "unknown":
            raise BatchFileError(
                f"Item #{index}: khong nhan dien duoc nen tang; hay dung --source hoac them 'source'."
            )

    override_source = str(extra.get("source") or "").strip().lower()
    if override_source:
        if source != override_source:
            raise BatchFileError(
                f"Item #{index}: source '{override_source}' khong khop URL '{detected}'."
            )
        source = override_source

    normalized = normalize_batch_url(url, source)
    video_id = str(extra.get("video_id") or "").strip() or derive_video_id(normalized, source)
    title_override = str(extra.get("title_override") or "").strip()
    return BatchItem(normalized, source, video_id, title_override), source


def parse_urls_file(path: Path, default_source: str | None = None) -> tuple[list[BatchItem], int]:
    if not path.is_file():
        raise BatchFileError(f"Khong tim thay urls file: {path}")
    text = read_text_file(path).strip()
    if not text:
        return [], 0

    raw_items: list[Any] = []
    is_json = False
    if path.suffix.lower() == ".json" or text.startswith("[") or text.startswith("{"):
        try:
            payload = json.loads(text)
        except ValueError as exc:
            if path.suffix.lower() == ".json":
                raise BatchFileError(f"JSON khong hop le trong {path}: {exc}") from exc
        else:
            is_json = True
            if isinstance(payload, list):
                raw_items = payload
            elif isinstance(payload, dict) and isinstance(payload.get("urls"), list):
                raw_items = payload["urls"]
            elif isinstance(payload, dict) and isinstance(payload.get("videos"), list):
                raw_items = payload["videos"]
            elif isinstance(payload, dict) and (payload.get("url") or payload.get("source_url")):
                raw_items = [payload]
            else:
                raise BatchFileError("JSON batch phai la array hoac object co 'urls'/'videos'.")

    if not is_json:
        for line_number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("//"):
                continue
            raw_items.append(stripped)

    items: list[BatchItem] = []
    seen: set[tuple[str, str]] = set()
    duplicates = 0
    if not is_json:
        parsed = parse_video_ids(text, default_platform=default_source or "douyin")
        if not parsed.entries:
            if parsed.invalid:
                raise BatchFileError(
                    f"Khong tim thay URL hop le trong {path}: {parsed.invalid[0]['raw'][:120]}"
                )
            return [], 0
        for index, entry in enumerate(parsed.entries, start=1):
            url = str(entry.get("normalized_url") or entry.get("raw") or "").strip()
            if not url:
                raise BatchFileError(f"Item #{index} thieu URL.")
            platform = str(entry.get("platform") or "").strip().lower()
            detected = detect_platform(url)
            if detected != "unknown":
                platform = detected
            if not platform or platform == "unknown":
                platform = default_source or ""
            if not platform:
                raise BatchFileError(
                    f"Item #{index}: khong nhan dien duoc nen tang; hay dung --source hoac them 'source'."
                )
            if default_source and platform != default_source:
                raise BatchFileError(
                    f"Item #{index}: URL duoc nhan dien la '{platform}', khong khop --source {default_source}."
                )
            source = default_source or platform
            normalized = normalize_batch_url(url, source)
            video_id = str(entry.get("video_id") or "").strip() or derive_video_id(
                normalized, source
            )
            if source == "douyin" and video_id.isdigit():
                normalized = normalize_douyin_url(normalized)
            item = BatchItem(normalized, source, video_id, "")
            dedupe_key = (item.source, item.video_id)
            if dedupe_key in seen:
                duplicates += 1
                continue
            seen.add(dedupe_key)
            items.append(item)
        duplicates += parsed.duplicates
        return items, duplicates

    for index, raw in enumerate(raw_items, start=1):
        item, _ = _coerce_item(raw, default_source, index)
        dedupe_key = (item.source, item.video_id)
        if dedupe_key in seen:
            duplicates += 1
            continue
        seen.add(dedupe_key)
        items.append(item)
    return items, duplicates


def batch_report_dir(config: Config) -> Path:
    return config.state.db_path.parent / "batch_reports"


def write_batch_report(report: BatchReport, config: Config) -> Path:
    directory = batch_report_dir(config)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = directory / f"{stamp}.json"
    counter = 1
    while path.exists():
        path = directory / f"{stamp}-{counter}.json"
        counter += 1
    path.write_text(json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    report.report_path = str(path)
    return path


def directory_size(path: Path) -> int:
    if not path.is_dir():
        return 0
    total = 0
    for file in path.rglob("*"):
        if file.is_file():
            try:
                total += file.stat().st_size
            except OSError:
                continue
    return total


def crawl_report_dir(config: Config) -> Path:
    return config.state.db_path.parent / "crawl"


def safe_batch_source(source: str) -> str:
    return safe_name(source or "mixed", 20)
