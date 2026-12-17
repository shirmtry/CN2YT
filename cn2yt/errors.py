from __future__ import annotations


class PipelineError(RuntimeError):
    """Base error for pipeline stages."""


class DiscoveryError(PipelineError):
    pass


class DownloadError(PipelineError):
    def __init__(
        self,
        message: str,
        *,
        reason_code: str = "",
        attempts: list[dict] | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.attempts = attempts or []
        self.retryable = retryable


class DownloadBlockedError(DownloadError):
    """Video khong the tai vi ly do truy cap/ban quyen (giu reason_code goc)."""

    def __init__(
        self,
        message: str,
        status: str,
        category: str,
        *,
        reason_code: str = "",
        attempts: list[dict] | None = None,
    ) -> None:
        super().__init__(
            message,
            reason_code=reason_code,
            attempts=attempts,
        )
        self.status = status
        self.category = category


class EditError(PipelineError):
    pass


class WatermarkError(PipelineError):
    """Loi render/QA watermark."""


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
