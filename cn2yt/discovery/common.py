from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..models import Candidate
from ..utils import derive_video_id, strip_html, to_int


def entry_to_candidate(entry: dict[str, Any], platform: str) -> Candidate | None:
    video_id = str(entry.get("id") or "").strip()
    url = str(
        entry.get("webpage_url")
        or entry.get("original_url")
        or entry.get("url")
        or ""
    ).strip()
    if url and not url.startswith("http"):
        url = ""
    if not video_id and url:
        video_id = derive_video_id(url, platform)
    if not url and video_id:
        if platform == "bilibili" and video_id.startswith("BV"):
            url = f"https://www.bilibili.com/video/{video_id}"
        elif platform == "bilibili" and video_id.startswith("av"):
            url = f"https://www.bilibili.com/video/{video_id}"
        elif platform == "youtube":
            url = f"https://www.youtube.com/watch?v={video_id}"
    if not video_id or not url:
        return None

    timestamp = entry.get("timestamp") or entry.get("release_timestamp")
    published_at: str | None = None
    if timestamp:
        try:
            published_at = datetime.fromtimestamp(int(timestamp), tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        except (TypeError, ValueError, OSError):
            published_at = None

    duration = entry.get("duration")
    try:
        duration_value = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_value = None

    views = to_int(entry.get("view_count"))

    return Candidate(
        platform=platform,
        video_id=video_id,
        url=url,
        title=strip_html(entry.get("title")),
        author=strip_html(entry.get("uploader") or entry.get("channel") or entry.get("creator")),
        author_id=str(entry.get("uploader_id") or entry.get("channel_id") or ""),
        views=views,
        duration=duration_value,
        published_at=published_at,
        raw={"title": entry.get("title"), "timestamp": timestamp},
    )
