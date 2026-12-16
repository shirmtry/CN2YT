from __future__ import annotations


class PipelineError(RuntimeError):
    """Base error for pipeline stages."""


class DiscoveryError(PipelineError):
    pass


class DownloadError(PipelineError):
    pass


class DownloadBlockedError(DownloadError):
    """yt-dlp xac dinh video khong the tai vi ly do truy cap/ban quyen."""

    def __init__(self, message: str, status: str, category: str) -> None:
        super().__init__(message)
        self.status = status
        self.category = category


class EditError(PipelineError):
    pass


class LocalizationError(PipelineError):
    pass


class LicenseError(PipelineError):
    pass


class UploadError(PipelineError):
    def __init__(self, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class StateError(PipelineError):
    pass
