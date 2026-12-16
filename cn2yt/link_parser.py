from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

from .utils import derive_video_id, detect_platform

_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_MODAL_ID_RE = re.compile(r"(?:[?&]|^)modal_id=(\d{10,25})", re.IGNORECASE)
_DOUYIN_VIDEO_RE = re.compile(r"/(?:video|note)/([0-9A-Za-z_-]+)", re.IGNORECASE)
_SHORT_DOUYIN_RE = re.compile(
    r"(?:https?://)?(?:www\.)?v\.douyin\.com/([A-Za-z0-9_-]+)/?", re.IGNORECASE
)
_IES_SHARE_RE = re.compile(r"/share/video/(\d+)")
_RAW_ID_RE = re.compile(r"(?<![0-9])(\d{15,22})(?![0-9])")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_TRAILING_PUNCTUATION = ").,;]>}\"'`，。；：、）】》"
_SKIP_COMMENT_PREFIXES = ("#", "//")


@dataclass
class ParseResult:
    entries: list[dict[str, Any]] = field(default_factory=list)
    invalid: list[dict[str, Any]] = field(default_factory=list)
    duplicates: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def video_ids(self) -> list[str]:
        return [str(entry.get("video_id") or "") for entry in self.entries]

    def as_dict(self) -> dict[str, Any]:
        return {
            "entries": self.entries,
            "invalid": self.invalid,
            "duplicates": self.duplicates,
            "warnings": self.warnings,
            "video_ids": self.video_ids,
        }


def _clean_url(url: str) -> str:
    value = (url or "").strip()
    while value and value[-1] in _TRAILING_PUNCTUATION:
        value = value[:-1]
    return value


def _douyin_video_url(video_id: str) -> str:
    return f"https://www.douyin.com/video/{video_id}"


def _short_douyin_url(code: str) -> str:
    return f"https://v.douyin.com/{code}/"


def _looks_like_table_row(line: str) -> bool:
    if "\t" in line:
        return True
    if "|" in line:
        return True
    stripped = line.strip()
    if stripped.count(",") >= 2 and not stripped.startswith("http"):
        return True
    return False


def _split_table_fields(line: str) -> list[str]:
    stripped = line.strip()
    if "\t" in stripped:
        return [part.strip() for part in stripped.split("\t")]
    if "|" in stripped:
        return [part.strip() for part in re.split(r"\s*\|\s*", stripped)]
    if stripped.count(",") >= 2 and not stripped.startswith("http"):
        return [part.strip().strip('"') for part in stripped.split(",")]
    return [stripped]


def _table_title_hint(line: str, video_id: str) -> str:
    parts = re.split(r"\t+|\s*\|\s*", line.strip())
    if len(parts) < 2:
        parts = _split_table_fields(line)
    for index, part in enumerate(parts):
        if video_id in part and index + 1 < len(parts):
            candidate = parts[index + 1].strip().strip('"')
            if candidate and video_id not in candidate and not candidate.isdigit():
                return candidate[:200]
    return ""


def _entry(
    raw: str,
    video_id: str,
    normalized_url: str,
    source: str,
    platform: str,
    line_number: int,
    title_hint: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "raw": raw,
        "video_id": video_id,
        "normalized_url": normalized_url,
        "source": source,
        "platform": platform,
        "line_number": line_number,
        "title": title_hint,
    }
    if title_hint:
        payload["title_hint"] = title_hint
    return payload


def _parse_url(
    url: str,
    raw_line: str,
    line_number: int,
    default_platform: str,
) -> dict[str, Any] | None:
    cleaned = _clean_url(url)
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    platform = detect_platform(cleaned)
    query = parse_qs(parsed.query or "")

    if platform == "douyin" and host.endswith("douyin.com"):
        if host in ("v.douyin.com", "www.v.douyin.com"):
            match = _SHORT_DOUYIN_RE.search(cleaned)
            if match:
                code = match.group(1)
                return _entry(
                    raw_line,
                    code,
                    _short_douyin_url(code),
                    "url",
                    "douyin",
                    line_number,
                )
        modal = (query.get("modal_id") or query.get("vid") or [""])[0]
        if modal and modal.isdigit():
            return _entry(
                raw_line,
                modal,
                _douyin_video_url(modal),
                "url",
                "douyin",
                line_number,
            )
        match = _DOUYIN_VIDEO_RE.search(parsed.path or "")
        if match:
            video_id = match.group(1)
            if video_id.isdigit():
                return _entry(
                    raw_line,
                    video_id,
                    _douyin_video_url(video_id),
                    "url",
                    "douyin",
                    line_number,
                )
            return _entry(
                raw_line,
                video_id,
                f"https://www.douyin.com/video/{video_id}",
                "url",
                "douyin",
                line_number,
            )
        if "iesdouyin.com" in host:
            share = _IES_SHARE_RE.search(parsed.path or "")
            if share:
                return _entry(
                    raw_line,
                    share.group(1),
                    _douyin_video_url(share.group(1)),
                    "url",
                    "douyin",
                    line_number,
                )
        if host.endswith("douyin.com") and "iesdouyin.com" not in host:
            # URL Douyin khong co video id (vd trang chu/jingxuan khong modal_id).
            return None

    if platform == "unknown":
        if default_platform and host:
            platform = default_platform
        else:
            return None
    if platform == "douyin":
        # host iesdouyin hoac domain la khac -> thu share video / video path.
        match = _DOUYIN_VIDEO_RE.search(parsed.path or "") or _IES_SHARE_RE.search(
            parsed.path or ""
        )
        if match:
            video_id = match.group(1)
            return _entry(
                raw_line,
                video_id,
                _douyin_video_url(video_id),
                "url",
                "douyin",
                line_number,
            )
        match = _SHORT_DOUYIN_RE.search(cleaned)
        if match:
            code = match.group(1)
            return _entry(
                raw_line,
                code,
                _short_douyin_url(code),
                "url",
                "douyin",
                line_number,
            )
        return None

    video_id = derive_video_id(cleaned, platform)
    if not video_id:
        return None
    return _entry(raw_line, video_id, cleaned, "url", platform, line_number)


def _extract_line(
    raw_line: str,
    line_number: int,
    default_platform: str,
) -> list[dict[str, Any]]:
    line = raw_line.strip().lstrip("\ufeff")
    found: list[dict[str, Any]] = []
    table_row = _looks_like_table_row(line)

    working = line
    for match in _URL_RE.finditer(line):
        url = _clean_url(match.group(0))
        entry = _parse_url(url, raw_line.strip(), line_number, default_platform)
        if entry is not None:
            found.append(entry)
    for match in _URL_RE.finditer(line):
        working = working.replace(match.group(0), " ")

    if not found:
        for match in _MODAL_ID_RE.finditer(working):
            video_id = match.group(1)
            found.append(
                _entry(
                    raw_line.strip(),
                    video_id,
                    _douyin_video_url(video_id),
                    "modal_id",
                    "douyin",
                    line_number,
                )
            )
        if found:
            working = _MODAL_ID_RE.sub(" ", working)

    if not found:
        for match in _SHORT_DOUYIN_RE.finditer(working):
            code = match.group(1)
            found.append(
                _entry(
                    raw_line.strip(),
                    code,
                    _short_douyin_url(code),
                    "url",
                    "douyin",
                    line_number,
                )
            )
        if found:
            working = _SHORT_DOUYIN_RE.sub(" ", working)

    if not found:
        for match in _DOUYIN_VIDEO_RE.finditer(working):
            candidate = match.group(1)
            if not candidate:
                continue
            video_id = candidate
            found.append(
                _entry(
                    raw_line.strip(),
                    video_id,
                    _douyin_video_url(video_id),
                    "url",
                    "douyin",
                    line_number,
                )
            )
        if found:
            working = _DOUYIN_VIDEO_RE.sub(" ", working)

    if not found:
        search_space = working
        if table_row:
            fields = _split_table_fields(line)
            id_fields = [part for part in fields if _RAW_ID_RE.search(part)]
            if id_fields:
                search_space = id_fields[0]
        for match in _RAW_ID_RE.finditer(search_space):
            video_id = match.group(1)
            platform = default_platform or "douyin"
            normalized_url = (
                _douyin_video_url(video_id)
                if platform == "douyin"
                else video_id
            )
            source = "table_row" if table_row else "raw_id"
            title_hint = _table_title_hint(line, video_id) if table_row else ""
            found.append(
                _entry(
                    raw_line.strip(),
                    video_id,
                    normalized_url,
                    source,
                    platform,
                    line_number,
                    title_hint,
                )
            )

    return found


def parse_video_ids(raw_text: str, default_platform: str = "douyin") -> ParseResult:
    """Parse URL / modal_id / raw ID / table row / text thanh video ID.

    Khoan dung: bo qua dong trong va comment, dong khong nhan dien duoc
    duoc dua vao `invalid` (khong crash), dedupe theo (platform, video_id).
    """
    result = ParseResult()
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    seen: set[tuple[str, str]] = set()
    for line_number, raw_line in enumerate(text.split("\n"), start=1):
        stripped = raw_line.strip().lstrip("\ufeff")
        if not stripped:
            continue
        if stripped.startswith(_SKIP_COMMENT_PREFIXES):
            continue
        try:
            entries = _extract_line(raw_line, line_number, default_platform)
        except Exception as exc:  # pragma: no cover - defensive
            result.invalid.append(
                {
                    "raw": raw_line.strip()[:500],
                    "reason": f"loi parse: {exc}",
                    "line_number": line_number,
                }
            )
            continue
        if not entries:
            result.invalid.append(
                {
                    "raw": raw_line.strip()[:500],
                    "reason": "khong nhan dien duoc video id hoac URL",
                    "line_number": line_number,
                }
            )
            continue
        for entry in entries:
            key = (str(entry.get("platform") or ""), str(entry.get("video_id") or ""))
            if not key[1]:
                result.invalid.append(
                    {
                        "raw": raw_line.strip()[:500],
                        "reason": "video id rong",
                        "line_number": line_number,
                    }
                )
                continue
            if key in seen:
                result.duplicates += 1
                continue
            seen.add(key)
            result.entries.append(entry)
    if result.invalid:
        result.warnings.append(f"{len(result.invalid)} dong khong nhan dien duoc se bi bo qua.")
    return result


def is_cjk_text(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))
