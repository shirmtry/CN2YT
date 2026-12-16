from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from cn2yt.config import Config
from cn2yt.models import Candidate
from cn2yt.rerun import (
    RerunError,
    _license_cleared,
    _resolve_stt_targets,
    _timelines_match,
    rerun_video_subtitles,
)
from cn2yt.state import StateDB
from cn2yt.subtitles import SubtitleSegment, translate_segments_with_memory


def _make_config(tmp_path: Path) -> Config:
    return Config.from_dict(
        {
            "discovery": {"keywords": ["x"]},
            "app": {
                "workdir": str(tmp_path / "work"),
                "library_dir": str(tmp_path / "library"),
            },
            "state": {"db_path": str(tmp_path / "state.sqlite3")},
            "cleanup": {
                "enabled": True,
                "keep_final_in": str(tmp_path / "final"),
                "numbered_final": True,
            },
            "subtitles": {"enabled": True, "mode": "hardsub"},
        }
    )


class FakeLocalizer:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def translate_lines(self, texts, target_language):
        self.calls.append(list(texts))
        return [
            SimpleNamespace(
                text="VI:" + text,
                provider_used="fake",
                status="ok",
                warnings=[],
            )
            for text in texts
        ]


def test_translate_segments_with_memory_reuses_exact_normalized_match() -> None:
    old = [
        SubtitleSegment(0, 1000, "妈妈说你喝不喝奶茶", "Mẹ bảo bạn có uống trà sữa không"),
        SubtitleSegment(1000, 2000, "还有烧烤呢我们买了", "Còn có cả đồ nướng nữa, bọn mình đã mua rồi"),
    ]
    new = [
        SubtitleSegment(0, 1000, "妈妈说你喝不喝奶茶", ""),
        SubtitleSegment(1000, 2000, "还有烧烤呢我们买了", ""),
        SubtitleSegment(2000, 3000, "全新的句子", ""),
    ]
    localizer = FakeLocalizer()
    result = translate_segments_with_memory(
        new, localizer, "vi", memory_segments=old
    )
    assert localizer.calls == [["全新的句子"]]
    assert new[0].text_translated == old[0].text_translated
    assert new[1].text_translated == old[1].text_translated
    assert new[2].text_translated == "VI:全新的句子"
    assert result.memory_reused == 2
    assert result.provider_used == "fake+memory"
    assert result.status == "ok"


def test_translate_segments_with_memory_high_confidence_match_reused() -> None:
    source_old = "这" * 24 + "啊"
    source_new = "这" * 24 + "呀"
    old = [SubtitleSegment(0, 1000, source_old, "Ban dich cu")]
    new = [SubtitleSegment(0, 1000, source_new, "")]
    localizer = FakeLocalizer()
    result = translate_segments_with_memory(
        new, localizer, "vi", memory_segments=old
    )
    assert result.provider_used == "memory"
    assert new[0].text_translated == "Ban dich cu"
    assert localizer.calls == []


def test_translate_segments_with_memory_does_not_reuse_weak_fuzzy_match() -> None:
    old = [
        SubtitleSegment(
            0,
            1000,
            "今天天气很好我们出去玩吧",
            "Hôm nay thời tiết đẹp chúng ta đi chơi nhé",
        )
    ]
    new_source = "明天要去上班所以不能玩了"
    new = [SubtitleSegment(0, 1000, new_source, "")]
    localizer = FakeLocalizer()
    result = translate_segments_with_memory(
        new, localizer, "vi", memory_segments=old
    )
    assert localizer.calls == [[new_source]]
    assert new[0].text_translated == "VI:" + new_source
    assert result.memory_reused == 0
    assert result.provider_used == "fake"


def test_translate_segments_with_memory_ignores_untranslated_memory_entries() -> None:
    old = [SubtitleSegment(0, 1000, "你好世界", "")]
    new = [SubtitleSegment(0, 1000, "你好世界", "")]
    localizer = FakeLocalizer()
    result = translate_segments_with_memory(
        new, localizer, "vi", memory_segments=old
    )
    assert localizer.calls == [["你好世界"]]
    assert result.memory_reused == 0
    assert new[0].text_translated == "VI:你好世界"


def test_timelines_match_requires_same_frames_and_resolution() -> None:
    base = {"ok": True, "width": 1920, "height": 1080, "fps": 30.0, "frames": 1785, "duration": 59.5}
    assert _timelines_match(base, dict(base))
    assert not _timelines_match(base, {**base, "frames": 1800})
    assert not _timelines_match(base, {**base, "width": 1280})
    assert not _timelines_match(base, {**base, "fps": 29.97})


def test_license_cleared_only_for_approved_rows(tmp_path: Path) -> None:
    config = _make_config(tmp_path)
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(platform="douyin", video_id="111", url="https://www.douyin.com/video/111")
        )
    allowed, reason = _license_cleared(config, "douyin", "111")
    assert allowed is False
    assert "chua co xac nhan" in reason
    with StateDB(config.state.db_path) as state:
        state.set_ready("douyin:111")
    allowed, _ = _license_cleared(config, "douyin", "111")
    assert allowed is True


def test_resolve_stt_targets_supports_ranges(tmp_path: Path) -> None:
    config = _make_config(tmp_path)
    for stt, vid in (("5", "aaa"), ("6", "bbb"), ("8", "ccc"), ("12", "ddd")):
        directory = config.cleanup.keep_final_in / "douyin" / f"{stt}__{vid}"
        directory.mkdir(parents=True)
    found = _resolve_stt_targets(config, ["5-8"])
    assert found == [("5", "aaa"), ("6", "bbb"), ("8", "ccc")]


def test_rerun_preserves_outputs_when_expected_text_missing(
    tmp_path: Path, monkeypatch
) -> None:
    config = _make_config(tmp_path)
    directory = config.cleanup.keep_final_in / "douyin" / "8__7716634663485757689"
    directory.mkdir(parents=True)
    old_video = directory / "edited.mp4"
    old_video.write_bytes(b"old-video-bytes")
    (directory / "source_info.json").write_text(
        json.dumps(
            {
                "video_id": "7716634663485757689",
                "platform": "douyin",
                "url": "https://www.douyin.com/video/7716634663485757689",
            }
        ),
        encoding="utf-8",
    )
    metadata = {"title": "Demo", "subtitles": {"segments_count": 1}}
    (directory / "youtube_metadata.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    (directory / "segments.json").write_text("[]", encoding="utf-8")
    fake_timeline = {
        "ok": True,
        "width": 1920,
        "height": 1080,
        "fps": 30.0,
        "frames": 1785,
        "duration": 59.5,
    }
    monkeypatch.setattr("cn2yt.rerun._license_cleared", lambda *a, **k: (True, "test"))
    monkeypatch.setattr("cn2yt.rerun._probe_timeline", lambda *a, **k: dict(fake_timeline))

    def fake_clean_base(*args, **kwargs):
        clean = directory / "edited_zh.mp4"
        clean.write_bytes(b"clean-base")
        return clean, "raw+editor"

    monkeypatch.setattr("cn2yt.rerun._acquire_clean_base", fake_clean_base)
    monkeypatch.setattr(
        "cn2yt.rerun.extract_hardsub_segments",
        lambda *a, **k: [
            SubtitleSegment(0, 1000, "别的字幕内容", "", 0.95, bbox=[100, 900, 300, 950])
        ],
    )
    with pytest.raises(RerunError, match="khong tim thay phu de bat buoc"):
        rerun_video_subtitles(
            config,
            logging.getLogger("test"),
            "7716634663485757689",
            stt="8",
            expected_text="还有烧烤呢我们买了",
        )
    assert old_video.read_bytes() == b"old-video-bytes"
    assert (directory / "edited_old_mask.mp4").read_bytes() == b"old-video-bytes"
    assert json.loads((directory / "youtube_metadata.json").read_text(encoding="utf-8")) == metadata
