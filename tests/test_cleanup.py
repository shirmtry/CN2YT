from __future__ import annotations

import json
import logging
from pathlib import Path

import cv2
import numpy as np

from cn2yt.cleanup import build_youtube_metadata, cleanup_video
from cn2yt.config import Config
from cn2yt.editor import MediaProbe
from cn2yt.models import (
    STATUS_READY,
    STATUS_UPLOADED,
    Candidate,
    DownloadedMedia,
    EditResult,
    Localization,
    UploadResult,
)
from cn2yt.orchestrator import Pipeline
from cn2yt.utils import safe_name

ALLOWED = "Creative Commons Attribution license (reuse allowed)"


def make_config(
    tmp_path: Path,
    *,
    mode: str = "after_dry_run",
    delete_thumb: bool = False,
    enabled: bool = True,
) -> Config:
    raw = {
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "discovery": {"keywords": ["x"]},
        "localizer": {"translator": "none", "hashtags": {"mode": "none", "count": 0}},
        "youtube": {
            "dry_run": False,
            "client_secret_file": str(tmp_path / "client.json"),
            "token_file": str(tmp_path / "token.json"),
        },
        "legal": {"require_license": True, "allowlisted_licenses": [ALLOWED]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "cleanup": {
            "enabled": enabled,
            "mode": mode,
            "keep_final_in": str(tmp_path / "final"),
            "delete_thumbnail_source": delete_thumb,
            "retention_days": 0,
        },
    }
    return Config.from_dict(raw)


class FakeDownloader:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.calls = 0

    def workdir_for(self, candidate: Candidate) -> Path:
        return self.config.app.workdir / safe_name(candidate.platform) / safe_name(candidate.video_id)

    def download(self, candidate: Candidate) -> DownloadedMedia:
        self.calls += 1
        workdir = self.workdir_for(candidate)
        workdir.mkdir(parents=True, exist_ok=True)
        raw = workdir / "raw.mp4"
        writer = cv2.VideoWriter(
            str(raw), cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 90)
        )
        for index in range(12):
            frame = np.full((90, 160, 3), (30 + index * 5, 80, 140), dtype=np.uint8)
            writer.write(frame)
        writer.release()
        thumbnail = workdir / "cover.jpg"
        thumbnail.write_bytes(b"thumb" * 10)
        (workdir / "raw.info.json").write_text("{}", encoding="utf-8")
        (workdir / "sub.srt").write_text("1", encoding="utf-8")
        (workdir / "partial.part").write_bytes(b"partial")
        info = {
            "title": "Video gốc",
            "description": "Mô tả",
            "uploader": "Tác giả",
            "license": ALLOWED,
            "webpage_url": candidate.url,
            "duration": 10,
            "view_count": 100,
        }
        return DownloadedMedia(
            path=str(raw), info_path=None, thumbnail_path=str(thumbnail), info=info
        )


class FakeEditor:
    def probe(self, path: Path) -> MediaProbe:
        return MediaProbe(width=1280, height=720, duration=10.0, has_video=True, has_audio=True)

    def edit(self, source: Path, workdir: Path, probe: MediaProbe | None = None) -> EditResult:
        output = workdir / "edited.mp4"
        output.write_bytes(source.read_bytes() + b"-edited")
        return EditResult(path=str(output), duration=10.0, applied_filters=["scale"])


class FakeLocalizer:
    def localize(self, candidate: Candidate, info: dict, license_label: str = "") -> Localization:
        return Localization(
            title="Tiêu đề đã dịch",
            description="Mô tả đã dịch\n\n#demo",
            tags=["demo"],
            hashtags=["demo"],
            language="vi",
            translation_provider="test-provider",
            translation_status="ok",
        )


class FakeUploader:
    def __init__(self, dry_run: bool) -> None:
        self.dry_run = dry_run
        self.calls = 0
        self.localizations: list[Localization] = []
        self.block_manifests = []

    def upload(self, localization, video_path, thumbnail_path=None, source=None, subtitles=None, dubbing=None) -> UploadResult:
        self.calls += 1
        self.localizations.append(localization)
        if self.dry_run:
            return UploadResult(video_id="dryrun-1", url="", dry_run=True)
        return UploadResult(video_id="ytid123", url="https://youtu.be/ytid123", dry_run=False)

    def write_block_manifest(self, *args, **kwargs) -> Path:
        self.block_manifests.append((args, kwargs))
        return Path("blocked.json")


def build_pipeline(
    tmp_path: Path,
    *,
    dry_run: bool,
    mode: str,
    delete_thumb: bool = False,
    cleanup_enabled: bool = True,
) -> Pipeline:
    config = make_config(
        tmp_path,
        mode=mode,
        delete_thumb=delete_thumb,
        enabled=cleanup_enabled,
    )
    pipeline = Pipeline(config, logging.getLogger("test"), dry_run=dry_run)
    pipeline.downloader = FakeDownloader(config)  # type: ignore[assignment]
    pipeline.editor = FakeEditor()  # type: ignore[assignment]
    pipeline.localizer = FakeLocalizer()  # type: ignore[assignment]
    pipeline.uploader = FakeUploader(dry_run)  # type: ignore[assignment]
    return pipeline

def candidate(video_id: str = "123") -> Candidate:
    return Candidate(
        platform="douyin",
        video_id=video_id,
        url=f"https://www.douyin.com/video/{video_id}",
        title="Video gốc",
    )


def test_after_dry_run_moves_final_and_deletes_work(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True, mode="after_dry_run")
    item = candidate()
    try:
        pipeline.state.add_candidate(item)
        assert pipeline.process(item.key) == "ready"
        row = pipeline.state.get(item.key)
        assert row is not None
        assert row["status"] == STATUS_READY
        assert row["cleaned_at"]
        workdir = pipeline.downloader.workdir_for(item)
        final = tmp_path / "final" / "douyin" / "123"
        assert not workdir.exists()
        assert (final / "edited.mp4").is_file()
        assert (final / "youtube_metadata.json").is_file()
        assert (final / "source_info.json").is_file()
        assert (final / "thumbnail.jpg").is_file()
        metadata = json.loads((final / "youtube_metadata.json").read_text(encoding="utf-8"))
        assert metadata["title"] == "Tiêu đề đã dịch"
        assert metadata["tags"] == ["demo"]
        assert metadata["hashtags"] == ["#demo"]
        assert metadata["translation_provider"] == "test-provider"
        assert metadata["source_platform"] == "douyin"
        assert metadata["source_id"] == "123"
        assert (tmp_path / "state.sqlite3").is_file()
    finally:
        pipeline.close()


def test_after_success_writes_upload_result(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=False, mode="after_success")
    item = candidate("456")
    try:
        pipeline.state.add_candidate(item)
        assert pipeline.process(item.key) == "uploaded"
        row = pipeline.state.get(item.key)
        assert row is not None
        assert row["status"] == STATUS_UPLOADED
        final = tmp_path / "final" / "douyin" / "456"
        assert (final / "edited.mp4").is_file()
        upload = json.loads((final / "upload_result.json").read_text(encoding="utf-8"))
        assert upload["video_id"] == "ytid123"
        assert upload["url"] == "https://youtu.be/ytid123"
        assert not pipeline.downloader.workdir_for(item).exists()
    finally:
        pipeline.close()


def test_mode_never_keeps_workdir(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True, mode="never")
    item = candidate("789")
    try:
        pipeline.state.add_candidate(item)
        assert pipeline.process(item.key) == "ready"
        assert pipeline.downloader.workdir_for(item).exists()
        assert not (tmp_path / "final" / "douyin" / "789").exists()
        assert pipeline.state.get(item.key)["cleaned_at"] is None  # type: ignore[index]
    finally:
        pipeline.close()


def test_cleanup_disabled_does_not_use_legacy_delete(tmp_path: Path) -> None:
    pipeline = build_pipeline(
        tmp_path, dry_run=False, mode="after_success", cleanup_enabled=False
    )
    item = candidate("790")
    try:
        pipeline.state.add_candidate(item)
        assert pipeline.process(item.key) == "uploaded"
        assert pipeline.downloader.workdir_for(item).exists()
        assert not (tmp_path / "final" / "douyin" / "790").exists()
        assert not (tmp_path / "library" / "douyin" / "790.mp4").exists()
        assert pipeline.state.get(item.key)["cleaned_at"] is None  # type: ignore[index]
    finally:
        pipeline.close()


def test_delete_thumbnail_source_true_skips_thumbnail(tmp_path: Path) -> None:
    pipeline = build_pipeline(
        tmp_path, dry_run=True, mode="after_dry_run", delete_thumb=True
    )
    item = candidate("999")
    try:
        pipeline.state.add_candidate(item)
        assert pipeline.process(item.key) == "ready"
        final = tmp_path / "final" / "douyin" / "999"
        assert (final / "edited.mp4").is_file()
        assert not list(final.glob("thumbnail.*"))
    finally:
        pipeline.close()


def test_cleanup_dry_run_does_not_touch_disk(tmp_path: Path) -> None:
    config = make_config(tmp_path, mode="after_dry_run")
    work = tmp_path / "work" / "douyin" / "111"
    work.mkdir(parents=True)
    (work / "raw.mp4").write_bytes(b"raw")
    (work / "edited.mp4").write_bytes(b"edited")
    (work / "temp.part").write_bytes(b"temp")
    report = cleanup_video(
        "douyin",
        "111",
        config.cleanup,
        workdir=work,
        edited_path=str(work / "edited.mp4"),
        metadata={"title": "T", "description": "D", "tags": ["a"], "hashtags": ["a"]},
        source_info={"platform": "douyin", "video_id": "111", "url": "u"},
        dry_run=True,
    )
    assert work.is_dir()
    assert (work / "edited.mp4").is_file()
    assert not (tmp_path / "final").exists()
    assert report.deleted_files
    assert report.freed_bytes > 0


def test_cleanup_retention_defers_new_files(tmp_path: Path) -> None:
    config = make_config(tmp_path, mode="after_dry_run")
    work = tmp_path / "work" / "douyin" / "222"
    work.mkdir(parents=True)
    (work / "raw.mp4").write_bytes(b"raw")
    (work / "edited.mp4").write_bytes(b"edited")
    report = cleanup_video(
        "douyin",
        "222",
        config.cleanup,
        workdir=work,
        edited_path=str(work / "edited.mp4"),
        metadata={"title": "T", "description": "D", "tags": [], "hashtags": []},
        source_info={"platform": "douyin", "video_id": "222", "url": "u"},
        retention_days=7,
    )
    assert report.deferred is True
    assert work.is_dir()
    assert (tmp_path / "final" / "douyin" / "222" / "edited.mp4").is_file()


def test_selective_cleanup_flags(tmp_path: Path) -> None:
    config = make_config(tmp_path, mode="after_dry_run")
    config.cleanup.delete_work_dir = False
    config.cleanup.delete_raw_video = True
    config.cleanup.delete_subtitles = False
    config.cleanup.delete_raw_metadata = True
    work = tmp_path / "work" / "douyin" / "333"
    work.mkdir(parents=True)
    (work / "raw.mp4").write_bytes(b"raw")
    (work / "edited.mp4").write_bytes(b"edited")
    (work / "sub.srt").write_text("sub", encoding="utf-8")
    (work / "raw.info.json").write_text("{}", encoding="utf-8")
    report = cleanup_video(
        "douyin",
        "333",
        config.cleanup,
        workdir=work,
        edited_path=str(work / "edited.mp4"),
        metadata={"title": "T", "description": "D", "tags": [], "hashtags": []},
        source_info={"platform": "douyin", "video_id": "333", "url": "u"},
    )
    assert not report.errors
    assert not (work / "raw.mp4").exists()
    assert not (work / "raw.info.json").exists()
    assert (work / "sub.srt").exists()
    assert (tmp_path / "final" / "douyin" / "333" / "edited.mp4").is_file()


def test_title_override_applied_to_localization(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True, mode="never")
    item = candidate("792")
    try:
        pipeline.state.add_candidate(item)
        pipeline.state.update(item.key, meta={"title_override": "Tiêu đề custom"})
        assert pipeline.process(item.key) == "ready"
        assert pipeline.uploader.calls == 1  # type: ignore[attr-defined]
        assert pipeline.uploader.localizations[0].title == "Tiêu đề custom"  # type: ignore[attr-defined]
    finally:
        pipeline.close()


def test_after_success_dry_then_live_uses_final_without_redownload(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True, mode="after_success")
    item = candidate("793")
    try:
        pipeline.state.add_candidate(item)
        assert pipeline.process(item.key) == "ready"
        assert pipeline.downloader.calls == 1  # type: ignore[attr-defined]
        assert not pipeline.downloader.workdir_for(item).exists()
        assert (tmp_path / "final" / "douyin" / "793" / "edited.mp4").is_file()

        pipeline.uploader = FakeUploader(dry_run=False)  # type: ignore[assignment]
        assert pipeline.process(item.key) == "uploaded"
        assert pipeline.downloader.calls == 1  # type: ignore[attr-defined]
        final = tmp_path / "final" / "douyin" / "793"
        assert (final / "edited.mp4").is_file()
        assert (final / "upload_result.json").is_file()
    finally:
        pipeline.close()


def test_metadata_schema_and_limits(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    localization = {
        "title": "T" * 200,
        "description": "D" * 6000,
        "tags": [f"tag{i}" + "x" * 40 for i in range(20)],
        "hashtags": [f"hash{i}" for i in range(20)],
        "language": "vi",
        "translation_provider": "tokenrouter",
        "translation_status": "ok",
    }
    source_info = {
        "platform": "douyin",
        "video_id": "555",
        "url": "https://www.douyin.com/video/555",
        "author": "Tac gia",
    }
    metadata = build_youtube_metadata(localization, config, source_info)
    assert len(metadata["title"]) == 100
    assert len(metadata["description"]) <= 5000
    assert len(metadata["tags"]) <= 15
    assert all(len(tag) <= 30 for tag in metadata["tags"])
    assert len(metadata["hashtags"]) <= 15
    assert all(tag.startswith("#") for tag in metadata["hashtags"])
    assert metadata["category"] == "People & Blogs"
    assert metadata["translation_provider"] == "tokenrouter"
    assert metadata["translation"]["provider_used"] == "tokenrouter"
    assert metadata["translation"]["status"] == "ok"
    assert metadata["translation"]["target_language"] == "vi"
    assert metadata["source_platform"] == "douyin"
    assert metadata["source_id"] == "555"
    assert metadata["source_author"] == "Tac gia"


def test_cleanup_batch_aggregates(tmp_path: Path) -> None:
    from cn2yt.cleanup import cleanup_batch

    config = make_config(tmp_path, mode="manual_only")
    items = []
    for video_id in ("801", "802"):
        work = tmp_path / "work" / "douyin" / video_id
        work.mkdir(parents=True)
        (work / "raw.mp4").write_bytes(b"raw")
        (work / "edited.mp4").write_bytes(b"edited")
        items.append({"source": "douyin", "video_id": video_id, "url": f"u/{video_id}"})
    report_path = tmp_path / "batch.json"
    report_path.write_text(json.dumps({"items": items}), encoding="utf-8")

    report = cleanup_batch(report_path, config.cleanup)

    assert not report.errors
    assert report.videos_cleaned == 2
    assert report.freed_bytes > 0
    assert (tmp_path / "final" / "douyin" / "801" / "edited.mp4").is_file()
    assert (tmp_path / "final" / "douyin" / "802" / "edited.mp4").is_file()

def test_cleanup_keeps_debug_files_in_final(tmp_path: Path) -> None:
    config = make_config(tmp_path, mode="after_dry_run")
    work = tmp_path / "work" / "douyin" / "889"
    work.mkdir(parents=True)
    (work / "edited.mp4").write_bytes(b"edited")
    (work / "raw.mp4").write_bytes(b"raw")
    (work / "raw.info.json").write_text("{}", encoding="utf-8")
    (work / "segments.json").write_text('[{"text": "x"}]', encoding="utf-8")
    (work / "subs.zh.srt").write_text("zh", encoding="utf-8")
    (work / "subs.vi.srt").write_text("vi", encoding="utf-8")
    (work / "subs_translated.ass").write_text("ass", encoding="utf-8")
    (work / "dubbing").mkdir()
    (work / "dubbing" / "dubbing_report.json").write_text('{"status": "ok"}', encoding="utf-8")
    (work / "dubbing" / "tts").mkdir()
    (work / "dubbing" / "tts" / "seg_0001.mp3").write_bytes(b"mp3")
    (work / "temp.part").write_bytes(b"part")
    report = cleanup_video(
        "douyin",
        "889",
        config.cleanup,
        workdir=work,
        edited_path=str(work / "edited.mp4"),
        metadata={"title": "T", "description": "D", "tags": [], "hashtags": []},
        source_info={"platform": "douyin", "video_id": "889", "url": "u"},
    )
    final = tmp_path / "final" / "douyin" / "889"
    assert not report.errors
    assert (final / "edited.mp4").is_file()
    assert (final / "segments.json").read_text(encoding="utf-8") == '[{"text": "x"}]'
    assert (final / "dubbing_report.json").read_text(encoding="utf-8") == '{"status": "ok"}'
    assert (final / "subs.zh.srt").is_file()
    assert (final / "subs.vi.srt").is_file()
    assert (final / "subs.vi.ass").read_text(encoding="utf-8") == "ass"
    assert not (final / "raw.mp4").exists()
    assert not (final / "tts").exists()
    assert not (final / "temp.part").exists()
    assert not work.exists()


def test_youtube_metadata_includes_subtitles(tmp_path: Path) -> None:
    config = make_config(tmp_path, mode="manual_only")
    work = tmp_path / "work" / "douyin" / "888"
    work.mkdir(parents=True)
    (work / "edited.mp4").write_bytes(b"edited")
    subs = {
        "mode": "hardsub_ocr",
        "source_language": "zh",
        "target_language": "vi",
        "segments_count": 33,
        "translation_provider": "tokenrouter",
        "translation_status": "ok",
        "mask_mode": "box_black",
    }
    cleanup_video(
        "douyin",
        "888",
        config.cleanup,
        workdir=work,
        edited_path=str(work / "edited.mp4"),
        metadata={"title": "T", "description": "D", "tags": [], "hashtags": []},
        source_info={"platform": "douyin", "video_id": "888", "url": "u"},
        subtitles=subs,
    )
    metadata = json.loads(
        (tmp_path / "final" / "douyin" / "888" / "youtube_metadata.json").read_text(
            encoding="utf-8"
        )
    )
    assert metadata["subtitles"] == subs


def test_youtube_metadata_includes_watermark(tmp_path: Path) -> None:
    config = make_config(tmp_path, mode="manual_only")
    work = tmp_path / "work" / "douyin" / "887"
    work.mkdir(parents=True)
    (work / "edited_wm.mp4").write_bytes(b"edited-watermarked")
    watermark = {
        "enabled": True,
        "applied": True,
        "source_kind": "image",
        "position": "top_right",
        "box": {"x": 800, "y": 30, "w": 230, "h": 72},
        "qa": {"ok": True},
    }
    cleanup_video(
        "douyin",
        "887",
        config.cleanup,
        workdir=work,
        edited_path=str(work / "edited_wm.mp4"),
        metadata={"title": "T", "description": "D", "tags": [], "hashtags": []},
        source_info={"platform": "douyin", "video_id": "887", "url": "u"},
        watermark=watermark,
    )
    final = tmp_path / "final" / "douyin" / "887"
    assert (final / "edited.mp4").read_bytes() == b"edited-watermarked"
    metadata = json.loads(
        (final / "youtube_metadata.json").read_text(encoding="utf-8")
    )
    assert metadata["watermark"] == watermark
