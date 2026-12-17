from __future__ import annotations

import re
from typing import Any


_REASON_META: dict[str, dict[str, Any]] = {
    "blocked_license": {
        "reason_message": "Chưa approve quyền sử dụng (license gate).",
        "action_hint": "approve",
        "can_approve": True,
        "can_retry_download": False,
    },
    "blocked_datacenter_ip": {
        "reason_message": "Douyin chặn IP datacenter (datacenter_ip_walled). Hãy thử mạng nhà hoặc cookie trình duyệt hợp lệ.",
        "action_hint": "configure_cookie",
        "can_approve": False,
        "can_retry_download": True,
    },
    "blocked_cookies_needed": {
        "reason_message": "Douyin yêu cầu cookie/đăng nhập hợp lệ. Hãy cấu hình douyin.cookies_file (Netscape cookies.txt) hoặc douyin.cookies_from_browser.",
        "action_hint": "configure_cookie",
        "can_approve": False,
        "can_retry_download": True,
    },
    "blocked_cookie_decrypt_failed": {
        "reason_message": "Không giải mã được cookie trình duyệt (DPAPI/App-Bound Encryption). Hãy export cookies.txt và cấu hình douyin.cookies_file.",
        "action_hint": "configure_cookie",
        "can_approve": False,
        "can_retry_download": True,
    },
    "blocked_douyin_not_found": {
        "reason_message": "Không tìm thấy video Douyin (có thể đã xóa hoặc link sai).",
        "action_hint": "check_url",
        "can_approve": False,
        "can_retry_download": True,
    },
    "blocked_douyin_private": {
        "reason_message": "Video Douyin ở chế độ riêng tư hoặc bị hạn chế quyền truy cập.",
        "action_hint": "configure_cookie",
        "can_approve": False,
        "can_retry_download": True,
    },
    "blocked_douyin_rate_limited": {
        "reason_message": "Douyin/YouTube đang giới hạn tần suất truy cập (429/rate limit). Hãy chờ một lúc rồi thử lại.",
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    },
    "blocked_region_restricted": {
        "reason_message": "Video bị giới hạn theo vùng/khu vực.",
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    },
    "blocked_douyin_access_challenge": {
        "reason_message": "Nguồn yêu cầu xác minh truy cập (captcha/security challenge). Không bypass; hãy dùng phiên/mạng hợp lệ.",
        "action_hint": "configure_cookie",
        "can_approve": False,
        "can_retry_download": True,
    },
    "download_timeout": {
        "reason_message": "Tải video quá thời gian cho phép (timeout). Hãy kiểm tra mạng rồi thử lại.",
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    },
    "download_network_error": {
        "reason_message": "Lỗi kết nối mạng khi tải video. Hãy kiểm tra mạng rồi thử lại.",
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    },
    "download_http_error": {
        "reason_message": "Máy chủ nguồn trả về lỗi HTTP khi tải video.",
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    },
    "download_media_url_missing": {
        "reason_message": "Extractor không lấy được URL media khả dụng cho video này.",
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    },
    "download_media_invalid": {
        "reason_message": "File tải về không phải MP4 hợp lệ hoặc bị lỗi/thiếu dữ liệu.",
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    },
    "blocked_douyin_all_strategies_failed": {
        "reason_message": "Tất cả strategy Douyin được phép đều thất bại; xem chi tiết trong Ghi chú/Diagnostics.",
        "action_hint": "configure_cookie",
        "can_approve": False,
        "can_retry_download": True,
    },
    "extractor_bug": {
        "reason_message": "Lỗi phân tích phản hồi từ extractor (response rỗng/sai định dạng).",
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    },
    "failed_dubbing": {
        "reason_message": "Lồng tiếng thất bại — xem chi tiết trong Ghi chú.",
        "action_hint": "rerun",
        "can_approve": False,
        "can_retry_download": False,
    },
    "failed_processing": {
        "reason_message": "Xử lý hậu kỳ thất bại — xem chi tiết trong Ghi chú.",
        "action_hint": "rerun",
        "can_approve": False,
        "can_retry_download": False,
    },
    "failed_watermark": {
        "reason_message": "Render hoặc QA watermark thất bại — video không được chuyển ready.",
        "action_hint": "rerun",
        "can_approve": False,
        "can_retry_download": False,
    },
}

_DOWNLOAD_HTTP_RE = re.compile(
    r"(?:HTTP(?:\s+Error)?\s*:|status(?:_code)?\s*[=:]\s*|error\s+)(4\d\d|5\d\d)\b",
    re.IGNORECASE,
)


def _empty_reason() -> dict[str, Any]:
    return {
        "reason_code": "",
        "reason_message": "",
        "action_hint": "",
        "can_approve": False,
        "can_retry_download": False,
    }


def _short(text: Any, limit: int = 180) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


def _from_meta(code: str) -> dict[str, Any]:
    meta = _REASON_META.get(code, {})
    return {
        "reason_code": code,
        "reason_message": str(meta.get("reason_message") or ""),
        "action_hint": str(meta.get("action_hint") or ""),
        "can_approve": bool(meta.get("can_approve")),
        "can_retry_download": bool(meta.get("can_retry_download")),
    }


def detect_download_reason_code(error: Any, *, http_status: int | None = None) -> str:
    """Suy ra reason_code cụ thể từ error text / HTTP status (không đoán bừa)."""
    text = str(error or "")
    lowered = text.lower()
    if http_status is None:
        match = _DOWNLOAD_HTTP_RE.search(text)
        if match:
            http_status = int(match.group(1))
    if http_status in (401, 403) or "login required" in lowered or "dang nhap" in lowered:
        return "blocked_cookies_needed"
    if http_status == 404 or any(
        token in lowered
        for token in ("404", "not found", "khong tim thay", "not_found", "video khong ton tai", "da bi xoa", "deleted", "已删除", "视频不存在")
    ):
        return "blocked_douyin_not_found"
    if http_status == 429 or any(
        token in lowered
        for token in ("429", "rate limit", "rate-limit", "too many requests", "retry-after", "retry after", "frequency limit", "频繁")
    ):
        return "blocked_douyin_rate_limited"
    if any(
        token in lowered
        for token in ("captcha", "access challenge", "security challenge", "verify you are human", "challenge required", "x-bogus", "mstoken", "验证码", "安全验证")
    ):
        return "blocked_douyin_access_challenge"
    if any(
        token in lowered
        for token in ("region restricted", "not available in your country", "geo-restricted", "geo restricted", "region locked", "地区限制", "not available in your region")
    ):
        return "blocked_region_restricted"
    if any(
        token in lowered
        for token in ("private video", "video is private", "private account", "仅自己可见", "私密", "is_private")
    ):
        return "blocked_douyin_private"
    if any(token in lowered for token in ("dpapi", "app-bound", "app bound", "failed to decrypt", "decrypt with", "decrypt failed", "cookie_decrypt")):
        return "blocked_cookie_decrypt_failed"
    if any(
        token in lowered
        for token in ("cookies_needed", "cookies needed", "fresh cookies", "login required", "sign in", "cookie required", "cookie expired", "cookies_from_browser", "cookies_file")
    ):
        return "blocked_cookies_needed"
    if any(token in lowered for token in ("timeout", "timed out", "time out", "vuot qua thoi gian")):
        return "download_timeout"
    if any(
        token in lowered
        for token in ("nonetype", "attributeerror", "keyerror", "indexerror", "typeerror", "jsondecodeerror", "json decode", "malformed json", "unexpected token", "extractor_bug", "parseerror")
    ):
        return "extractor_bug"
    if any(
        token in lowered
        for token in ("magic_byte", "magic byte", "not a media", "invalid media", "corrupt", "incomplete", "empty file", "file rong", "0 byte", "khong phai media", "html/json", "decode", "khong co video stream")
    ):
        return "download_media_invalid"
    if any(
        token in lowered
        for token in ("no_video_url", "no video url", "media url missing", "no media url", "no play url", "无水印视频地址为空", "khong lay duoc url", "missing media url", "no_aweme_id")
    ):
        return "download_media_url_missing"
    if any(token in lowered for token in ("connectionerror", "connection refused", "connection reset", "network error", "network", "dns", "ssl", "name resolution", "proxyerror", "remote disconnected", "econnreset", "econnrefused", "temporary failure")):
        return "download_network_error"
    status_match = _DOWNLOAD_HTTP_RE.search(text)
    if status_match:
        return "download_http_error"
    if http_status is not None and http_status >= 400:
        return "download_http_error"
    if "datacenter_ip_walled" in lowered or "datacenter ip" in lowered or "datacenter_ip" in lowered:
        return "blocked_datacenter_ip"
    if lowered.startswith("blocked_"):
        return str(error).strip().lower()
    return "failed"


def _failed_fallback(status: str, error_text: str) -> dict[str, Any]:
    if "upload" in error_text.lower():
        result = _from_meta("failed_processing")
        result["reason_code"] = "upload_failed"
        result["reason_message"] = "Upload YouTube thất bại: " + (
            _short(error_text, 150) or "không rõ lỗi."
        )
        result["can_retry_download"] = True
        return result
    code = detect_download_reason_code(error_text)
    if code != "failed":
        return _from_meta(code)
    message = "Xử lý video thất bại"
    message += (": " + _short(error_text, 160)) if error_text else "."
    return {
        "reason_code": "failed",
        "reason_message": message,
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    }


def classify_status(
    status: Any,
    error: Any = "",
    *,
    stored: dict[str, Any] | None = None,
    retry_at: Any = None,
    reason_code: str | None = None,
) -> dict[str, Any]:
    """Chuẩn hóa reason_code / reason_message / action_hint cho UI, API và StateDB."""
    raw = str(status or "").strip().lower()
    error_text = str(error or "")

    if reason_code:
        explicit = str(reason_code).strip().lower()
        if explicit in _REASON_META:
            return _from_meta(explicit)

    if raw == "blocked_license" or raw.startswith("blocked_license"):
        return _from_meta("blocked_license")
    if raw == "failed_dubbing":
        return _from_meta("failed_dubbing")

    is_failed = raw in ("failed", "error") or raw.startswith("failed_")
    is_blocked = raw.startswith("blocked")
    if not is_blocked and not is_failed:
        return _empty_reason()

    detected = detect_download_reason_code(error_text)
    if detected != "failed":
        return _from_meta(detected)

    if raw == "blocked_bot_check":
        result = _from_meta("blocked_cookies_needed")
        result["reason_code"] = raw
        result["reason_message"] = (
            "YouTube yêu cầu xác minh bot (BOT_CHECK). Cập nhật yt-dlp/cookies hoặc cấu hình PO token."
        )
        return result
    if raw == "blocked_login_required":
        return _from_meta("blocked_cookies_needed")
    if raw == "blocked_private_video":
        return _from_meta("blocked_douyin_private")
    if raw == "blocked_age_restricted":
        result = _from_meta("blocked_cookies_needed")
        result["reason_code"] = raw
        result["reason_message"] = "Video bị giới hạn độ tuổi; cần cookie/tài khoản phù hợp."
        return result
    if raw == "blocked_drm_or_paid":
        result = _from_meta("blocked_region_restricted")
        result["reason_code"] = raw
        result["reason_message"] = "Video có DRM hoặc trả phí; không hỗ trợ tải."
        result["action_hint"] = "retry_later"
        return result
    if raw == "blocked_unavailable":
        return _from_meta("blocked_douyin_not_found")
    if raw in ("blocked_douyin_all_strategies_failed", "blocked") or raw.startswith("blocked_douyin"):
        result = _from_meta("blocked_douyin_all_strategies_failed")
        result["reason_code"] = raw if raw != "blocked" else "blocked_douyin_all_strategies_failed"
        return result
    return _failed_fallback(raw, error_text)


def reason_fields(info: dict[str, Any] | None) -> dict[str, Any]:
    data = info if isinstance(info, dict) else {}
    return {
        "reason_code": str(data.get("reason_code") or ""),
        "reason_message": str(data.get("reason_message") or ""),
        "action_hint": str(data.get("action_hint") or ""),
        "can_approve": bool(data.get("can_approve")),
        "can_retry_download": bool(data.get("can_retry_download")),
    }


def stored_status_info(row: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(row, dict):
        return {}
    meta = row.get("meta")
    if not isinstance(meta, dict):
        return {}
    info = meta.get("status_info")
    return info if isinstance(info, dict) else {}
