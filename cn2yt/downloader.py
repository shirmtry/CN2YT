from __future__ import annotations

import json
import logging
from pathlib import Path

from .config import Config
from .douyin import (
    DouyinResult,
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
from .models import STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED, Candidate, DownloadedMedia
from .utils import safe_name
from .ytdlp import find_ytdlp, run_ytdlp

MEDIA_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".flv", ".m4v"}
THUMB_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


class Downloader:
    def __init__(self, config: Config, logger: logging.Logger) -> None:
        self.config = config
        self.log = logger.getChild("downloader")
        self.cfg = config.downloader

    def workdir_for(self, candidate: Candidate) -> Path:
        platform = safe_name(candidate.platform, 20)
        video_id = safe_name(candidate.video_id, 60)
        return self.config.app.workdir / platform / video_id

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

        cached = self._existing(workdir)
        if cached is not None:
            self.log.info("Dung lai file da tai cho %s", candidate.key)
            return cached

        target_url = candidate.url
        if candidate.platform == "douyin":
            if not self.config.douyin.enabled:
                raise DownloadError("douyin.enabled=false trong config.")
            target_url = normalize_douyin_url(candidate.url)
            if not self.config.douyin_cookie_configured():
                self.log.warning(
                    "Chua cau hinh cookie Douyin; thu DouyinSolver/avd truoc."
                )
                media, strategy = self._try_douyin_strategy(candidate, workdir, target_url)
                if media is not None:
                    return media
                raise DownloadBlockedError(
                    f"{strategy.error or 'Douyin strategies failed'} | {strategy.attempt_text} | "
                    "Hay mo Chrome -> douyin.com -> dong Chrome, set douyin.cookies_from_browser "
                    "hoac douyin.cookies_file.",
                    status=STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED,
                    category="douyin_all_strategies_failed",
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
        if candidate.platform == "douyin":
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
            if candidate.platform == "douyin"
            else self.cfg.timeout_seconds
        )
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
            if candidate.platform == "douyin":
                message = redact_douyin_text(message, self.config)
                self.log.warning("yt-dlp cookie that bai; fallback DouyinSolver/avd.")
                media, strategy = self._try_douyin_strategy(candidate, workdir, target_url)
                if media is not None:
                    return media
                raise DownloadBlockedError(
                    redact_douyin_text(
                        f"yt-dlp: {message} | {strategy.error or ''} | {strategy.attempt_text} | "
                        "Kiem tra cookie browser/file; mo douyin.com truoc khi dong Chrome. "
                        "Neu gap DPAPI/App-Bound Encryption, export cookies.txt va set douyin.cookies_file.",
                        self.config,
                    ),
                    status=STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED,
                    category="douyin_all_strategies_failed",
                )
            raise DownloadError(f"yt-dlp that bai (exit={result.returncode}) cho {display_url}: {message}")

        media = self._existing(workdir)
        if media is None:
            tail = (result.stderr or "").strip().splitlines()[-12:]
            message = redact_secrets(" | ".join(tail))
            raise DownloadError(
                f"yt-dlp bao thanh cong nhung khong tim thay file video trong {workdir}. {message}"
            )
        self.log.info("Da tai xong: %s (%.1f MB)", media.path, Path(media.path).stat().st_size / 1024 / 1024)
        return media

    def _try_douyin_strategy(
        self,
        candidate: Candidate,
        workdir: Path,
        url: str,
    ) -> tuple[DownloadedMedia | None, DouyinResult]:
        strategy = download_douyin_via_strategies(url, workdir, self.config, self.log)
        if strategy.ok:
            self._write_douyin_info(
                candidate,
                workdir,
                strategy.path,
                strategy.metadata,
                strategy.provider,
            )
            media = self._existing(workdir)
            if media is not None:
                self.log.info("Da tai Douyin bang %s: %s", strategy.provider, media.path)
                return media, strategy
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

    def _existing(self, workdir: Path) -> DownloadedMedia | None:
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
            and p.stat().st_size > 0
        ]
        if not media_files:
            return None
        media = max(media_files, key=lambda p: p.stat().st_size)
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
