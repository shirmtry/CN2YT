from __future__ import annotations

from typing import Any

from .models import (
    BLOCKED_STATUSES,
    STATUS_BLOCKED_AGE_RESTRICTED,
    STATUS_BLOCKED_BOT_CHECK,
    STATUS_BLOCKED_DRM_OR_PAID,
    STATUS_BLOCKED_LICENSE,
    STATUS_BLOCKED_LOGIN_REQUIRED,
    STATUS_BLOCKED_PRIVATE_VIDEO,
    STATUS_BLOCKED_UNAVAILABLE,
    STATUS_FAILED,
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


def classify_status(
    status: Any,
    error: Any = "",
    *,
    stored: dict[str, Any] | None = None,
    retry_at: Any = None,
) -> dict[str, Any]:
    """Chuẩn hóa reason_code / reason_message / action_hint cho UI và API."""
    raw = str(status or "").strip().lower()
    error_text = str(error or "")
    lowered = error_text.lower()

    if raw == STATUS_BLOCKED_LICENSE or raw.startswith("blocked_license"):
        return {
            "reason_code": "blocked_license",
            "reason_message": "Chưa approve quyền sử dụng (license gate).",
            "action_hint": "approve",
            "can_approve": True,
            "can_retry_download": False,
        }

    if raw == "failed_dubbing":
        return {
            "reason_code": "failed_dubbing",
            "reason_message": "Lồng tiếng thất bại — xem chi tiết trong Ghi chú.",
            "action_hint": "rerun",
            "can_approve": False,
            "can_retry_download": False,
        }

    is_failed = raw == STATUS_FAILED or raw == "failed" or raw.startswith("failed_")
    is_blocked = raw.startswith("blocked")
    if not is_blocked and not is_failed:
        return _empty_reason()

    # Lỗi tải Douyin: phân loại theo dấu hiệu cụ thể trong error.
    if "datacenter_ip_walled" in lowered or "datacenter ip" in lowered or "datacenter_ip" in lowered:
        return {
            "reason_code": "blocked_datacenter_ip",
            "reason_message": (
                "Douyin chặn IP datacenter. Hãy thử mạng nhà hoặc cấu hình "
                "cookie trình duyệt hợp lệ."
            ),
            "action_hint": "configure_cookie",
            "can_approve": False,
            "can_retry_download": True,
        }
    if (
        "dpapi" in lowered
        or "decrypt" in lowered
        or "cookies_needed" in lowered
        or "cookie" in lowered
        or "cookies_file" in lowered
    ):
        return {
            "reason_code": "blocked_cookies_needed",
            "reason_message": (
                "Douyin cần cookie hợp lệ; cookie trình duyệt không dùng được (DPAPI). "
                "Hãy export cookies.txt và cấu hình douyin.cookies_file."
            ),
            "action_hint": "configure_cookie",
            "can_approve": False,
            "can_retry_download": True,
        }
    if "404" in lowered or "not found" in lowered or "khong tim thay" in lowered or "not_found" in lowered:
        return {
            "reason_code": "blocked_douyin_not_found",
            "reason_message": "Không tìm thấy video Douyin (có thể đã xóa hoặc link sai).",
            "action_hint": "check_url",
            "can_approve": False,
            "can_retry_download": True,
        }

    if raw == STATUS_BLOCKED_BOT_CHECK:
        return {
            "reason_code": raw,
            "reason_message": (
                "YouTube yêu cầu xác minh bot (BOT_CHECK). Cập nhật yt-dlp/cookies "
                "hoặc cấu hình PO token."
            ),
            "action_hint": "configure_cookie",
            "can_approve": False,
            "can_retry_download": True,
        }
    if raw == STATUS_BLOCKED_LOGIN_REQUIRED:
        return {
            "reason_code": raw,
            "reason_message": "Video yêu cầu đăng nhập; cần cookie hợp lệ.",
            "action_hint": "configure_cookie",
            "can_approve": False,
            "can_retry_download": True,
        }
    if raw == STATUS_BLOCKED_PRIVATE_VIDEO:
        return {
            "reason_code": raw,
            "reason_message": "Video ở chế độ riêng tư; không thể tải công khai.",
            "action_hint": "retry_later",
            "can_approve": False,
            "can_retry_download": True,
        }
    if raw == STATUS_BLOCKED_AGE_RESTRICTED:
        return {
            "reason_code": raw,
            "reason_message": "Video bị giới hạn độ tuổi; cần cookie/tài khoản phù hợp.",
            "action_hint": "configure_cookie",
            "can_approve": False,
            "can_retry_download": True,
        }
    if raw == STATUS_BLOCKED_DRM_OR_PAID:
        return {
            "reason_code": raw,
            "reason_message": "Video có DRM hoặc trả phí; không hỗ trợ tải.",
            "action_hint": "retry_later",
            "can_approve": False,
            "can_retry_download": True,
        }
    if raw == STATUS_BLOCKED_UNAVAILABLE:
        return {
            "reason_code": raw,
            "reason_message": "Video không khả dụng hoặc đã bị xóa.",
            "action_hint": "retry_later",
            "can_approve": False,
            "can_retry_download": True,
        }

    if raw in BLOCKED_STATUSES or raw.startswith("blocked_douyin"):
        message = "Douyin chặn tải: tất cả strategy thất bại. Cần cookie hợp lệ hoặc mạng khác."
        if "upload" in lowered:
            message = "Upload YouTube thất bại: " + (_short(error_text, 150) or "không rõ lỗi.")
        return {
            "reason_code": raw or "blocked_douyin_all_strategies_failed",
            "reason_message": message,
            "action_hint": "configure_cookie" if raw != "blocked" else "retry_later",
            "can_approve": False,
            "can_retry_download": True,
        }

    # failed (pipeline/upload/download error)
    if "upload" in lowered:
        return {
            "reason_code": "upload_failed",
            "reason_message": "Upload YouTube thất bại: " + (_short(error_text, 150) or "không rõ lỗi."),
            "action_hint": "retry_later",
            "can_approve": False,
            "can_retry_download": True,
        }
    message = "Xử lý video thất bại"
    if error_text:
        message += ": " + _short(error_text, 160)
    else:
        message += "."
    return {
        "reason_code": "failed",
        "reason_message": message,
        "action_hint": "retry_later",
        "can_approve": False,
        "can_retry_download": True,
    }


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
