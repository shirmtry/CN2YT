from __future__ import annotations

import logging
import shutil
from pathlib import Path

from cn2yt.config import Config
from cn2yt.editor import MediaProbe
from cn2yt.models import (
    STATUS_BLOCKED_BOT_CHECK,
    STATUS_BLOCKED_LICENSE,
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

ALLOWED_LICENSE = "Creative Commons Attribution license (reuse allowed)"


def pipeline_config(tmp_path: Path) -> Config:
    raw = {
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "discovery": {"keywords": ["x"]},
        "localizer": {"translator": "none", "hashtags": {"mode": "none", "count": 0}},
        "youtube": {
            "dry_run": False,
            "client_secret_file": str(tmp_path / "client_secret.json"),
            "token_file": str(tmp_path / "token.json"),
            "daily_upload_limit": 10,
        },
        "legal": {
            "require_license": True,
            "allowlisted_licenses": [ALLOWED_LICENSE],
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
    }
    return Config.from_dict(raw)


class FakeDownloader:
    def __init__(self, root: Path, license_label: str = ALLOWED_LICENSE) -> None:
        self.root = root
        self.license_label = license_label
        self.calls = 0

    def workdir_for(self, candidate: Candidate) -> Path:
        return self.root / safe_name(candidate.platform) / safe_name(candidate.video_id)

    def download(self, candidate: Candidate) -> DownloadedMedia:
        self.calls += 1
        workdir = self.workdir_for(candidate)
        workdir.mkdir(parents=True, exist_ok=True)
        path = workdir / f"{safe_name(candidate.video_id)}.mp4"
        path.write_bytes(b"0" * 2048)
        info = {
            "id": candidate.video_id,
            "title": candidate.title or "Video goc",
            "description": "Mo ta goc",
            "uploader": candidate.author or "Tac gia",
            "license": self.license_label,
            "webpage_url": candidate.url,
            "duration": 30,
            "view_count": 1000,
        }
        return DownloadedMedia(path=str(path), info_path=None, thumbnail_path=None, info=info)


class FakeEditor:
    def probe(self, path: Path) -> MediaProbe:
        return MediaProbe(width=1280, height=720, duration=30.0, fps=25.0, has_video=True, has_audio=True)

    def edit(self, source: Path, workdir: Path, probe: MediaProbe | None = None) -> EditResult:
        output = workdir / "edited.mp4"
        shutil.copyfile(source, output)
        return EditResult(path=str(output), duration=30.0, applied_filters=["scale"])


class FakeLocalizer:
    def localize(self, candidate: Candidate, info: dict, license_label: str = "") -> Localization:
        return Localization(
            title=f"Bản dịch: {candidate.video_id}",
            description="Mô tả đã dịch\n\nNguồn: " + candidate.url,
            tags=["demo"],
            hashtags=["demo"],
            language="vi",
        )


class FakeUploader:
    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.calls: list[tuple[Localization, Path, dict]] = []
        self.block_manifests: list[tuple[dict, str, str]] = []

    def upload(
        self,
        localization: Localization,
        video_path: Path,
        thumbnail_path: Path | None = None,
        source: dict | None = None,
        subtitles: dict | None = None,
        dubbing: dict | None = None,
    ) -> UploadResult:
        self.calls.append((localization, video_path, source or {}))
        if self.dry_run:
            return UploadResult(video_id="dryrun-1", url="", dry_run=True)
        return UploadResult(video_id="ytid123", url="https://youtu.be/ytid123", dry_run=False)

    def write_block_manifest(
        self,
        source: dict,
        status: str,
        reason: str,
        metadata: dict | None = None,
    ) -> Path:
        self.block_manifests.append((source, status, reason))
        return Path("blocked-manifest.json")


def build_pipeline(
    tmp_path: Path,
    *,
    dry_run: bool = False,
    license_label: str = ALLOWED_LICENSE,
) -> Pipeline:
    config = pipeline_config(tmp_path)
    if not dry_run:
        (tmp_path / "token.json").write_text("{}", encoding="utf-8")
    pipeline = Pipeline(config, logging.getLogger("test"), dry_run=dry_run)
    pipeline.downloader = FakeDownloader(tmp_path / "work", license_label)
    pipeline.editor = FakeEditor()
    pipeline.localizer = FakeLocalizer()
    pipeline.uploader = FakeUploader(dry_run)
    return pipeline


def make_candidate(video_id: str = "BV1xx411c7mD") -> Candidate:
    return Candidate(
        platform="bilibili",
        video_id=video_id,
        url=f"https://www.bilibili.com/video/{video_id}",
        title="Video demo",
        author="Tac gia",
        views=1000,
        duration=30.0,
    )


def test_full_pipeline_upload(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path)
    candidate = make_candidate()
    try:
        assert pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "uploaded"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_UPLOADED
        assert row["youtube_video_id"] == "ytid123"
        assert row["edited_path"]
        assert Path(row["edited_path"]).is_file()
        assert Path(row["edited_path"]).parent == tmp_path / "library" / "bilibili"
        assert pipeline.state.uploads_today() == 1
        assert pipeline.process(candidate.key) == "skipped"
    finally:
        pipeline.close()


def test_license_block_then_override(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path, license_label="")
    candidate = make_candidate("BV1blocked")
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "blocked"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_BLOCKED_LICENSE
        assert pipeline.uploader.calls == []  # type: ignore[attr-defined]

        assert pipeline.state.approve(candidate.key)
        assert pipeline.process(candidate.key) == "uploaded"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_UPLOADED
        assert row["license_override"] is True
    finally:
        pipeline.close()


def test_dry_run_stays_ready(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    candidate = make_candidate("BV1dry")
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "ready"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_READY
        assert row["youtube_video_id"] is None
        assert len(pipeline.uploader.calls) == 1  # type: ignore[attr-defined]
        assert pipeline.process(candidate.key) == "skipped"
    finally:
        pipeline.close()


def test_daily_limit_leaves_ready(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path)
    first = make_candidate("BV1first")
    second = make_candidate("BV2second")
    try:
        pipeline.state.add_candidate(first)
        assert pipeline.process(first.key) == "uploaded"
        pipeline.config.youtube.daily_upload_limit = 1
        pipeline.state.add_candidate(second)
        assert pipeline.process(second.key) == "ready"
        row = pipeline.state.get(second.key)
        assert row is not None
        assert row["status"] == STATUS_READY
    finally:
        pipeline.close()


def test_run_once_discovers_and_processes(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path)
    candidate = make_candidate("BV1runonce")
    try:
        pipeline.discover = lambda: [candidate]  # type: ignore[assignment]
        stats = pipeline.run_once(limit=1)
        assert stats.discovered == 1
        assert stats.new == 1
        assert stats.uploaded == 1
        assert stats.failed == 0
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_UPLOADED
    finally:
        pipeline.close()


def youtube_probe(**overrides: object) -> dict:
    probe = {
        "ok": True,
        "id": "NGpPTQlztBo",
        "title": "YouTube demo",
        "uploader": "Uploader",
        "duration": 30,
        "availability": "public",
        "is_live": False,
        "requires_login": False,
        "is_private": False,
        "is_age_restricted": False,
        "webpage_url": "https://www.youtube.com/watch?v=NGpPTQlztBo",
        "error_category": "none",
        "extractor_error": "",
        "error_hint": "",
        "blocked_status": None,
        "license": "",
        "view_count": 10,
    }
    probe.update(overrides)
    return probe


def youtube_candidate() -> Candidate:
    return Candidate(
        platform="youtube",
        video_id="NGpPTQlztBo",
        url="https://youtu.be/NGpPTQlztBo?si=secret",
        title="YouTube demo",
    )


def test_youtube_unlicensed_blocks_before_download(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    candidate = youtube_candidate()
    monkeypatch.setattr(
        "cn2yt.orchestrator.probe_youtube_url",
        lambda *args, **kwargs: youtube_probe(),
    )
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "blocked"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_BLOCKED_LICENSE
        assert pipeline.downloader.calls == 0  # type: ignore[attr-defined]
        assert len(pipeline.uploader.block_manifests) == 1  # type: ignore[attr-defined]
        source, status, _ = pipeline.uploader.block_manifests[0]  # type: ignore[attr-defined]
        assert status == STATUS_BLOCKED_LICENSE
        assert source["platform"] == "youtube"
        assert source["url"] == "https://www.youtube.com/watch?v=NGpPTQlztBo"
    finally:
        pipeline.close()


def test_youtube_bot_check_blocks_before_download(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    candidate = youtube_candidate()
    monkeypatch.setattr(
        "cn2yt.orchestrator.probe_youtube_url",
        lambda *args, **kwargs: youtube_probe(
            ok=False,
            error_category="bot_check",
            extractor_error="Sign in to confirm you're not a bot",
            error_hint="update yt-dlp / cookies",
            blocked_status=STATUS_BLOCKED_BOT_CHECK,
        ),
    )
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "blocked"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_BLOCKED_BOT_CHECK
        assert pipeline.downloader.calls == 0  # type: ignore[attr-defined]
        assert pipeline.uploader.block_manifests[0][1] == STATUS_BLOCKED_BOT_CHECK  # type: ignore[attr-defined]
    finally:
        pipeline.close()


def test_run_url_bot_check_records_blocked_state(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    monkeypatch.setattr(
        "cn2yt.orchestrator.probe_youtube_url",
        lambda *args, **kwargs: youtube_probe(
            ok=False,
            error_category="bot_check",
            extractor_error="Sign in to confirm you're not a bot",
            error_hint="update yt-dlp / cookies",
            blocked_status=STATUS_BLOCKED_BOT_CHECK,
        ),
    )
    try:
        stats = pipeline.run_url(
            "https://youtu.be/NGpPTQlztBo?si=p7ZMli30ZrsLq6zb",
            "youtube",
        )
        assert stats.blocked == 1
        assert stats.processed == 1
        row = pipeline.state.get("youtube:NGpPTQlztBo")
        assert row is not None
        assert row["status"] == STATUS_BLOCKED_BOT_CHECK
        assert pipeline.downloader.calls == 0  # type: ignore[attr-defined]
        assert pipeline.uploader.block_manifests[0][1] == STATUS_BLOCKED_BOT_CHECK  # type: ignore[attr-defined]
        assert "p7ZMli30ZrsLq6zb" not in pipeline.uploader.block_manifests[0][0]["url"]  # type: ignore[attr-defined]
    finally:
        pipeline.close()


def test_youtube_licensed_can_proceed_to_dry_run(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    candidate = youtube_candidate()
    monkeypatch.setattr(
        "cn2yt.orchestrator.probe_youtube_url",
        lambda *args, **kwargs: youtube_probe(license=ALLOWED_LICENSE),
    )
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "ready"
        assert pipeline.downloader.calls == 1  # type: ignore[attr-defined]
        assert len(pipeline.uploader.calls) == 1  # type: ignore[attr-defined]
        source = pipeline.uploader.calls[0][2]  # type: ignore[attr-defined]
        assert source["platform"] == "youtube"
    finally:
        pipeline.close()


def test_dry_run_license_block_writes_manifest(tmp_path: Path) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True, license_label="")
    candidate = make_candidate("BV1drylicense")
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "blocked"
        assert pipeline.uploader.calls == []  # type: ignore[attr-defined]
        assert len(pipeline.uploader.block_manifests) == 1  # type: ignore[attr-defined]
        source, status, reason = pipeline.uploader.block_manifests[0]  # type: ignore[attr-defined]
        assert status == STATUS_BLOCKED_LICENSE
        assert "giay phep" in reason.lower()
        assert source["platform"] == "bilibili"
    finally:
        pipeline.close()

def test_pipeline_processes_subtitles_before_upload(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    candidate = make_candidate("BV1subs")
    pipeline.config.subtitles.enabled = True
    from cn2yt.subtitles import SubtitleOutcome

    def fake_subtitles(video_path, workdir, config, localizer, **kwargs):
        output = Path(workdir) / "edited_translated.mp4"
        output.write_bytes(b"vi-video")
        return SubtitleOutcome(
            str(output),
            {
                "mode": "hardsub_ocr",
                "source_language": "zh",
                "target_language": "vi",
                "segments_count": 1,
                "translation_provider": "tokenrouter",
                "translation_status": "ok",
                "mask_mode": "box_black",
            },
        )

    monkeypatch.setattr("cn2yt.orchestrator.process_video_subtitles", fake_subtitles)
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "ready"
        assert len(pipeline.uploader.calls) == 1  # type: ignore[attr-defined]
        uploaded_path = pipeline.uploader.calls[0][1]  # type: ignore[attr-defined]
        assert Path(uploaded_path).name == "edited_translated.mp4"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["meta"]["subtitles"]["translation_provider"] == "tokenrouter"
        assert row["meta"]["subtitled_path"].endswith("edited_translated.mp4")
    finally:
        pipeline.close()

def test_pipeline_dubs_after_subtitles(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    pipeline.config.subtitles.enabled = True
    pipeline.config.dubbing.enabled = True
    candidate = make_candidate("BV1dub")
    from cn2yt.dubbing import DubbingReport
    from cn2yt.subtitles import SubtitleOutcome, SubtitleSegment

    segment = SubtitleSegment(0, 1000, "你好", "Xin chào")

    def fake_subtitles(video_path, workdir, config, localizer, **kwargs):
        output = Path(workdir) / "edited_translated.mp4"
        output.write_bytes(b"vi-video")
        return SubtitleOutcome(
            str(output),
            {
                "mode": "hardsub_ocr",
                "source_language": "zh",
                "target_language": "vi",
                "segments_count": 1,
                "translation_provider": "tokenrouter",
                "translation_status": "ok",
                "mask_mode": "box_black",
            },
            [segment],
        )

    def fake_dub(video_path, segments, config, **kwargs):
        output = Path(kwargs["output_path"])
        output.write_bytes(b"dubbed-video")
        return DubbingReport(
            provider_used="edge",
            status="ok",
            audio_mode="duck",
            voice="vi-VN-NamMinhNeural",
            segments_count=1,
            output=str(output),
        )

    monkeypatch.setattr("cn2yt.orchestrator.process_video_subtitles", fake_subtitles)
    monkeypatch.setattr("cn2yt.orchestrator.dub_video", fake_dub)
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "ready"
        uploaded_path = pipeline.uploader.calls[0][1]  # type: ignore[attr-defined]
        assert Path(uploaded_path).name == "edited_translated_dubbed_vi.mp4"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["meta"]["dubbing"]["provider"] == "edge"
        assert row["meta"]["dubbing"]["status"] == "ok"
    finally:
        pipeline.close()



def test_pipeline_does_not_mark_ready_when_dubbing_failed(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    pipeline.config.subtitles.enabled = True
    pipeline.config.dubbing.enabled = True
    candidate = make_candidate("BV1faildub")
    from cn2yt.dubbing import DubbingReport
    from cn2yt.subtitles import SubtitleOutcome, SubtitleSegment

    segment = SubtitleSegment(0, 1000, "你好", "Xin chào")

    def fake_subtitles(video_path, workdir, config, localizer, **kwargs):
        output = Path(workdir) / "edited_translated.mp4"
        output.write_bytes(b"vi-video")
        return SubtitleOutcome(
            str(output),
            {
                "mode": "hardsub_ocr",
                "source_language": "zh",
                "target_language": "vi",
                "segments_count": 1,
                "translation_provider": "tokenrouter",
                "translation_status": "ok",
                "mask_mode": "box_black",
            },
            [segment],
        )

    def fake_dub(video_path, segments, config, **kwargs):
        return DubbingReport(
            provider_used="edge",
            status="failed",
            audio_mode="duck",
            voice="vi-VN-NamMinhNeural",
            segments_count=1,
            failed_phrases=[],
        )

    monkeypatch.setattr("cn2yt.orchestrator.process_video_subtitles", fake_subtitles)
    monkeypatch.setattr("cn2yt.orchestrator.dub_video", fake_dub)
    try:
        pipeline.state.add_candidate(candidate)
        result = pipeline.process(candidate.key)
        assert result == "failed"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == "failed"
        assert row["meta"]["dubbing"]["status"] == "failed"
        assert row["meta"]["status_info"]["reason_code"] == "failed_dubbing"
        assert pipeline.uploader.calls == []
    finally:
        pipeline.close()



def test_pipeline_rejects_invalid_douyin_source_before_processing(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    candidate = Candidate(
        platform="douyin",
        video_id="7711391420342390054",
        url="https://www.douyin.com/video/7711391420342390054",
        title="Invalid source",
    )
    source = tmp_path / "work" / "douyin" / candidate.video_id / f"{candidate.video_id}.mp4"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("<html>error page</html>", encoding="utf-8")

    class InvalidDouyinDownloader(FakeDownloader):
        def download(self, cand: Candidate) -> DownloadedMedia:
            self.calls += 1
            return DownloadedMedia(
                path=str(source),
                info_path=None,
                thumbnail_path=None,
                info={
                    "id": cand.video_id,
                    "title": cand.title or "Video goc",
                    "uploader": "Tac gia",
                    "license": ALLOWED_LICENSE,
                    "webpage_url": cand.url,
                    "duration": 30,
                },
            )

    pipeline.downloader = InvalidDouyinDownloader(tmp_path / "work")
    editor_calls: list[str] = []
    monkeypatch.setattr(pipeline.editor, "edit", lambda *a, **k: editor_calls.append("edit"))
    try:
        pipeline.state.add_candidate(candidate)
        result = pipeline.process(candidate.key)
        assert result == "failed"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == "failed"
        assert row["meta"]["status_info"]["reason_code"] == "download_media_invalid"
        assert editor_calls == []
        assert pipeline.uploader.calls == []
    finally:
        pipeline.close()


def test_pipeline_render_failure_marks_failed_processing_not_ready(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    candidate = make_candidate("BV1renderfail")
    pipeline.config.subtitles.enabled = False
    pipeline.config.dubbing.enabled = False

    def fail_edit(*args, **kwargs):
        raise RuntimeError("ffmpeg render failed")

    monkeypatch.setattr(pipeline.editor, "edit", fail_edit)
    try:
        pipeline.state.add_candidate(candidate)
        result = pipeline.process(candidate.key)
        assert result == "failed"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == "failed"
        assert row["meta"]["status_info"]["reason_code"] == "failed_processing"
        assert pipeline.uploader.calls == []
    finally:
        pipeline.close()



def test_pipeline_partial_dubbing_is_not_marked_ready(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    pipeline.config.subtitles.enabled = True
    pipeline.config.dubbing.enabled = True
    candidate = make_candidate("BV1partialdub")
    from cn2yt.dubbing import DubbingPhraseFailure, DubbingReport
    from cn2yt.subtitles import SubtitleOutcome, SubtitleSegment

    segment = SubtitleSegment(0, 1000, "你好", "Xin chào")

    def fake_subtitles(video_path, workdir, config, localizer, **kwargs):
        output = Path(workdir) / "edited_translated.mp4"
        output.write_bytes(b"vi-video")
        return SubtitleOutcome(
            str(output),
            {"mode": "hardsub_ocr", "segments_count": 1, "translation_status": "ok"},
            [segment],
        )

    def fake_dub(video_path, segments, config, **kwargs):
        return DubbingReport(
            provider_used="edge",
            status="partial",
            audio_mode="duck",
            voice="vi-VN-NamMinhNeural",
            segments_count=1,
            failed_phrases=[DubbingPhraseFailure(phrase_index=1, text="Xin chào", error_code="edge_close_1006", retries=5)],
        )

    monkeypatch.setattr("cn2yt.orchestrator.process_video_subtitles", fake_subtitles)
    monkeypatch.setattr("cn2yt.orchestrator.dub_video", fake_dub)
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "failed"
        row = pipeline.state.get(candidate.key)
        assert row is not None and row["status"] == "failed"
        assert row["meta"]["dubbing"]["status"] == "partial"
        assert row["meta"]["status_info"]["reason_code"] == "failed_dubbing"
        assert pipeline.uploader.calls == []
    finally:
        pipeline.close()


def test_pipeline_applies_watermark_after_dubbing_before_upload(tmp_path: Path, monkeypatch) -> None:
    pipeline = build_pipeline(tmp_path, dry_run=True)
    pipeline.config.subtitles.enabled = True
    pipeline.config.dubbing.enabled = True
    pipeline.config.watermark.enabled = True
    pipeline.config.watermark.type = "text"
    pipeline.config.watermark.position = "top_right"
    candidate = make_candidate("BV1wmok")
    from cn2yt.dubbing import DubbingReport
    from cn2yt.subtitles import SubtitleOutcome, SubtitleSegment

    segment = SubtitleSegment(0, 1000, "你好", "Xin chào")
    calls: list[tuple[Path, Path]] = []

    def fake_subtitles(video_path, workdir, config, localizer, **kwargs):
        output = Path(workdir) / "edited_translated.mp4"
        output.write_bytes(b"vi-video")
        return SubtitleOutcome(
            str(output),
            {"mode": "hardsub_ocr", "segments_count": 1, "translation_status": "ok"},
            [segment],
        )

    def fake_dub(video_path, segments, config, **kwargs):
        output = Path(kwargs["output_path"])
        output.write_bytes(b"dubbed-video")
        return DubbingReport(
            provider_used="edge",
            status="ok",
            audio_mode="duck",
            voice="vi-VN-NamMinhNeural",
            segments_count=1,
            output=str(output),
        )

    def fake_watermark(input_video, output_video, cfg, **kwargs):
        calls.append((Path(input_video), Path(output_video)))
        output = Path(output_video)
        output.write_bytes(b"watermarked-video")
        return {
            "enabled": True,
            "applied": True,
            "type": "text",
            "source_kind": "text",
            "position": "top_right",
            "output_path": str(output),
            "qa": {"ok": True, "samples": []},
        }

    monkeypatch.setattr("cn2yt.orchestrator.process_video_subtitles", fake_subtitles)
    monkeypatch.setattr("cn2yt.orchestrator.dub_video", fake_dub)
    monkeypatch.setattr("cn2yt.orchestrator.apply_watermark", fake_watermark)
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "ready"
        assert len(calls) == 1
        assert calls[0][0].name == "edited_translated_dubbed_vi.mp4"
        assert calls[0][1].name == "edited_translated_dubbed_vi_wm.mp4"
        uploaded_path = pipeline.uploader.calls[0][1]  # type: ignore[attr-defined]
        assert Path(uploaded_path).name == "edited_translated_dubbed_vi_wm.mp4"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_READY
        assert row["edited_path"] == str(calls[0][1])
        assert row["meta"]["watermark"]["applied"] is True
        assert row["meta"]["watermark"]["output_path"] == str(calls[0][1])
        assert row["meta"]["watermark"]["qa"]["ok"] is True
    finally:
        pipeline.close()


def test_pipeline_watermark_failure_not_ready_and_skips_upload(tmp_path: Path, monkeypatch) -> None:
    from cn2yt.errors import WatermarkError

    pipeline = build_pipeline(tmp_path, dry_run=True)
    pipeline.config.subtitles.enabled = False
    pipeline.config.dubbing.enabled = False
    pipeline.config.watermark.enabled = True
    pipeline.config.watermark.type = "image"
    candidate = make_candidate("BV1wmfail")

    def fail_watermark(input_video, output_video, cfg, **kwargs):
        raise WatermarkError("Watermark visual QA that bai")

    monkeypatch.setattr("cn2yt.orchestrator.apply_watermark", fail_watermark)
    try:
        pipeline.state.add_candidate(candidate)
        assert pipeline.process(candidate.key) == "failed"
        row = pipeline.state.get(candidate.key)
        assert row is not None
        assert row["status"] == "failed"
        assert row["meta"]["status_info"]["reason_code"] == "failed_watermark"
        assert row["meta"]["watermark"]["enabled"] is True
        assert row["meta"]["watermark"]["applied"] is False
        assert "visual QA" in row["meta"]["watermark"]["error"]
        assert pipeline.uploader.calls == []
    finally:
        pipeline.close()
