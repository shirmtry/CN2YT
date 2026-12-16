from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config
from .douyin import (
    DouyinAttempt,
    DouyinResult,
    _write_diagnostics as write_douyin_diagnostics,
    download_douyin_via_strategies,
    normalize_douyin_url,
    redact_douyin_text,
)
from .discovery.youtube import (
    classify_youtube_error,
    redact_secrets,
    status_for_category,
    youtube_common_args,
    youtube_error_hint,
    youtube_url_for_log,
)
from .errors import DownloadBlockedError, DownloadError
from .media_validation import (
    load_cached_validation,
    save_validation,
    validate_media_file,
)
from .models import STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED, Candidate, DownloadedMedia
from .reason_codes import detect_download_reason_code
from .utils import safe_name
from .ytdlp import find_ytdlp, run_ytdlp

MEDIA_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".flv", ".m4v"}
THUMB_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _http_status_from_text(text: str) -> int | None:
    import re

    match = re.search(
        r"(?:HTTP(?:\s+Error)?\s*:|status(?:_code)?\s*[=:]\s*)([45]\d\d)\b",
        text or "",
        re.IGNORECASE,
    )
    return int(match.group(1)) if match else None


class Downloader:
    def __init__(self, config: Config, logger: logging.Logger) -> None:
        self.config = config
        self.log = logger.getChild("downloader")
        self.cfg = config.downloader

    def workdir_for(self, candidate: Candidate) -> Path:
        platform = safe_name(candidate.platform, 20)
        video_id = safe_name(candidate.video_id, 60)
        return self.config.app.workdir / platform / video_id

    def _validate_source(self, path: str | Path) -> dict[str, Any]:
        cached = load_cached_validation(path)
        if cached is not None and cached.get("valid"):
            return cached
        timeout = min(
            600,
            max(120, int(getattr(self.config.douyin, "timeout_seconds", 120)) * 2),
        )
        report = validate_media_file(
            path,
            ffprobe_path=self.config.editor.ffprobe_path,
            ffmpeg_path=self.config.editor.ffmpeg_path,
            require_audio=False,
            full_decode=True,
            timeout=timeout,
            include_sha256=True,
        )
        if report.get("valid"):
            save_validation(path, report)
        return report

    @staticmethod
    def _cleanup_partials(workdir: Path) -> None:
        try:
            for path in workdir.iterdir():
                if not path.is_file():
                    continue
                name = path.name.lower()
                if ".part" in name or name.endswith((".ytdl", ".tmp")):
                    try:
                        path.unlink()
                    except OSError:
                        pass
        except OSError:
            pass

    @staticmethod
    def _read_diagnostics(workdir: Path) -> list[dict[str, Any]]:
        path = workdir / "download_diagnostics.json"
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if isinstance(data, dict) and isinstance(data.get("attempts"), list):
            return [item for item in data["attempts"] if isinstance(item, dict)]
        return []

    def _record_ytdlp_attempt(
        self,
        candidate: Candidate,
        workdir: Path,
        target_url: str,
        *,
        ok: bool,
        reason_code: str,
        error_summary: str,
        started_at: str,
        http_status: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        attempt = DouyinAttempt(
            "yt-dlp",
            ok,
            error_summary,
            reason_code=reason_code,
            started_at=started_at,
            ended_at=_iso_now(),
            outcome="ok" if ok else "failed",
            http_status=http_status,
            detail=detail or {},
        )
        write_douyin_diagnostics(
            workdir,
            {
                "video_id": candidate.video_id,
                "url": target_url,
                "checked_at": _iso_now(),
                "outcome": "ok" if ok else "failed",
                "provider": "yt-dlp" if ok else "",
                "reason_code": reason_code,
                "attempts": [attempt.as_dict()],
            },
        )
        return attempt.as_dict()

    def download(self, candidate: Candidate) -> DownloadedMedia:
        is_youtube = candidate.platform == "youtube"
        if is_youtube:
            if not self.config.youtube.enabled:
                raise DownloadError("YouTube source dang tat (youtube.enabled=false).")
            configured = self.config.youtube.cookies_file
            if configured is not None and not configured.is_file():
                raise DownloadError(
                    f"youtube.cookies_file khong ton tai hoac khong doc duoc: {configured}"
                )

        workdir = self.workdir_for(candidate)
        workdir.mkdir(parents=True, exist_ok=True)

        is_douyin = candidate.platform == "douyin"
        cached = self._existing(workdir, validate_media=is_douyin)
        if cached is not None:
            self.log.info("Dung lai file da tai cho %s", candidate.key)
            return cached

        target_url = candidate.url
        if is_douyin:
            if not self.config.douyin.enabled:
                raise DownloadError("douyin.enabled=false trong config.")
            target_url = normalize_douyin_url(candidate.url)
            if not self.config.douyin_cookie_configured():
                self.log.warning(
                    "Chua cau hinh cookie Douyin; thu DouyinSolver/avd truoc."
                )
                return self._douyin_fallback_or_raise(
                    candidate, workdir, target_url, ytdlp_attempts=[]
                )

        args = [
            *find_ytdlp(self.cfg.ytdlp_path),
            "--no-warnings",
            "--newline",
            "--no-playlist",
            "--continue",
            "-f",
            self.cfg.format,
            "--merge-output-format",
            self.cfg.merge_output_format,
            "--retries",
            str(self.cfg.retries),
            "--fragment-retries",
            str(self.cfg.fragment_retries),
            "--socket-timeout",
            str(self.cfg.socket_timeout),
            "--write-info-json",
            "--no-mtime",
        ]
        if is_douyin:
            if self.config.douyin.prefer_mp4:
                args[args.index("-f") + 1] = (
                    "best[ext=mp4]/best"
                    if self.config.douyin.allow_low_quality_fallback
                    else "best[ext=mp4]"
                )
        if is_youtube:
            args.extend(youtube_common_args(self.config))
            args.extend(["--extractor-retries", "0"])
        else:
            cookie = self.config.cookie_for(candidate.platform)
            if cookie:
                args.extend(["--cookies", str(cookie)])
            else:
                browser = self.config.browser_for(candidate.platform)
                if browser:
                    args.extend(["--cookies-from-browser", browser])
        if self.cfg.write_thumbnail:
            args.extend(["--write-thumbnail", "--convert-thumbnails", "jpg"])
        if self.cfg.write_subs:
            args.extend(
                [
                    "--write-subs",
                    "--write-auto-subs",
                    "--sub-langs",
                    self.cfg.sub_langs,
                    "--convert-subs",
                    "srt",
                ]
            )
        if self.cfg.max_filesize_mb > 0:
            args.extend(["--max-filesize", f"{self.cfg.max_filesize_mb}M"])
        args.extend(self.cfg.extra_args)
        display_url = youtube_url_for_log(candidate.url) if is_youtube else target_url
        if is_youtube:
            target_url = display_url
        args.extend(
            [
                "-o",
                str(workdir / "%(id)s.%(ext)s"),
                target_url,
            ]
        )

        self.log.info("Tai video: %s", display_url)
        timeout = (
            self.config.douyin.timeout_seconds
            if is_douyin
            else self.cfg.timeout_seconds
        )
        cookie_file = self.config.cookie_for(candidate.platform)
        browser = "" if cookie_file else self.config.browser_for(candidate.platform)
        started_at = _iso_now()
        result = run_ytdlp(args, timeout=timeout, logger=self.log)
        if result.returncode != 0:
            tail = (result.stderr or "").strip().splitlines()[-12:]
            raw_message = " | ".join(tail) or f"yt-dlp exit={result.returncode}"
            if is_youtube:
                category = classify_youtube_error(raw_message)
                status = status_for_category(category)
                if status:
                    hint = youtube_error_hint(category)
                    raise DownloadBlockedError(
                        f"{redact_secrets(raw_message)} | {hint}",
                        status=status,
                        category=category,
                    )
            message = redact_secrets(raw_message)
            if is_douyin:
                message = redact_douyin_text(message, self.config)
                http_status = _http_status_from_text(message)
                reason_code = detect_download_reason_code(
                    message, http_status=http_status
                )
                if reason_code == "failed":
                    lowered = message.lower()
                    if any(
                        token in lowered
                        for token in (
                            "unable to extract",
                            "unsupported url",
                            "no video formats",
                            "unexpected",
                        )
                    ):
                        reason_code = "extractor_bug"
                    else:
                        reason_code = "blocked_douyin_all_strategies_failed"
                self.log.warning(
                    "yt-dlp cookie that bai (%s); fallback DouyinSolver/avd.",
                    reason_code,
                )
                attempt = self._record_ytdlp_attempt(
                    candidate,
                    workdir,
                    target_url,
                    ok=False,
                    reason_code=reason_code,
                    error_summary=message,
                    started_at=started_at,
                    http_status=http_status,
                    detail={
                        "exit_code": result.returncode,
                        "cookie_source": (
                            "cookies_file"
                            if cookie_file
                            else (f"cookies_from_browser:{browser}" if browser else "none")
                        ),
                    },
                )
                self._cleanup_partials(workdir)
                return self._douyin_fallback_or_raise(
                    candidate,
                    workdir,
                    target_url,
                    ytdlp_attempts=[attempt],
                )
            raise DownloadError(f"yt-dlp that bai (exit={result.returncode}) cho {display_url}: {message}")

        media = self._existing(workdir, validate_media=is_douyin)
        if is_douyin:
            validation: dict[str, Any] = {}
            if media is not None:
                validation = self._validate_source(media.path)
            if media is None or not validation.get("valid"):
                reason = str(validation.get("reason") or "khong tim thay file video hop le")
                if media is not None:
                    self._quarantine_invalid(Path(media.path))
                attempt = self._record_ytdlp_attempt(
                    candidate,
                    workdir,
                    target_url,
                    ok=False,
                    reason_code="download_media_invalid",
                    error_summary=reason,
                    started_at=started_at,
                    detail={"validation": validation},
                )
                self._cleanup_partials(workdir)
                self.log.warning("yt-dlp tra ve media khong hop le: %s", reason)
                return self._douyin_fallback_or_raise(
                    candidate,
                    workdir,
                    target_url,
                    ytdlp_attempts=[attempt],
                )
            self._record_ytdlp_attempt(
                candidate,
                workdir,
                target_url,
                ok=True,
                reason_code="",
                error_summary="",
                started_at=started_at,
                detail={
                    "validation": validation,
                    "cookie_source": (
                        "cookies_file"
                        if cookie_file
                        else (f"cookies_from_browser:{browser}" if browser else "none")
                    ),
                },
            )
        if media is None:
            tail = (result.stderr or "").strip().splitlines()[-12:]
            message = redact_secrets(" | ".join(tail))
            raise DownloadError(
                f"yt-dlp bao thanh cong nhung khong tim thay file video trong {workdir}. {message}"
            )
        self.log.info("Da tai xong: %s (%.1f MB)", media.path, Path(media.path).stat().st_size / 1024 / 1024)
        return media

    def _douyin_fallback_or_raise(
        self,
        candidate: Candidate,
        workdir: Path,
        target_url: str,
        *,
        ytdlp_attempts: list[dict[str, Any]],
    ) -> DownloadedMedia:
        media, strategy = self._try_douyin_strategy(candidate, workdir, target_url)
        if media is not None:
            return media
        attempts = self._read_diagnostics(workdir)
        if not attempts and ytdlp_attempts:
            attempts = list(ytdlp_attempts)
        root = (
            strategy.root_cause
            or strategy.reason_code
            or (attempts[-1].get("reason_code") if attempts else "")
            or "blocked_douyin_all_strategies_failed"
        )
        if not attempts:
            attempts = [a.as_dict() for a in strategy.attempts]
        write_douyin_diagnostics(
            workdir,
            {
                "video_id": candidate.video_id,
                "url": target_url,
                "checked_at": _iso_now(),
                "outcome": "failed",
                "provider": "",
                "reason_code": root,
                "root_cause": root,
                "attempts": [],
            },
        )
        message = redact_douyin_text(
            f"{strategy.error or 'Douyin strategies failed'} | {strategy.attempt_text} | "
            "Kiem tra cookie/mang. Neu gap DPAPI/App-Bound Encryption, export cookies.txt "
            "va set douyin.cookies_file. Khong bypass gioi han truy cap.",
            self.config,
        )
        raise DownloadBlockedError(
            message,
            status=STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED,
            category="douyin_all_strategies_failed",
            reason_code=root,
            attempts=attempts,
        )

    def _quarantine_invalid(self, path: Path) -> None:
        try:
            if not path.is_file():
                return
            target = path.with_name(path.name + ".invalid")
            if target.exists():
                target.unlink()
            path.replace(target)
            sidecar = path.with_name(path.name + ".validation.json")
            if sidecar.is_file():
                sidecar.unlink()
        except OSError as exc:
            self.log.warning("Khong don file media khong hop le %s: %s", path.name, exc)

    def _try_douyin_strategy(
        self,
        candidate: Candidate,
        workdir: Path,
        url: str,
    ) -> tuple[DownloadedMedia | None, DouyinResult]:
        strategy = download_douyin_via_strategies(url, workdir, self.config, self.log)
        if strategy.ok:
            path = Path(str(strategy.path)) if strategy.path else None
            validation = self._validate_source(path) if path and path.is_file() else {"valid": False, "reason": "khong co file video"}
            if not validation.get("valid"):
                if path and path.is_file():
                    self._quarantine_invalid(path)
                strategy.ok = False
                strategy.reason_code = "download_media_invalid"
                strategy.root_cause = "download_media_invalid"
                strategy.error = f"media khong hop le: {validation.get('reason')}"
                self._cleanup_partials(workdir)
                self.log.warning("Strategy Douyin tra media khong hop le: %s", validation.get("reason"))
                return None, strategy
            self._write_douyin_info(
                candidate,
                workdir,
                strategy.path,
                strategy.metadata,
                strategy.provider,
            )
            media = self._existing(workdir, validate_media=True)
            if media is not None:
                self.log.info("Da tai Douyin bang %s: %s", strategy.provider, media.path)
                return media, strategy
        self._cleanup_partials(workdir)
        self.log.warning("DouyinSolver/avd that bai: %s", strategy.error or strategy.attempt_text)
        return None, strategy

    def _write_douyin_info(
        self,
        candidate: Candidate,
        workdir: Path,
        path: str | None,
        metadata: dict,
        provider: str,
    ) -> None:
        video_id = str(metadata.get("source_platform_post_id") or candidate.video_id)
        info = {
            "id": video_id,
            "title": str(metadata.get("title") or candidate.title or ""),
            "description": str(metadata.get("description") or ""),
            "uploader": str(metadata.get("author") or candidate.author or ""),
            "uploader_id": str(metadata.get("author_id") or ""),
            "duration": metadata.get("duration_s") or candidate.duration,
            "view_count": 0,
            "webpage_url": str(metadata.get("webpage_url") or candidate.url),
            "thumbnail": str(metadata.get("thumbnail_url") or ""),
            "extractor": provider,
            "license": "",
        }
        info_path = workdir / f"{safe_name(video_id, 60)}.info.json"
        try:
            info_path.write_text(
                json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            self.log.warning("Khong ghi duoc info.json cho Douyin: %s", exc)
        if path and Path(path).is_file():
            self.log.debug("Douyin artifact: %s", path)

    def _existing(
        self, workdir: Path, *, validate_media: bool = False
    ) -> DownloadedMedia | None:
        if any(p.suffix == ".part" for p in workdir.iterdir() if p.is_file()):
            return None
        info_files = sorted(workdir.glob("*.info.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        media_files = [
            p
            for p in workdir.iterdir()
            if p.is_file()
            and p.suffix.lower() in MEDIA_SUFFIXES
            and not p.name.endswith(".part")
            and not p.name.startswith("edited")
            and not p.name.startswith("subs")
            and not p.name.startswith(".")
            and p.stat().st_size > 0
        ]
        if not media_files:
            return None
        media = max(media_files, key=lambda p: p.stat().st_size)
        if validate_media:
            validation = self._validate_source(media)
            if not validation.get("valid"):
                self.log.warning(
                    "File nguon da cache khong hop le (%s): %s",
                    validation.get("reason_code"),
                    validation.get("reason"),
                )
                self._quarantine_invalid(media)
                return None
        info_path = info_files[0] if info_files else None
        info: dict = {}
        if info_path is not None:
            try:
                info = json.loads(info_path.read_text(encoding="utf-8"))
            except (ValueError, OSError) as exc:
                self.log.warning("Khong doc duoc info json %s: %s", info_path, exc)
        thumbnail = None
        thumbs = [p for p in workdir.iterdir() if p.is_file() and p.suffix.lower() in THUMB_SUFFIXES]
        if thumbs:
            thumbnail = str(max(thumbs, key=lambda p: p.stat().st_size))
        return DownloadedMedia(
            path=str(media),
            info_path=str(info_path) if info_path else None,
            thumbnail_path=thumbnail,
            info=info,
        )
