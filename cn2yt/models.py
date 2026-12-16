from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

STATUS_DISCOVERED = "discovered"
STATUS_DOWNLOADED = "downloaded"
STATUS_EDITED = "edited"
STATUS_READY = "ready"
STATUS_UPLOADED = "uploaded"
STATUS_BLOCKED_LICENSE = "blocked_license"
STATUS_BLOCKED_BOT_CHECK = "blocked_bot_check"
STATUS_BLOCKED_LOGIN_REQUIRED = "blocked_login_required"
STATUS_BLOCKED_PRIVATE_VIDEO = "blocked_private_video"
STATUS_BLOCKED_AGE_RESTRICTED = "blocked_age_restricted"
STATUS_BLOCKED_DRM_OR_PAID = "blocked_drm_or_paid"
STATUS_BLOCKED_UNAVAILABLE = "blocked_unavailable"
STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED = "blocked_douyin_all_strategies_failed"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

ALL_STATUSES = (
    STATUS_DISCOVERED,
    STATUS_DOWNLOADED,
    STATUS_EDITED,
    STATUS_READY,
    STATUS_UPLOADED,
    STATUS_BLOCKED_LICENSE,
    STATUS_BLOCKED_BOT_CHECK,
    STATUS_BLOCKED_LOGIN_REQUIRED,
    STATUS_BLOCKED_PRIVATE_VIDEO,
    STATUS_BLOCKED_AGE_RESTRICTED,
    STATUS_BLOCKED_DRM_OR_PAID,
    STATUS_BLOCKED_UNAVAILABLE,
    STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED,
    STATUS_FAILED,
    STATUS_SKIPPED,
)

BLOCKED_STATUSES = (
    STATUS_BLOCKED_LICENSE,
    STATUS_BLOCKED_BOT_CHECK,
    STATUS_BLOCKED_LOGIN_REQUIRED,
    STATUS_BLOCKED_PRIVATE_VIDEO,
    STATUS_BLOCKED_AGE_RESTRICTED,
    STATUS_BLOCKED_DRM_OR_PAID,
    STATUS_BLOCKED_UNAVAILABLE,
    STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED,
)

TERMINAL_STATUSES = (STATUS_UPLOADED, *BLOCKED_STATUSES, STATUS_SKIPPED)


@dataclass
class Candidate:
    platform: str
    video_id: str
    url: str
    title: str = ""
    author: str = ""
    author_id: str = ""
    views: int = 0
    duration: float | None = None
    published_at: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.video_id}"


@dataclass
class Localization:
    title: str
    description: str
    tags: list[str]
    hashtags: list[str]
    language: str
    translation_provider: str = ""
    translation_status: str = "ok"
    translation_target_language: str = ""
    translation_warnings: list[str] = field(default_factory=list)


@dataclass
class DownloadedMedia:
    path: str
    info_path: str | None
    thumbnail_path: str | None
    info: dict[str, Any]


@dataclass
class EditResult:
    path: str
    duration: float | None
    applied_filters: list[str]


@dataclass
class UploadResult:
    video_id: str
    url: str
    dry_run: bool


@dataclass
class RunStats:
    started_at: str = ""
    finished_at: str = ""
    discovered: int = 0
    new: int = 0
    processed: int = 0
    uploaded: int = 0
    blocked: int = 0
    failed: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "discovered": self.discovered,
            "new": self.new,
            "processed": self.processed,
            "uploaded": self.uploaded,
            "blocked": self.blocked,
            "failed": self.failed,
            "skipped": self.skipped,
            "errors": self.errors,
        }
