from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from .config import LegalConfig
from .models import Candidate


@dataclass
class LicenseDecision:
    allowed: bool
    reason: str
    license_label: str = ""
    manual_override: bool = False


def _contains_any(haystack: str, needles: list[str]) -> bool:
    lowered = haystack.lower()
    return any(needle and needle.lower() in lowered for needle in needles)


def _matches(value: str, allowlist: list[str]) -> bool:
    lowered = value.strip().lower()
    if not lowered:
        return False
    for item in allowlist:
        candidate = item.strip().lower()
        if candidate and (candidate == lowered or candidate in lowered or lowered in candidate):
            return True
    return False


def evaluate_license(
    candidate: Candidate,
    info: dict[str, Any],
    legal: LegalConfig,
    *,
    manual_override: bool = False,
    logger: logging.Logger | None = None,
) -> LicenseDecision:
    log = logger or logging.getLogger("cn2yt.license")
    title = str(info.get("title") or candidate.title or "")
    description = str(info.get("description") or "")
    uploader_fields = [
        str(info.get("uploader") or ""),
        str(info.get("uploader_id") or ""),
        str(info.get("channel_id") or ""),
        candidate.author,
        candidate.author_id,
    ]
    uploader_text = " ".join(field for field in uploader_fields if field)
    license_label = str(info.get("license") or info.get("license_type") or "").strip()

    blocked_uploader = _contains_any(uploader_text, legal.blocked_uploaders)
    if blocked_uploader and not manual_override:
        return LicenseDecision(
            False,
            f"Tac gia '{uploader_text[:80]}' nam trong legal.blocked_uploaders.",
            license_label,
        )
    blocked_keyword = _contains_any(f"{title} {description}", legal.blocked_keywords)
    if blocked_keyword and not manual_override:
        return LicenseDecision(
            False,
            "Tieu de/mo ta chua tu khoa bi chan (legal.blocked_keywords).",
            license_label,
        )

    if manual_override:
        return LicenseDecision(
            True,
            "Da duoc phe duyet thu cong (license_override=1).",
            license_label,
            manual_override=True,
        )

    if not legal.require_license:
        log.warning("legal.require_license=false: BO QUA kiem tra giay phep. Ban tu chiu trach nhiem.")
        return LicenseDecision(True, "Kiem tra giay phep dang bi tat trong config.", license_label)

    if license_label and _matches(license_label, legal.allowlisted_licenses):
        return LicenseDecision(True, f"Giay phep nam trong allowlist: {license_label}", license_label)

    if uploader_text and _matches(uploader_text, legal.allowlisted_uploaders):
        return LicenseDecision(True, "Tac gia nam trong legal.allowlisted_uploaders.", license_label)

    if candidate.platform.lower() in legal.allowlisted_platforms:
        return LicenseDecision(
            True,
            f"Nen tang '{candidate.platform}' nam trong legal.allowlisted_platforms.",
            license_label,
        )

    if legal.allow_platform_default_license:
        log.warning(
            "allow_platform_default_license=true: coi dieu khoan nen tang la du. "
            "Day la lua chon RUI RO, khong thay the giay phep cua tac gia."
        )
        return LicenseDecision(True, "allow_platform_default_license=true.", license_label)

    label = license_label or "khong xac dinh"
    return LicenseDecision(
        False,
        (
            f"Chua xac minh duoc giay phep cho phep tai ban (license={label}). "
            "Them giay phep/tac gia vao legal.allowlisted_* hoac chay: "
            f"python -m cn2yt approve {candidate.key}"
        ),
        license_label,
    )
