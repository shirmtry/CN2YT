from __future__ import annotations

import json
import logging
import re
import socket
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..config import Config
from ..models import (
    STATUS_BLOCKED_AGE_RESTRICTED,
    STATUS_BLOCKED_BOT_CHECK,
    STATUS_BLOCKED_DRM_OR_PAID,
    STATUS_BLOCKED_LOGIN_REQUIRED,
    STATUS_BLOCKED_PRIVATE_VIDEO,
    STATUS_BLOCKED_UNAVAILABLE,
)
from ..utils import derive_video_id, detect_platform, parse_duration, strip_html, to_int
from ..ytdlp import YtDlpError, find_ytdlp, run_ytdlp

CATEGORY_NONE = "none"
CATEGORY_BOT_CHECK = "bot_check"
CATEGORY_LOGIN_REQUIRED = "login_required"
CATEGORY_PRIVATE_VIDEO = "private_video"
CATEGORY_AGE_RESTRICTED = "age_restricted"
CATEGORY_UNAVAILABLE = "unavailable"
CATEGORY_DRM_OR_PAID = "drm_or_paid"
CATEGORY_NETWORK_ERROR = "network_error"
CATEGORY_UNKNOWN = "unknown"

ALL_CATEGORIES = (
    CATEGORY_NONE,
    CATEGORY_BOT_CHECK,
    CATEGORY_LOGIN_REQUIRED,
    CATEGORY_PRIVATE_VIDEO,
    CATEGORY_AGE_RESTRICTED,
    CATEGORY_UNAVAILABLE,
    CATEGORY_DRM_OR_PAID,
    CATEGORY_NETWORK_ERROR,
    CATEGORY_UNKNOWN,
)

STATUS_BY_CATEGORY = {
    CATEGORY_BOT_CHECK: STATUS_BLOCKED_BOT_CHECK,
    CATEGORY_LOGIN_REQUIRED: STATUS_BLOCKED_LOGIN_REQUIRED,
    CATEGORY_PRIVATE_VIDEO: STATUS_BLOCKED_PRIVATE_VIDEO,
    CATEGORY_AGE_RESTRICTED: STATUS_BLOCKED_AGE_RESTRICTED,
    CATEGORY_DRM_OR_PAID: STATUS_BLOCKED_DRM_OR_PAID,
    CATEGORY_UNAVAILABLE: STATUS_BLOCKED_UNAVAILABLE,
}

HINTS = {
    CATEGORY_BOT_CHECK: (
        "YouTube dang chan IP/bot check. Cap nhat yt-dlp, xuat cookies.txt tu trinh duyet da dang nhap "
        "va dat youtube.cookies_file, hoac cai PO token provider (bgutil-ytdlp-pot-provider). "
        "Khong retry vo han."
    ),
    CATEGORY_LOGIN_REQUIRED: (
        "Video yeu cau dang nhap. Chi cau hinh cookies hop le neu ban co quyen truy cap; khong bypass."
    ),
    CATEGORY_PRIVATE_VIDEO: (
        "Video private. Chi xu ly khi ban so huu hoac duoc chu kenh cho phep; khong bypass."
    ),
    CATEGORY_AGE_RESTRICTED: (
        "Video gioi han do tuoi. Khong bypass age gate; bo qua hoac chi xu ly khi co quyen hop le."
    ),
    CATEGORY_DRM_OR_PAID: (
        "Video DRM/tra phi/members-only. Pipeline khong ho tro va khong co gang bypass."
    ),
    CATEGORY_UNAVAILABLE: "Video khong kha dung (da xoa, chan vung, livestream...). Bo qua.",
    CATEGORY_NETWORK_ERROR: "Loi mang tam thoi. Co the thu lai sau (so lan retry co gioi han).",
    CATEGORY_UNKNOWN: "Khong phan loai duoc loi. Xem extractor_error de chan doan.",
}

_POT_ALIASES = {
    "bgutil",
    "bgutil-http",
    "bgutil_ytdlp_pot_provider",
    "bgutil-ytdlp-pot-provider",
    "youtubepot-bgutilhttp",
}

_SECRET_HEADER = re.compile(
    r"(?i)\b(cookie|set-cookie|authorization)\s*:\s*[^\n\r]+"
)
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"id[_-]?token|po[_-]?token|visitor[_-]?data|session[_-]?id)\b\s*[:=]\s*[^\s,;]+"
)
_SECRET_QUERY = re.compile(
    r"(?i)([?&](?:si|token|sig|signature|key|auth|po_token|expire|expires|session|visitor_data)=)[^&\s]+"
)
_SECRET_FLAG = re.compile(
    r"(?i)(--(?:cookies|username|password|video-password|add-header)\s+)\S+"
)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

_BOT_PHRASES = (
    "not a bot",
    "bot check",
    "bot_check",
    "captcha",
    "confirm you are not a bot",
)
_DRM_PHRASES = (
    "drm",
    "digital rights management",
    "protected by drm",
    "requires payment",
    "purchase",
    "rental",
    "rent this",
    "paid content",
    "paid video",
    "requires a subscription",
    "subscription",
    "members-only",
    "members only",
    "member-only",
    "channel membership",
    "channel's members",
    "members of this channel",
    "join this channel",
    "subscriber-only",
    "subscriber only",
    "premium",
)
_AGE_PHRASES = (
    "confirm your age",
    "age-restricted",
    "age restricted",
    "age gate",
    "age verification",
    "inappropriate for some users",
    "mature content",
)
_PRIVATE_PHRASES = (
    "private video",
    "video is private",
    "this video is private",
)
_LOGIN_PHRASES = (
    "sign in",
    "log in",
    "login required",
    "requires authentication",
    "requires login",
    "registered users",
    "use --cookies",
    "cookies-from-browser",
    "account is required",
)
_UNAVAILABLE_PHRASES = (
    "video unavailable",
    "video is unavailable",
    "this video is not available",
    "this video isn't available",
    "this video isnt available",
    "no longer available",
    "not made this video available",
    "not available in your country",
    "not available in this country",
    "geo-restricted",
    "geo restricted",
    "has been removed",
    "was removed",
    "does not exist",
    "has been deleted",
    "copyright",
    "terminated",
    "blocked it",
)
_NETWORK_PHRASES = (
    "timed out",
    "timeout",
    "connection",
    "connection reset",
    "connection aborted",
    "remote end closed",
    "urlopen error",
    "getaddrinfo",
    "temporary failure",
    "name resolution",
    "network",
    "proxy",
    "ssl",
    "http error 429",
    "http error 500",
    "http error 502",
    "http error 503",
    "http error 504",
    "too many requests",
    "unable to download webpage",
)


def _normalize_text(value: str) -> str:
    return (value or "").replace("\u2019", "'").replace("\u2018", "'").lower()


def redact_secrets(value: str) -> str:
    text = _ANSI.sub("", str(value or ""))
    text = _SECRET_HEADER.sub(lambda m: f"{m.group(1)}=<redacted>", text)
    text = _SECRET_ASSIGNMENT.sub(lambda m: f"{m.group(1)}=<redacted>", text)
    text = _SECRET_QUERY.sub(lambda m: f"{m.group(1)}<redacted>", text)
    text = _SECRET_FLAG.sub(lambda m: f"{m.group(1)}<redacted>", text)
    text = text.strip()
    return text[:1500]


def classify_youtube_error(message: str, info: dict[str, Any] | None = None) -> str:
    if info:
        availability = str(info.get("availability") or "").lower()
        if availability == "private" or info.get("is_private") is True:
            return CATEGORY_PRIVATE_VIDEO
        if to_int(info.get("age_limit")) > 0:
            return CATEGORY_AGE_RESTRICTED
        if availability in ("premium", "subscriber_only", "paid", "rental"):
            return CATEGORY_DRM_OR_PAID
        if availability == "needs_auth":
            return CATEGORY_LOGIN_REQUIRED

    text = _normalize_text(message)
    if not text:
        return CATEGORY_NONE
    if any(phrase in text for phrase in _BOT_PHRASES):
        return CATEGORY_BOT_CHECK
    if any(phrase in text for phrase in _DRM_PHRASES):
        return CATEGORY_DRM_OR_PAID
    if any(phrase in text for phrase in _AGE_PHRASES):
        return CATEGORY_AGE_RESTRICTED
    if any(phrase in text for phrase in _PRIVATE_PHRASES):
        return CATEGORY_PRIVATE_VIDEO
    if any(phrase in text for phrase in _LOGIN_PHRASES):
        return CATEGORY_LOGIN_REQUIRED
    if any(phrase in text for phrase in _UNAVAILABLE_PHRASES):
        return CATEGORY_UNAVAILABLE
    if any(phrase in text for phrase in _NETWORK_PHRASES):
        return CATEGORY_NETWORK_ERROR
    return CATEGORY_UNKNOWN


def status_for_category(category: str) -> str | None:
    return STATUS_BY_CATEGORY.get(category)


def youtube_error_hint(category: str) -> str:
    return HINTS.get(category, "")


def canonical_youtube_url(url: str) -> str:
    video_id = derive_video_id(url, "youtube")
    if video_id and re.fullmatch(r"[0-9A-Za-z_-]{11}", video_id):
        return f"https://www.youtube.com/watch?v={video_id}"
    parsed = urlparse(url)
    if parsed.netloc:
        return f"{parsed.scheme or 'https'}://{parsed.netloc}{parsed.path}"
    return url


def youtube_url_for_log(url: str) -> str:
    if detect_platform(url) == "youtube":
        return canonical_youtube_url(url)
    return url


def youtube_extractor_args(provider: str) -> list[str]:
    spec = (provider or "").strip()
    if not spec:
        return []
    lowered = spec.lower()
    if spec.startswith(("http://", "https://")):
        return ["--extractor-args", f"youtubepot-bgutilhttp:base_url={spec}"]
    if ":" in spec:
        return ["--extractor-args", spec]
    if lowered in _POT_ALIASES:
        return []
    if lowered.startswith("youtubepot-"):
        return ["--extractor-args", f"{spec}:"]
    return []


def youtube_common_args(config: Config | None) -> list[str]:
    if config is None:
        return []
    args: list[str] = []
    cookie = config.youtube_cookie_file()
    if cookie:
        args.extend(["--cookies", str(cookie)])
    elif config.downloader.cookies_from_browser:
        args.extend(["--cookies-from-browser", config.downloader.cookies_from_browser])
    args.extend(youtube_extractor_args(config.youtube.po_token_provider))
    return args


def _base_result(url: str, platform: str = "youtube") -> dict[str, Any]:
    webpage_url = canonical_youtube_url(url) if platform == "youtube" else url
    return {
        "ok": False,
        "platform": platform,
        "id": None,
        "title": "",
        "uploader": "",
        "duration": None,
        "availability": "unknown",
        "is_live": False,
        "requires_login": False,
        "is_private": False,
        "is_age_restricted": False,
        "webpage_url": webpage_url,
        "extractor_error": "",
        "error_category": CATEGORY_NONE,
        "error_hint": "",
        "blocked_status": None,
        "license": "",
        "view_count": 0,
        "thumbnail": "",
    }


def _fail(result: dict[str, Any], category: str, message: str) -> dict[str, Any]:
    safe_message = redact_secrets(message)
    result.update(
        ok=False,
        error_category=category,
        extractor_error=safe_message,
        error_hint=youtube_error_hint(category),
        blocked_status=status_for_category(category),
    )
    if category == CATEGORY_PRIVATE_VIDEO:
        result["is_private"] = True
    if category == CATEGORY_AGE_RESTRICTED:
        result["is_age_restricted"] = True
    if category == CATEGORY_LOGIN_REQUIRED:
        result["requires_login"] = True
    if category != CATEGORY_NONE:
        result["availability"] = category
    return result


def _pick_info(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, list):
        payload = payload[0] if payload else None
    if not isinstance(payload, dict):
        return None
    if payload.get("_type") == "playlist":
        entries = [entry for entry in payload.get("entries") or [] if isinstance(entry, dict)]
        return entries[0] if entries else None
    return payload


def _load_json(stdout: str) -> Any:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except ValueError:
            return None
    return None


def _result_from_info(url: str, info: dict[str, Any], platform: str = "youtube") -> dict[str, Any]:
    result = _base_result(url, platform)
    availability = str(info.get("availability") or "").strip().lower()
    live_status = str(info.get("live_status") or "").lower()
    is_live = info.get("is_live") is True or live_status in ("is_live", "is_upcoming")
    age_limit = to_int(info.get("age_limit"))
    category = classify_youtube_error("", info=info)
    message = ""
    if category == CATEGORY_NONE and is_live:
        category = CATEGORY_UNAVAILABLE
        message = "Video dang/da len lich livestream; pipeline khong tai livestream de tranh treo."

    result.update(
        id=str(info.get("id") or "") or None,
        title=strip_html(info.get("title")),
        uploader=strip_html(info.get("uploader") or info.get("channel")),
        duration=parse_duration(info.get("duration")),
        availability=availability or ("private" if category == CATEGORY_PRIVATE_VIDEO else "public"),
        is_live=is_live,
        is_private=category == CATEGORY_PRIVATE_VIDEO,
        is_age_restricted=category == CATEGORY_AGE_RESTRICTED or age_limit > 0,
        requires_login=category == CATEGORY_LOGIN_REQUIRED or availability == "needs_auth",
        webpage_url=str(info.get("webpage_url") or canonical_youtube_url(url)),
        license=str(info.get("license") or ""),
        view_count=to_int(info.get("view_count")),
        thumbnail=str(info.get("thumbnail") or ""),
    )
    if category == CATEGORY_NONE:
        result["ok"] = True
        result["error_category"] = CATEGORY_NONE
        return result
    return _fail(result, category, message or f"Video khong the xu ly: {category}")


def _probe_args(url: str, config: Config | None, platform: str) -> list[str]:
    ytdlp_path = config.downloader.ytdlp_path if config else ""
    target = canonical_youtube_url(url) if platform == "youtube" else url
    args = [
        *find_ytdlp(ytdlp_path),
        "--dump-single-json",
        "--skip-download",
        "--no-playlist",
        "--no-warnings",
        "--no-progress",
        "--socket-timeout",
        "30",
        "--extractor-retries",
        "0",
    ]
    if config is not None:
        if platform == "youtube":
            args.extend(youtube_common_args(config))
        else:
            cookie = config.cookie_for(platform)
            if cookie:
                args.extend(["--cookies", str(cookie)])
            else:
                browser = config.browser_for(platform)
                if browser:
                    args.extend(["--cookies-from-browser", browser])
    args.append(target)
    return args


def _error_message(proc: Any) -> str:
    stderr = (proc.stderr or "").strip()
    lines = [line for line in stderr.splitlines() if line.strip()]
    error_lines = [line for line in lines if "error" in line.lower()]
    tail = error_lines or lines[-8:]
    return " | ".join(tail)


def _should_retry(category: str, attempt: int, attempts: int, config: Config | None) -> bool:
    if attempt + 1 >= attempts:
        return False
    if category == CATEGORY_NETWORK_ERROR or category == CATEGORY_UNKNOWN:
        return True
    if category == CATEGORY_BOT_CHECK and config is not None and config.youtube.allow_bot_check_retry:
        return True
    return False


def probe_youtube_url(
    url: str,
    config: Config | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    log = (logger or logging.getLogger("cn2yt.discovery.youtube")).getChild("probe")
    result = _base_result(url, "youtube")
    if detect_platform(url) != "youtube":
        return _fail(result, CATEGORY_UNKNOWN, "URL khong phai YouTube hop le.")

    if config is not None:
        if not config.youtube.enabled:
            return _fail(result, CATEGORY_UNKNOWN, "youtube.enabled=false trong config.")
        configured = config.youtube.cookies_file
        if configured is not None and not configured.is_file():
            return _fail(
                result,
                CATEGORY_UNKNOWN,
                f"youtube.cookies_file khong ton tai hoac khong doc duoc: {configured}",
            )

    attempts = 1
    if config is not None:
        attempts += max(0, config.youtube.max_probe_retries)

    last_result = result
    for attempt in range(attempts):
        try:
            proc = run_ytdlp(_probe_args(url, config, "youtube"), timeout=120, logger=log)
        except YtDlpError as exc:
            category = classify_youtube_error(str(exc))
            if category == CATEGORY_NONE:
                category = CATEGORY_NETWORK_ERROR
            last_result = _fail(result, category, str(exc))
        else:
            if proc.returncode == 0:
                payload = _load_json(proc.stdout or "")
                info = _pick_info(payload)
                if info is not None:
                    parsed = _result_from_info(url, info, "youtube")
                    if parsed["ok"] or not _should_retry(parsed["error_category"], attempt, attempts, config):
                        log.info(
                            "Probe YouTube %s: %s",
                            parsed.get("id") or canonical_youtube_url(url),
                            "OK" if parsed["ok"] else parsed["error_category"],
                        )
                        return parsed
                    last_result = parsed
                else:
                    last_result = _fail(result, CATEGORY_UNKNOWN, "yt-dlp khong tra ve metadata JSON.")
            else:
                message = _error_message(proc)
                category = classify_youtube_error(message)
                if category == CATEGORY_NONE:
                    category = CATEGORY_UNKNOWN
                last_result = _fail(result, category, message or f"yt-dlp exit={proc.returncode}")

        if not _should_retry(last_result["error_category"], attempt, attempts, config):
            log.info(
                "Probe YouTube %s: %s",
                canonical_youtube_url(url),
                last_result["error_category"],
            )
            return last_result
        time.sleep(min(4, 2 ** attempt))

    return last_result


def probe_with_ytdlp(
    url: str,
    config: Config | None = None,
    logger: logging.Logger | None = None,
    platform: str | None = None,
) -> dict[str, Any]:
    platform = platform or detect_platform(url)
    log = (logger or logging.getLogger("cn2yt.discovery.youtube")).getChild("probe")
    result = _base_result(url, platform)
    try:
        proc = run_ytdlp(_probe_args(url, config, platform), timeout=120, logger=log)
    except YtDlpError as exc:
        return _fail(result, CATEGORY_NETWORK_ERROR, str(exc))
    if proc.returncode != 0:
        message = _error_message(proc)
        category = classify_youtube_error(message)
        if category == CATEGORY_NONE:
            category = CATEGORY_UNKNOWN
        return _fail(result, category, message or f"yt-dlp exit={proc.returncode}")
    info = _pick_info(_load_json(proc.stdout or ""))
    if info is None:
        return _fail(result, CATEGORY_UNKNOWN, "yt-dlp khong tra ve metadata JSON.")
    parsed = _result_from_info(url, info, platform)
    log.info(
        "Probe %s %s: %s",
        platform,
        parsed.get("id") or url,
        "OK" if parsed["ok"] else parsed["error_category"],
    )
    return parsed


def probe_url(
    url: str,
    config: Config | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    platform = detect_platform(url)
    if platform == "youtube":
        return probe_youtube_url(url, config, logger)
    if platform == "douyin":
        from ..douyin import probe_douyin_url

        return probe_douyin_url(url, config, logger)
    if platform == "unknown":
        return _fail(_base_result(url, "unknown"), CATEGORY_UNKNOWN, "Khong nhan dien duoc nen tang URL.")
    return probe_with_ytdlp(url, config, logger, platform)


# ------------------------------------------------------------------ doctor


def po_token_provider_status(
    provider: str,
    ytdlp_path: str = "",
    logger: logging.Logger | None = None,
) -> tuple[str, str]:
    spec = (provider or "").strip()
    if not spec:
        return "OK", "khong cau hinh (chi can khi bi BOT_CHECK)"

    plugin_key = "bgutil"
    check_server: tuple[str, int] | None = None
    check_script: Path | None = None

    base_url = ""
    match = re.search(r"base_url=([^;]+)", spec)
    if match:
        base_url = match.group(1).strip().strip("'\"")
    elif spec.startswith(("http://", "https://")):
        base_url = spec
    if base_url:
        parsed = urlparse(base_url)
        if not parsed.hostname:
            return "FAIL", f"base_url khong hop le: {base_url}"
        try:
            port = parsed.port or 4416
        except ValueError:
            return "FAIL", f"base_url port khong hop le: {base_url}"
        check_server = (parsed.hostname, port)
        plugin_key = "bgutil"

    script_match = re.search(r"script_path=([^;]+)", spec)
    if script_match:
        check_script = Path(script_match.group(1).strip().strip("'\"")).expanduser()
        plugin_key = "bgutil"

    if check_server is not None:
        try:
            with socket.create_connection(check_server, timeout=3):
                pass
        except OSError as exc:
            return "FAIL", f"khong ket noi duoc PO token server {check_server[0]}:{check_server[1]} ({exc})"

    if check_script is not None and not check_script.is_file():
        return "FAIL", f"khong thay script PO token: {check_script}"

    try:
        command = [*find_ytdlp(ytdlp_path), "--list-extractors"]
        proc = run_ytdlp(command, timeout=90, logger=logger or logging.getLogger("cn2yt.doctor"))
    except YtDlpError as exc:
        return "WARN", f"khong chay duoc yt-dlp --list-extractors: {exc}"
    if proc.returncode != 0:
        return "WARN", "yt-dlp --list-extractors that bai; khong xac minh duoc plugin"
    names = {
        line.strip().split()[0].lower()
        for line in (proc.stdout or "").splitlines()
        if line.strip() and not line.startswith("[")
    }
    if not any(plugin_key in name for name in names):
        return (
            "FAIL",
            "plugin PO token chua duoc cai/dang ky (can bgutil-ytdlp-pot-provider hoac provider tuong ung)",
        )
    if check_server is not None:
        return "OK", f"server {check_server[0]}:{check_server[1]} truy cap duoc, plugin bgutil da dang ky"
    if check_script is not None:
        return "OK", f"script {check_script} ton tai, plugin bgutil da dang ky"
    return "OK", "plugin bgutil da dang ky"
