from __future__ import annotations

import json
import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .batch import (
    BatchReport,
    BatchResultItem,
    directory_size,
    parse_urls_file,
    write_batch_report,
)
from .cleanup import CleanupReport, cleanup_video
from .config import Config
from .discovery import discover_all
from .discovery.youtube import canonical_youtube_url, probe_youtube_url
from .douyin import normalize_douyin_url
from .downloader import Downloader
from .dubbing import DubbingError, dub_video
from .editor import Editor
from .errors import DownloadBlockedError, DownloadError, UploadError, WatermarkError
from .license_gate import evaluate_license
from .localizer import Localizer, sanitize_youtube_text
from .watermark import apply_watermark
from .models import (
    BLOCKED_STATUSES,
    STATUS_BLOCKED_LICENSE,
    STATUS_DOWNLOADED,
    STATUS_EDITED,
    STATUS_READY,
    STATUS_SKIPPED,
    STATUS_UPLOADED,
    TERMINAL_STATUSES,
    Candidate,
    DownloadedMedia,
    Localization,
    RunStats,
)
from .media_validation import load_cached_validation, save_validation, validate_media_file
from .state import StateDB, iso
from .subtitles import SubtitleOutcome, SubtitleSegment, load_segments_file, process_video_subtitles
from .uploader import YouTubeUploader
from .utils import derive_video_id, safe_name, truncate

INFO_KEYS = (
    "id",
    "title",
    "description",
    "uploader",
    "uploader_id",
    "channel_id",
    "duration",
    "view_count",
    "like_count",
    "upload_date",
    "timestamp",
    "license",
    "webpage_url",
    "thumbnail",
    "extractor",
    "width",
    "height",
)


class Pipeline:
    def __init__(self, config: Config, logger: logging.Logger, dry_run: bool | None = None) -> None:
        self.config = config
        self.log = logger.getChild("pipeline")
        config.ensure_directories()
        self.state = StateDB(config.state.db_path)
        self.downloader = Downloader(config, logger)
        self.editor = Editor(config, logger)
        self.localizer = Localizer(config, logger)
        self.uploader = YouTubeUploader(config, logger, dry_run=dry_run)
        self.cleanup_reports: dict[str, CleanupReport] = {}

    def close(self) -> None:
        self.state.close()

    # --------------------------------------------------------------- discovery

    def discover(self) -> list[Candidate]:
        return discover_all(self.config, self.log)

    def store(self, candidates: list[Candidate]) -> int:
        new_count = 0
        for candidate in candidates:
            if self.state.add_candidate(candidate):
                new_count += 1
        return new_count

    def run_once(self, limit: int | None = None, discover: bool = True) -> RunStats:
        stats = RunStats(started_at=iso())
        run_id = self.state.start_run()
        max_videos = max(1, limit or self.config.app.max_videos_per_run)
        try:
            oauth_error = self._oauth_error()
            if oauth_error:
                self.log.error(oauth_error)
                stats.errors.append(oauth_error)
                return stats

            if discover:
                try:
                    candidates = self.discover()
                except Exception as exc:
                    self.log.error("Discovery that bai: %s", exc)
                    stats.errors.append(f"discovery: {exc}")
                    candidates = []
                stats.discovered = len(candidates)
                stats.new = self.store(candidates)
                self.log.info("Discovery: %s video, %s moi.", stats.discovered, stats.new)

            if self._upload_limit_reached():
                self.log.warning(
                    "Da dat gioi han %s upload/ngay. Bo qua xu ly moi.",
                    self.config.youtube.daily_upload_limit,
                )
                return stats

            keys = self.state.pending_keys(max_videos, include_ready=not self.uploader.dry_run)
            self.log.info("Hang doi: %s video.", len(keys))
            for key in keys:
                result = self.process(key)
                self._count(stats, result)
                if result == "failed":
                    stats.failed += 1
                if self._upload_limit_reached():
                    self.log.warning("Cham gioi han upload trong ngay; dung pipeline.")
                    break
        finally:
            stats.finished_at = iso()
            self.state.finish_run(run_id, stats.as_dict())
            self.log.info(
                "Ket thuc: uploaded=%s blocked=%s failed=%s ready/skipped=%s",
                stats.uploaded,
                stats.blocked,
                stats.failed,
                stats.skipped,
            )
        return stats

    def run_keys(self, keys: list[str]) -> RunStats:
        stats = RunStats(started_at=iso())
        run_id = self.state.start_run()
        try:
            for key in keys:
                result = self.process(key)
                self._count(stats, result)
                if result == "failed":
                    stats.failed += 1
        finally:
            stats.finished_at = iso()
            self.state.finish_run(run_id, stats.as_dict())
        return stats

    def run_url(self, url: str, source: str = "youtube", title_override: str = "") -> RunStats:
        stats = RunStats(started_at=iso())
        run_id = self.state.start_run()
        try:
            if source == "youtube":
                return self._run_youtube_url(url, stats, title_override)
            if source == "douyin":
                url = normalize_douyin_url(url)
            candidate = Candidate(
                platform=source,
                video_id=derive_video_id(url, source),
                url=url,
                title=title_override,
            )
            stats.discovered = 1
            stats.new = int(self.state.add_candidate(candidate))
            if title_override:
                row = self.state.get(candidate.key)
                meta = dict((row or {}).get("meta") or {})
                meta["title_override"] = title_override
                self.state.update(candidate.key, meta=meta)
            oauth_error = self._oauth_error()
            if oauth_error:
                stats.errors.append(oauth_error)
                self.log.error(oauth_error)
                return stats
            result = self.process(candidate.key)
            self._count(stats, result)
            if result == "failed":
                stats.failed += 1
            return stats
        finally:
            stats.finished_at = iso()
            self.state.finish_run(run_id, stats.as_dict())

    def _run_youtube_url(
        self,
        url: str,
        stats: RunStats,
        title_override: str = "",
    ) -> RunStats:
        probe = probe_youtube_url(url, self.config, self.log)
        summary = self._probe_summary(probe)
        video_id = str(probe.get("id") or derive_video_id(url, "youtube"))
        candidate = Candidate(
            platform="youtube",
            video_id=video_id,
            url=canonical_youtube_url(str(probe.get("webpage_url") or url)),
            title=title_override or str(probe.get("title") or ""),
            author=str(probe.get("uploader") or ""),
            views=int(probe.get("view_count") or 0),
            duration=probe.get("duration"),
            raw={"probe": summary},
        )
        stats.discovered = 1
        stats.new = int(self.state.add_candidate(candidate))
        row = self.state.get(candidate.key)
        if row is not None and row["status"] in (STATUS_UPLOADED, STATUS_SKIPPED):
            self.log.info("Bo qua %s: da o trang thai %s.", candidate.key, row["status"])
            stats.skipped += 1
            return stats
        if row is not None:
            meta = dict(row.get("meta") or {})
            meta["probe"] = summary
            if title_override:
                meta["title_override"] = title_override
            self.state.update(
                candidate.key,
                title=candidate.title or row.get("title") or "",
                author=candidate.author or row.get("author") or "",
                duration=candidate.duration or row.get("duration"),
                views=candidate.views or row.get("views") or 0,
                meta=meta,
            )

        if not probe.get("ok"):
            category = str(probe.get("error_category") or "unknown")
            message = str(probe.get("extractor_error") or "Khong the truy cap video.")
            hint = str(probe.get("error_hint") or "")
            reason = message + (f" | {hint}" if hint else "")
            status = probe.get("blocked_status")
            self.log.warning("YouTube %s: %s - %s", candidate.key, category, reason)
            if status:
                self._record_block(
                    candidate,
                    str(status),
                    reason,
                    category=category,
                    metadata={"probe": summary},
                )
                self._count(stats, "blocked")
                stats.errors.append(f"{status}: {reason}")
            else:
                retryable = category == "network_error"
                self.state.fail(candidate.key, reason, retryable=retryable)
                stats.failed += 1
                stats.processed += 1
                stats.errors.append(f"{category}: {reason}")
            return stats

        row = self.state.get(candidate.key)
        if row is not None and row["status"] in BLOCKED_STATUSES and row["status"] != STATUS_BLOCKED_LICENSE:
            self.log.info("Video %s da truy cap lai duoc; mo khoa de xu ly.", candidate.key)
            self.state.reset(candidate.key)

        oauth_error = self._oauth_error()
        if oauth_error:
            self.log.error(oauth_error)
            stats.errors.append(oauth_error)
            return stats

        result = self.process(candidate.key)
        self._count(stats, result)
        if result == "failed":
            stats.failed += 1
        return stats

    def run_batch(
        self,
        urls_file: str | Path,
        source: str | None = None,
        *,
        continue_on_error: bool = True,
        stop_on_error: bool = False,
        skip_failed: bool = False,
        concurrency: int = 1,
    ) -> BatchReport:
        path = Path(urls_file)
        items, duplicates = parse_urls_file(path, source)
        report = BatchReport(
            started_at=iso(),
            source=source or "auto",
            urls_file=str(path),
            total=len(items),
            duplicates=duplicates,
        )
        concurrency = max(1, concurrency)
        if not continue_on_error:
            stop_on_error = True
        if stop_on_error and concurrency > 1:
            self.log.warning("--stop-on-error can chay tuan tu; dat concurrency=1.")
            concurrency = 1
        try:
            if concurrency > 1:
                self.log.info("Batch chay song song voi %s worker.", concurrency)
                results: list[Any] = [None] * len(items)
                with ThreadPoolExecutor(max_workers=concurrency) as executor:
                    futures = [
                        executor.submit(self._run_batch_item_worker, item, skip_failed)
                        for item in items
                    ]
                    for index, future in enumerate(futures):
                        try:
                            results[index] = future.result()
                        except Exception as exc:
                            item = items[index]
                            results[index] = (
                                BatchResultItem(
                                    item.url,
                                    item.source,
                                    item.video_id,
                                    "failed",
                                    str(exc),
                                    item.title_override,
                                ),
                                True,
                                None,
                                0,
                                0,
                            )
                for result, attempted, cleanup_report, freed, cleaned in results:
                    if attempted:
                        report.processed += 1
                    self._count_batch_status(report, result.status)
                    self._accumulate_batch_cleanup(
                        report, cleanup_report, freed, cleaned
                    )
                    report.add(result)
            else:
                for index, item in enumerate(items):
                    result, attempted, cleanup_report, freed, cleaned = self._run_batch_item(
                        item, skip_failed
                    )
                    if attempted:
                        report.processed += 1
                    self._count_batch_status(report, result.status)
                    self._accumulate_batch_cleanup(report, cleanup_report, freed, cleaned)
                    report.add(result)
                    if result.status == "failed" and stop_on_error:
                        self._mark_batch_stopped(report, items[index + 1 :])
                        break
        finally:
            report.finished_at = iso()
            write_batch_report(report, self.config)
        return report

    def _run_batch_item_worker(
        self,
        item: Any,
        skip_failed: bool,
    ) -> tuple[BatchResultItem, bool, CleanupReport | None, int, int]:
        worker = Pipeline(self.config, self.log, dry_run=self.uploader.dry_run)
        try:
            return worker._run_batch_item(item, skip_failed)
        finally:
            worker.close()

    def _run_batch_item(
        self,
        item: Any,
        skip_failed: bool,
    ) -> tuple[BatchResultItem, bool, CleanupReport | None, int, int]:
        key = f"{item.source}:{item.video_id}"
        row = self.state.get(key)
        skip_reason = self._batch_skip_reason(row, skip_failed=skip_failed)
        if skip_reason:
            return (
                BatchResultItem(
                    item.url,
                    item.source,
                    item.video_id,
                    "skipped",
                    skip_reason,
                    item.title_override,
                ),
                False,
                None,
                0,
                0,
            )

        workdir = self.config.app.workdir / safe_name(item.source, 20) / safe_name(
            item.video_id, 60
        )
        before_size = directory_size(workdir)
        stats: RunStats | None = None
        try:
            stats = self.run_url(item.url, item.source, title_override=item.title_override)
        except Exception as exc:
            self.log.error("Batch item %s loi: %s", key, exc)
            return (
                BatchResultItem(
                    item.url,
                    item.source,
                    item.video_id,
                    "failed",
                    str(exc),
                    item.title_override,
                ),
                True,
                None,
                0,
                0,
            )

        row = self.state.get(key)
        status = self._batch_status(row)
        reason = str((row or {}).get("error") or "")
        if not reason and stats is not None and stats.errors:
            reason = str(stats.errors[-1])
        cleanup_report = self.cleanup_reports.pop(key, None)
        after_size = directory_size(workdir)
        freed = 0
        cleaned = 0
        if cleanup_report is not None:
            freed = cleanup_report.freed_bytes
            cleaned = cleanup_report.videos_cleaned
        elif after_size < before_size:
            freed = before_size - after_size
            cleaned = 1
        return (
            BatchResultItem(
                item.url,
                item.source,
                item.video_id,
                status,
                reason,
                item.title_override,
            ),
            True,
            cleanup_report,
            freed,
            cleaned,
        )

    @staticmethod
    def _count_batch_status(report: BatchReport, status: str) -> None:
        if status == "uploaded":
            report.uploaded += 1
        elif status == "ready":
            report.ready += 1
        elif status == "blocked_license":
            report.blocked_license += 1
        elif status == "blocked_other":
            report.blocked_other += 1
        elif status == "failed":
            report.failed += 1
        elif status == "skipped":
            report.skipped += 1
        else:
            report.failed += 1

    @staticmethod
    def _accumulate_batch_cleanup(
        report: BatchReport,
        cleanup_report: CleanupReport | None,
        freed: int,
        cleaned: int,
    ) -> None:
        report.cleanup_freed_bytes += freed
        report.cleanup_videos += cleaned

    def _batch_skip_reason(self, row: dict[str, Any] | None, *, skip_failed: bool = False) -> str:
        if row is None:
            return ""
        status = row.get("status")
        if status == STATUS_UPLOADED:
            return "already uploaded"
        if status in BLOCKED_STATUSES:
            return f"already {status}"
        if status == STATUS_SKIPPED:
            return "already skipped"
        if status == STATUS_READY and self.uploader.dry_run:
            return "already dry-run"
        if status == "failed" and skip_failed:
            return "failed (skip-failed)"
        return ""

    def _batch_status(self, row: dict[str, Any] | None) -> str:
        if row is None:
            return "failed"
        status = str(row.get("status") or "")
        if status == STATUS_UPLOADED:
            return "uploaded"
        if status == STATUS_READY:
            return "ready" if self.uploader.dry_run else "failed"
        if status == STATUS_BLOCKED_LICENSE:
            return "blocked_license"
        if status in BLOCKED_STATUSES:
            return "blocked_other"
        if status == STATUS_SKIPPED:
            return "skipped"
        if status == "failed":
            return "failed"
        return "failed"

    @staticmethod
    def _mark_batch_stopped(report: BatchReport, remaining: list[Any]) -> None:
        for item in remaining:
            report.skipped += 1
            report.add(
                BatchResultItem(
                    item.url,
                    item.source,
                    item.video_id,
                    "skipped",
                    "stopped_on_error",
                    item.title_override,
                )
            )

    def _oauth_error(self) -> str | None:
        if self.uploader.dry_run:
            return None
        token = self.config.youtube.token_file
        if token is None or not token.is_file():
            return (
                "youtube.dry_run=false nhung chua co token OAuth. "
                "Chay 'python -m cn2yt auth' hoac bat dry_run de chay thu."
            )
        return None

    @staticmethod
    def _probe_summary(probe: dict[str, Any]) -> dict[str, Any]:
        keys = (
            "ok",
            "id",
            "title",
            "uploader",
            "duration",
            "availability",
            "is_live",
            "requires_login",
            "is_private",
            "is_age_restricted",
            "webpage_url",
            "error_category",
            "extractor_error",
            "blocked_status",
            "license",
            "view_count",
        )
        return {key: probe.get(key) for key in keys}

    def _record_block(
        self,
        candidate: Candidate,
        status: str,
        reason: str,
        *,
        category: str = "",
        metadata: dict[str, Any] | None = None,
        reason_code: str | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.state.block(
            candidate.key,
            status,
            reason,
            category=category,
            reason_code=reason_code,
            attempts=attempts,
        )
        if not self.uploader.dry_run:
            return
        row = self.state.get(candidate.key) or {}
        source = self._source_info(candidate, row)
        try:
            self.uploader.write_block_manifest(source, status, reason, metadata or {})
        except OSError as exc:
            self.log.warning("Khong ghi duoc block manifest: %s", exc)

    @staticmethod
    def _source_info(candidate: Candidate, row: dict[str, Any]) -> dict[str, Any]:
        url = canonical_youtube_url(candidate.url) if candidate.platform == "youtube" else candidate.url
        return {
            "platform": candidate.platform,
            "video_id": candidate.video_id,
            "url": url,
            "title": row.get("title") or candidate.title,
            "uploader": row.get("author") or candidate.author,
            "license": row.get("license") or "",
        }

    @staticmethod
    def _count(stats: RunStats, result: str) -> None:
        if result == "uploaded":
            stats.uploaded += 1
            stats.processed += 1
        elif result == "blocked":
            stats.blocked += 1
            stats.processed += 1
        elif result == "failed":
            stats.processed += 1
        elif result == "ready":
            stats.processed += 1
        elif result == "skipped":
            stats.skipped += 1

    def _upload_limit_reached(self) -> bool:
        if self.uploader.dry_run:
            return False
        limit = self.config.youtube.daily_upload_limit
        return limit > 0 and self.state.uploads_today() >= limit

    # ---------------------------------------------------------------- process

    def process(self, video_key: str) -> str:
        row = self.state.get(video_key)
        if row is None:
            self.log.error("Khong co video trong DB: %s", video_key)
            return "skipped"
        if row["status"] in TERMINAL_STATUSES:
            return "skipped"

        candidate = Candidate(
            platform=row["platform"],
            video_id=row["video_id"],
            url=row["source_url"],
            title=row["title"],
            author=row["author"],
            author_id=row["author_id"],
            views=int(row["views"] or 0),
            duration=row["duration"],
        )
        workdir = self.downloader.workdir_for(candidate)
        workdir.mkdir(parents=True, exist_ok=True)
        meta: dict[str, Any] = dict(row["meta"] or {})
        info: dict[str, Any] = dict(meta.get("info") or {})

        self.log.info("=== Xu ly %s (%s) ===", video_key, row["status"])
        try:
            guard = self._pre_download_guard(candidate, row, meta)
            if guard is not None:
                return guard

            media = self._ensure_download(row, candidate, info, meta)
            info = media.info or info
            if info:
                meta["info"] = self._trim_info(info)

            decision = evaluate_license(
                candidate,
                info,
                self.config.legal,
                manual_override=bool(row["license_override"]),
                logger=self.log,
            )
            self.state.update(video_key, license=decision.license_label)
            if not decision.allowed:
                self.log.warning("Chan %s: %s", video_key, decision.reason)
                self._record_block(
                    candidate,
                    STATUS_BLOCKED_LICENSE,
                    decision.reason,
                    category="license",
                    metadata={"probe": meta.get("probe"), "info": meta.get("info")},
                )
                return "blocked"

            edited_path = self._ensure_edited(row, media, workdir, meta)
            edited_path = self._ensure_subtitles(
                candidate, edited_path, workdir, meta
            )
            edited_path = self._ensure_dubbing(candidate, edited_path, workdir, meta)
            edited_path = self._ensure_watermark(candidate, edited_path, workdir, meta)
            localization = self._ensure_localized(
                row, candidate, info, decision.license_label, meta, edited_path
            )
            localization = self._apply_title_override(localization, meta)

            row = self.state.get(video_key) or row
            meta = dict(row["meta"] or {})
            meta["localization"] = self._localization_dict(localization)

            if self.uploader.dry_run:
                if meta.get("dry_run_done"):
                    self.state.set_ready(video_key, edited_path=edited_path, meta=meta)
                    return "skipped"
                result = self.uploader.upload(
                    localization,
                    Path(edited_path),
                    Path(row["thumbnail_path"]) if row.get("thumbnail_path") else None,
                    source=self._source_info(candidate, row),
                    subtitles=meta.get("subtitles"),
                    dubbing=meta.get("dubbing"),
                )
                meta["dry_run_done"] = True
                meta["dry_run_result"] = {"video_id": result.video_id}
                cleanup_report = self._run_cleanup(
                    candidate,
                    row,
                    edited_path,
                    workdir,
                    localization,
                    result,
                    meta,
                    dry_run=True,
                )
                if cleanup_report and cleanup_report.final_video:
                    edited_path = cleanup_report.final_video
                self.state.set_ready(video_key, edited_path=edited_path, meta=meta)
                self.log.info("[DRY-RUN] %s san sang; chua dang that.", video_key)
                return "ready"

            if self._upload_limit_reached():
                self.state.set_ready(video_key, edited_path=edited_path, meta=meta)
                self.log.warning("Gioi han upload/ngay da dat; giu %s o trang thai ready.", video_key)
                return "ready"

            result = self.uploader.upload(
                localization,
                Path(edited_path),
                Path(row["thumbnail_path"]) if row.get("thumbnail_path") else None,
                source=self._source_info(candidate, row),
                subtitles=meta.get("subtitles"),
                dubbing=meta.get("dubbing"),
            )
            if result.dry_run:
                meta["dry_run_done"] = True
                meta["dry_run_result"] = {"video_id": result.video_id}
                cleanup_report = self._run_cleanup(
                    candidate,
                    row,
                    edited_path,
                    workdir,
                    localization,
                    result,
                    meta,
                    dry_run=True,
                )
                if cleanup_report and cleanup_report.final_video:
                    edited_path = cleanup_report.final_video
                self.state.set_ready(video_key, edited_path=edited_path, meta=meta)
                return "ready"

            self.state.set_uploaded(video_key, result.video_id, result.url)
            row = self.state.get(video_key) or row
            meta = dict(row["meta"] or {})
            cleanup_report = self._run_cleanup(
                candidate,
                row,
                edited_path,
                workdir,
                localization,
                result,
                meta,
                dry_run=False,
            )
            if cleanup_report is None:
                self._finalize(candidate, edited_path, workdir)
            elif cleanup_report.final_video:
                edited_path = cleanup_report.final_video
            self.log.info("Hoan tat %s -> %s", video_key, result.url)
            return "uploaded"

        except UploadError as exc:
            self.log.error("Upload %s that bai: %s", video_key, exc)
            self.state.fail(video_key, f"upload: {exc}", retryable=exc.retryable)
            return "failed"
        except DownloadBlockedError as exc:
            self.log.warning(
                "Chan %s [%s/%s]: %s",
                video_key,
                exc.category,
                getattr(exc, "reason_code", ""),
                exc,
            )
            self._record_block(
                candidate,
                exc.status,
                str(exc),
                category=exc.category,
                metadata={"probe": meta.get("probe"), "info": meta.get("info")},
                reason_code=getattr(exc, "reason_code", "") or None,
                attempts=getattr(exc, "attempts", None),
            )
            return "blocked"
        except DownloadError as exc:
            self.log.error("Tai %s that bai: %s", video_key, exc)
            self.state.fail(
                video_key,
                str(exc),
                retryable=getattr(exc, "retryable", True),
                reason_code=getattr(exc, "reason_code", "") or None,
                attempts=getattr(exc, "attempts", None),
            )
            return "failed"
        except WatermarkError as exc:
            self.log.error("Watermark %s that bai: %s", video_key, exc)
            self.state.fail(
                video_key,
                f"watermark: {exc}",
                retryable=True,
                reason_code="failed_watermark",
            )
            return "failed"
        except Exception as exc:
            reason_code = (
                "failed_dubbing"
                if exc.__class__.__name__ == "DubbingError"
                else "failed_processing"
            )
            self.log.error("Xu ly %s that bai: %s", video_key, exc, exc_info=self.log.isEnabledFor(logging.DEBUG))
            self.state.fail(video_key, str(exc), retryable=True, reason_code=reason_code)
            return "failed"

    def _pre_download_guard(
        self,
        candidate: Candidate,
        row: dict[str, Any],
        meta: dict[str, Any],
    ) -> str | None:
        if candidate.platform != "youtube":
            return None

        probe = meta.get("probe")
        if not isinstance(probe, dict) or not probe.get("ok"):
            result = probe_youtube_url(candidate.url, self.config, self.log)
            probe = self._probe_summary(result)
            meta["probe"] = probe
            self.state.update(candidate.key, meta=meta)
            if not result.get("ok"):
                category = str(result.get("error_category") or "unknown")
                message = str(result.get("extractor_error") or "Khong the truy cap video.")
                hint = str(result.get("error_hint") or "")
                reason = message + (f" | {hint}" if hint else "")
                status = result.get("blocked_status")
                if status:
                    self._record_block(
                        candidate,
                        str(status),
                        reason,
                        category=category,
                        metadata={"probe": probe},
                    )
                    return "blocked"
                self.state.fail(
                    candidate.key,
                    reason,
                    retryable=category == "network_error",
                )
                return "failed"

        self.state.update(
            candidate.key,
            title=str(probe.get("title") or candidate.title or row.get("title") or ""),
            author=str(probe.get("uploader") or candidate.author or row.get("author") or ""),
            duration=probe.get("duration") or candidate.duration or row.get("duration"),
            views=int(probe.get("view_count") or candidate.views or row.get("views") or 0),
            meta=meta,
        )

        probe_info = {
            "title": probe.get("title") or candidate.title,
            "uploader": probe.get("uploader") or candidate.author,
            "license": probe.get("license") or "",
            "webpage_url": probe.get("webpage_url") or candidate.url,
        }
        decision = evaluate_license(
            candidate,
            probe_info,
            self.config.legal,
            manual_override=bool(row.get("license_override")),
            logger=self.log,
        )
        self.state.update(candidate.key, license=decision.license_label)
        if not decision.allowed:
            self.log.warning("Chan %s truoc khi tai: %s", candidate.key, decision.reason)
            self._record_block(
                candidate,
                STATUS_BLOCKED_LICENSE,
                decision.reason,
                category="license",
                metadata={"probe": probe},
            )
            return "blocked"
        return None

    def _validate_douyin_source(self, path: Any) -> dict[str, Any]:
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

    def _ensure_download(
        self,
        row: dict[str, Any],
        candidate: Candidate,
        info: dict[str, Any],
        meta: dict[str, Any],
    ) -> DownloadedMedia:
        edited_path = row.get("edited_path")
        if edited_path and Path(edited_path).is_file() and meta.get("localization"):
            self.log.info("Dung lai video final da cleanup: %s", edited_path)
            return DownloadedMedia(
                path=str(edited_path),
                info_path=None,
                thumbnail_path=row.get("thumbnail_path"),
                info=info,
            )

        local_path = row.get("local_path")
        if local_path and Path(local_path).is_file():
            if candidate.platform == "douyin":
                cached_validation = self._validate_douyin_source(local_path)
                if not cached_validation.get("valid"):
                    self.log.warning(
                        "Bo qua local_path khong hop le cho %s: %s",
                        candidate.key,
                        cached_validation.get("reason"),
                    )
                    local_path = None
            if local_path:
                self.log.info("Dung lai video da tai: %s", local_path)
                if not info:
                    info = self._read_cached_info(candidate)
                return DownloadedMedia(
                    path=str(local_path),
                    info_path=None,
                    thumbnail_path=row.get("thumbnail_path"),
                    info=info,
                )

        media = self.downloader.download(candidate)
        if candidate.platform == "douyin":
            validation = self._validate_douyin_source(media.path)
            if not validation.get("valid"):
                raise DownloadError(
                    f"Source Douyin khong hop le: {validation.get('reason_code')} — {validation.get('reason')}",
                    reason_code=str(validation.get("reason_code") or "download_media_invalid"),
                    attempts=[{"strategy": "source_validation", "outcome": "failed", "ok": False, "reason_code": validation.get("reason_code"), "error_summary": validation.get("reason")}],
                    retryable=True,
                )
        info = media.info or {}
        meta["info"] = self._trim_info(info)
        self.state.update(
            candidate.key,
            status=STATUS_DOWNLOADED,
            local_path=media.path,
            thumbnail_path=media.thumbnail_path,
            title=str(info.get("title") or candidate.title or ""),
            author=str(info.get("uploader") or candidate.author or ""),
            author_id=str(info.get("uploader_id") or info.get("channel_id") or candidate.author_id or ""),
            views=int(info.get("view_count") or candidate.views or 0),
            duration=info.get("duration") or candidate.duration,
            meta=meta,
        )
        return media

    def _ensure_edited(
        self,
        row: dict[str, Any],
        media: DownloadedMedia,
        workdir: Path,
        meta: dict[str, Any],
    ) -> str:
        edited_path = row.get("edited_path")
        if edited_path and Path(edited_path).is_file():
            self.log.info("Dung lai video da xu ly: %s", edited_path)
            return str(edited_path)

        source = Path(media.path)
        probe = self.editor.probe(source)
        result = self.editor.edit(source, workdir, probe)
        meta["edit_filters"] = result.applied_filters
        self.state.update(
            row["video_key"],
            status=STATUS_EDITED,
            edited_path=result.path,
            duration=result.duration or probe.duration,
            meta=meta,
        )
        return result.path

    def _ensure_subtitles(
        self,
        candidate: Candidate,
        edited_path: str,
        workdir: Path,
        meta: dict[str, Any],
    ) -> str:
        if not self.config.subtitles.enabled:
            return edited_path
        existing = meta.get("subtitles")
        if (
            isinstance(existing, dict)
            and existing.get("translation_status") == "ok"
            and meta.get("subtitled_path")
            and Path(str(meta["subtitled_path"])).is_file()
        ):
            self.log.info("Dung lai video da burn phu de dich: %s", meta["subtitled_path"])
            return str(meta["subtitled_path"])
        self.log.info("Bat dau OCR/dich phu de cho %s", candidate.key)
        try:
            outcome: SubtitleOutcome = process_video_subtitles(
                Path(edited_path),
                workdir,
                self.config,
                self.localizer,
                logger=self.log,
            )
        except Exception as exc:
            self.log.error("Xu ly phu de that bai: %s", exc)
            meta["subtitles"] = {
                "mode": "hardsub_ocr",
                "source_language": "zh",
                "target_language": self.config.subtitles.target_language,
                "segments_count": 0,
                "translation_provider": "none",
                "translation_status": "failed",
                "mask_mode": self.config.subtitles.mask_mode,
                "error": str(exc)[:500],
            }
            return edited_path
        meta["subtitles"] = outcome.info
        meta["subtitled_path"] = outcome.path
        if outcome.segments:
            meta["subtitle_segments"] = [segment.as_dict() for segment in outcome.segments]
        if outcome.path != edited_path:
            self.state.update(
                candidate.key,
                status=STATUS_EDITED,
                edited_path=outcome.path,
                meta=meta,
            )
            self.log.info("Video da burn phu de dich: %s", outcome.path)
            return outcome.path
        self.state.update(candidate.key, meta=meta)
        return edited_path

    def _ensure_dubbing(
        self,
        candidate: Candidate,
        edited_path: str,
        workdir: Path,
        meta: dict[str, Any],
    ) -> str:
        if not self.config.dubbing.enabled:
            return edited_path
        existing = meta.get("dubbing")
        if (
            isinstance(existing, dict)
            and existing.get("status") == "ok"
            and meta.get("dubbed_path")
            and Path(str(meta["dubbed_path"])).is_file()
        ):
            self.log.info("Dung lai video da long tieng: %s", meta["dubbed_path"])
            return str(meta["dubbed_path"])

        segments: list[SubtitleSegment] = []
        stored = meta.get("subtitle_segments")
        if isinstance(stored, list):
            for item in stored:
                if not isinstance(item, dict):
                    continue
                segments.append(
                    SubtitleSegment(
                        start_ms=int(item.get("start_ms") or 0),
                        end_ms=int(item.get("end_ms") or 0),
                        text_src=str(item.get("text_src") or ""),
                        text_translated=str(item.get("text_translated") or ""),
                        confidence=float(item.get("confidence") or 0.0),
                        effective_start_ms=(
                            int(item["effective_start_ms"])
                            if item.get("effective_start_ms") is not None
                            else None
                        ),
                        effective_end_ms=(
                            int(item["effective_end_ms"])
                            if item.get("effective_end_ms") is not None
                            else None
                        ),
                        speaker_id=str(item.get("speaker_id") or ""),
                        speaker_confidence=float(item.get("speaker_confidence") or 0.0),
                        voice_id=str(item.get("voice_id") or ""),
                    )
                )
        if not segments:
            segments_path = workdir / "segments.json"
            if segments_path.is_file():
                try:
                    segments = load_segments_file(segments_path)
                except Exception as exc:
                    self.log.warning("Khong doc duoc segments.json: %s", exc)
        if not segments:
            target_srt = workdir / f"subs.{self.config.subtitles.target_language}.srt"
            if target_srt.is_file():
                try:
                    segments = load_segments_file(target_srt)
                except Exception as exc:
                    self.log.warning("Khong doc duoc SRT dich: %s", exc)
        if not any((segment.text_translated or "").strip() for segment in segments):
            meta["dubbing"] = {
                "enabled": True,
                "provider": self.config.dubbing.provider,
                "voice": self.config.dubbing.voice,
                "audio_mode": self.config.dubbing.audio_mode,
                "segments_count": 0,
                "status": "no_segments",
            }
            self.log.warning("Bo qua dubbing: khong co segment tieng Viet.")
            return edited_path

        output = Path(edited_path).with_name(
            Path(edited_path).stem + self.config.dubbing.output_suffix + ".mp4"
        )
        self.log.info("Bat dau long tieng: %s -> %s", edited_path, output)
        existing_mapping: dict[str, Any] | None = None
        if isinstance(existing, dict):
            candidate_map = existing.get("voice_mapping") or existing.get("speaker_voice_mapping")
            if isinstance(candidate_map, dict) and candidate_map.get("speakers"):
                existing_mapping = candidate_map
        try:
            report = dub_video(
                Path(edited_path),
                segments,
                self.config,
                output_path=output,
                workdir=workdir / "dubbing",
                logger=self.log,
                video_id=candidate.video_id,
                existing_voice_mapping=existing_mapping,
            )
        except DubbingError as exc:
            self.log.error("Long tieng that bai: %s", exc)
            meta["dubbing"] = {
                "enabled": True,
                "provider": self.config.dubbing.provider,
                "voice": self.config.dubbing.voice,
                "audio_mode": self.config.dubbing.audio_mode,
                "segments_count": 0,
                "status": "failed",
                "error": str(exc)[:500],
            }
            self.state.update(candidate.key, meta=meta)
            raise
        except Exception as exc:
            self.log.error("Long tieng that bai: %s", exc)
            meta["dubbing"] = {
                "enabled": True,
                "provider": self.config.dubbing.provider,
                "voice": self.config.dubbing.voice,
                "audio_mode": self.config.dubbing.audio_mode,
                "segments_count": 0,
                "status": "failed",
                "error": str(exc)[:500],
            }
            self.state.update(candidate.key, meta=meta)
            raise DubbingError(str(exc)) from exc
        meta["dubbing"] = report.as_dict()
        if report.output:
            meta["dubbed_path"] = report.output
        if report.status in ("failed", "partial"):
            self.state.update(candidate.key, meta=meta)
            raise DubbingError(
                "Long tieng chua hoan tat (status=%s, failed=%s); se thu lai tu cache."
                % (report.status, len(report.failed_phrases))
            )
        if report.status == "ok" and report.output:
            self.state.update(
                candidate.key,
                status=STATUS_EDITED,
                edited_path=report.output,
                meta=meta,
            )
            return report.output
        self.state.update(candidate.key, meta=meta)
        return edited_path

    def _ensure_watermark(
        self,
        candidate: Candidate,
        edited_path: str,
        workdir: Path,
        meta: dict[str, Any],
    ) -> str:
        wm_cfg = self.config.watermark
        if not wm_cfg.enabled:
            meta["watermark"] = {"enabled": False, "applied": False}
            return edited_path
        existing = meta.get("watermark")
        if (
            isinstance(existing, dict)
            and existing.get("applied")
            and existing.get("output_path")
            and Path(str(existing["output_path"])).is_file()
        ):
            self.log.info("Dung lai video da watermark: %s", existing["output_path"])
            return str(existing["output_path"])
        source = Path(edited_path)
        output = source.with_name(source.stem + "_wm.mp4")
        self.log.info("Bat dau render watermark: %s -> %s", source, output)
        try:
            report = apply_watermark(
                source,
                output,
                wm_cfg,
                workdir=workdir,
                logger=self.log,
                ffmpeg_path=self.config.editor.ffmpeg_path,
                ffprobe_path=self.config.editor.ffprobe_path,
            )
        except WatermarkError as exc:
            self.log.error("Render watermark that bai: %s", exc)
            meta["watermark"] = {
                "enabled": True,
                "applied": False,
                "error": str(exc)[:500],
            }
            self.state.update(candidate.key, meta=meta)
            raise
        meta["watermark"] = {**report, "applied": True, "output_path": str(output)}
        self.state.update(
            candidate.key,
            status=STATUS_EDITED,
            edited_path=str(output),
            meta=meta,
        )
        return str(output)

    def _ensure_localized(
        self,
        row: dict[str, Any],
        candidate: Candidate,
        info: dict[str, Any],
        license_label: str,
        meta: dict[str, Any],
        edited_path: str,
    ) -> Localization:
        cached = meta.get("localization")
        if isinstance(cached, dict) and cached.get("title"):
            self.log.info("Dung lai ban dich da luu.")
            return Localization(
                title=str(cached.get("title") or ""),
                description=str(cached.get("description") or ""),
                tags=[str(t) for t in cached.get("tags") or []],
                hashtags=[str(t) for t in cached.get("hashtags") or []],
                language=str(cached.get("language") or self.config.localizer.target_language),
                translation_provider=str(cached.get("translation_provider") or "unknown"),
                translation_status=str(cached.get("translation_status") or "ok"),
                translation_target_language=str(
                    cached.get("translation_target_language")
                    or cached.get("language")
                    or self.config.localizer.target_language
                ),
                translation_warnings=[
                    str(w) for w in cached.get("translation_warnings") or []
                ],
            )

        localization = self.localizer.localize(candidate, info, license_label)
        meta["localization"] = self._localization_dict(localization)
        self.state.set_ready(candidate.key, edited_path=edited_path, meta=meta)
        return localization

    def _read_cached_info(self, candidate: Candidate) -> dict[str, Any]:
        workdir = self.downloader.workdir_for(candidate)
        for path in sorted(workdir.glob("*.info.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            if isinstance(data, dict):
                return self._trim_info(data)
        return {}

    @staticmethod
    def _localization_dict(localization: Localization) -> dict[str, Any]:
        return {
            "title": localization.title,
            "description": localization.description,
            "tags": localization.tags,
            "hashtags": localization.hashtags,
            "language": localization.language,
            "translation_provider": localization.translation_provider,
            "translation_status": localization.translation_status,
            "translation_target_language": localization.translation_target_language,
            "translation_warnings": localization.translation_warnings,
        }

    def _apply_title_override(
        self,
        localization: Localization,
        meta: dict[str, Any],
    ) -> Localization:
        override = str(meta.get("title_override") or "").strip()
        if not override:
            return localization
        title = truncate(
            sanitize_youtube_text(override),
            self.config.localizer.max_title_length,
            "",
        )
        if not title:
            return localization
        return Localization(
            title=title,
            description=localization.description,
            tags=localization.tags,
            hashtags=localization.hashtags,
            language=localization.language,
            translation_provider=localization.translation_provider,
            translation_status=localization.translation_status,
            translation_target_language=localization.translation_target_language,
            translation_warnings=localization.translation_warnings,
        )

    def _cleanup_policy_applies(self, dry_run: bool) -> bool:
        config = self.config.cleanup
        if not config.enabled:
            return False
        if config.mode == "after_success":
            return True
        if config.mode == "after_dry_run":
            return dry_run
        return False

    def _run_cleanup(
        self,
        candidate: Candidate,
        row: dict[str, Any],
        edited_path: str,
        workdir: Path,
        localization: Localization,
        upload_result: Any,
        meta: dict[str, Any],
        *,
        dry_run: bool,
    ) -> CleanupReport | None:
        if not self._cleanup_policy_applies(dry_run):
            return None
        current_row = self.state.get(candidate.key) or row
        report = cleanup_video(
            candidate.platform,
            candidate.video_id,
            self.config.cleanup,
            workdir=workdir,
            edited_path=edited_path,
            metadata=self._localization_dict(localization),
            source_info=self._source_info(candidate, current_row),
            upload_result=upload_result,
            subtitles=meta.get("subtitles"),
            dubbing=meta.get("dubbing"),
            watermark=meta.get("watermark"),
            dry_run=False,
        )
        self.cleanup_reports[candidate.key] = report
        meta["cleanup"] = report.as_dict()
        if report.errors:
            for error in report.errors:
                self.log.warning("Cleanup %s: %s", candidate.key, error)
        if report.final_video:
            self.state.update(
                candidate.key,
                edited_path=report.final_video,
                local_path=None,
                thumbnail_path=report.thumbnail_path,
                meta=meta,
            )
        if report.deleted_files or not workdir.exists():
            self.state.mark_cleaned(candidate.key)
        self.log.info(
            "Cleanup %s: freed=%.1f MB, deleted=%s, final=%s",
            candidate.key,
            report.freed_bytes / 1024 / 1024,
            len(report.deleted_files),
            report.final_video,
        )
        return report

    def _finalize(self, candidate: Candidate, edited_path: str, workdir: Path) -> None:
        if self.config.cleanup.configured:
            return
        library_path = (
            self.config.app.library_dir
            / safe_name(candidate.platform, 20)
            / f"{safe_name(candidate.video_id, 60)}.mp4"
        )
        source = Path(edited_path)
        try:
            if source.is_file():
                library_path.parent.mkdir(parents=True, exist_ok=True)
                if source.resolve() != library_path.resolve():
                    shutil.copy2(source, library_path)
                self.state.update(candidate.key, edited_path=str(library_path))
        except OSError as exc:
            self.log.warning("Khong luu duoc ban sao vao library: %s", exc)

        if self.config.app.cleanup_after_upload and not self.config.app.keep_source:
            shutil.rmtree(workdir, ignore_errors=True)
            self.state.update(candidate.key, local_path=None, thumbnail_path=None)
            self.log.debug("Da don dep workdir: %s", workdir)

    @staticmethod
    def _trim_info(info: dict[str, Any]) -> dict[str, Any]:
        trimmed: dict[str, Any] = {}
        for key in INFO_KEYS:
            value = info.get(key)
            if value not in (None, "", [], {}):
                trimmed[key] = value
        return trimmed
