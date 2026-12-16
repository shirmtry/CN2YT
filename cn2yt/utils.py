from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_AV_RE = re.compile(r"/av(\d+)", re.IGNORECASE)

PLATFORM_HOSTS = {
    "bilibili.com": "bilibili",
    "b23.tv": "bilibili",
    "douyin.com": "douyin",
    "iesdouyin.com": "douyin",
    "kuaishou.com": "kuaishou",
    "gifshow.com": "kuaishou",
    "xiaohongshu.com": "xiaohongshu",
    "xhslink.com": "xiaohongshu",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
}


def strip_html(value: str | None) -> str:
    if not value:
        return ""
    text = _TAG_RE.sub("", str(value))
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def to_int(value: object, default: int = 0) -> int:
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return default


def parse_duration(value: object) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return float(text)
    parts = text.split(":")
    try:
        numbers = [float(p) for p in parts]
    except ValueError:
        return None
    total = 0.0
    for number in numbers:
        total = total * 60 + number
    return total


def safe_name(value: str, max_length: int = 80) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z\u00C0-\u1EF9._-]+", "-", value).strip("-._")
    return (cleaned or "item")[:max_length]


def detect_platform(url: str) -> str:
    host = urlparse(url).hostname or ""
    host = host.lower()
    for suffix, platform in PLATFORM_HOSTS.items():
        if host == suffix or host.endswith("." + suffix):
            return platform
    return "unknown"


def derive_video_id(url: str, platform: str | None = None) -> str:
    platform = platform or detect_platform(url)
    parsed = urlparse(url)
    path = parsed.path or ""
    query = parse_qs(parsed.query or "")

    if platform == "bilibili":
        match = _BV_RE.search(url)
        if match:
            return match.group(1)
        match = _AV_RE.search(path)
        if match:
            return f"av{match.group(1)}"
    if platform == "douyin":
        match = re.search(r"/(?:video|note)/(\d+)", path)
        if match:
            return match.group(1)
        modal = query.get("modal_id") or query.get("vid")
        if modal:
            return str(modal[0])
    if platform == "kuaishou":
        match = re.search(r"/short-video/([0-9A-Za-z_-]+)", path)
        if match:
            return match.group(1)
        match = re.search(r"/photo/([0-9A-Za-z_-]+)", path)
        if match:
            return match.group(1)
    if platform == "xiaohongshu":
        match = re.search(r"/(?:explore|discovery/item)/([0-9A-Za-z]+)", path)
        if match:
            return match.group(1)
    if platform == "youtube":
        if "youtu.be" in (parsed.hostname or ""):
            candidate = path.strip("/").split("/")[0]
            if candidate:
                return candidate
        vid = query.get("v")
        if vid:
            return str(vid[0])

    last_segment = [segment for segment in path.split("/") if segment]
    if last_segment:
        candidate = re.sub(r"[^0-9A-Za-z_-]+", "", last_segment[-1])[:40]
        if candidate:
            return candidate
    return hashlib.md5(url.encode("utf-8")).hexdigest()[:16]


def truncate(value: str, limit: int, suffix: str = "...") -> str:
    value = value or ""
    if len(value) <= limit:
        return value
    if limit <= len(suffix):
        return value[:limit]
    return value[: limit - len(suffix)].rstrip() + suffix


def read_text_file(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")
