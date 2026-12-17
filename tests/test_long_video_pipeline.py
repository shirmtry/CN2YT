from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

from cn2yt.config import Config
from cn2yt.editor import Editor, MediaProbe
from cn2yt.localizer import Localizer
from cn2yt.subtitles import SubtitleSegment, _load_ocr_cache, _save_ocr_cache


def make_config(tmp_path: Path) -> Config:
    raw = {
        "app": {"workdir": str(tmp_path / "work"), "library_dir": str(tmp_path / "library")},
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "cleanup": {"enabled": False},
        "subtitles": {"enabled": True},
        "localizer": {"target_language": "vi"},
    }
    return Config.from_dict(raw)


def test_editor_command_has_no_duration_cap_when_null(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    config.editor.enabled = True
    config.editor.max_duration_seconds = None
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    workdir = tmp_path / "work"
    workdir.mkdir()
    editor = Editor(config, logging.getLogger("test"))
    probe = MediaProbe(has_video=True, has_audio=False, width=1920, height=1080, fps=30.0, duration=400.0)
    monkeypatch.setattr(editor, "probe", lambda path: probe)
    monkeypatch.setattr(editor, "_stage_subtitles", lambda wd: None)
    monkeypatch.setattr(
        "cn2yt.editor.build_filter_plan",
        lambda cfg, pr, subtitle_name, log: SimpleNamespace(has_filters=False, video=[], audio=[]),
    )
    captured: list[list[str]] = []

    def fake_run(command, **kwargs):
        captured.append(list(command))
        if "-movflags" in command:
            Path(command[-1]).write_bytes(b"output")
        return subprocess.CompletedProcess(args=command, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("cn2yt.editor.subprocess.run", fake_run)
    editor.edit(source, workdir, probe)
    command = captured[0]
    assert "-t" not in command
    assert command[-1].endswith("edited.mp4")


def test_ocr_cache_roundtrip_and_invalidation(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    segments = [
        SubtitleSegment(
            1000,
            3000,
            "你好",
            "Xin chào",
            0.95,
            speaker_id="speaker_01",
            speaker_confidence=0.8,
            voice_id="vi-VN-HoaiMyNeural",
        )
    ]
    workdir = tmp_path / "work"
    workdir.mkdir()
    _save_ocr_cache(workdir, video, config.subtitles, segments)
    loaded = _load_ocr_cache(workdir, video, config.subtitles)
    assert loaded is not None and len(loaded) == 1
    assert loaded[0].text_src == "你好"
    assert loaded[0].voice_id == "vi-VN-HoaiMyNeural"
    # Higher sample fps cache is reusable at lower configured fps.
    cfg_low = config.subtitles
    old_fps = cfg_low.ocr_sample_fps
    payload = json.loads((workdir / "ocr_cache.json").read_text(encoding="utf-8"))
    payload["signature"]["ocr_sample_fps"] = 2.0
    (workdir / "ocr_cache.json").write_text(json.dumps(payload), encoding="utf-8")
    cfg_low.ocr_sample_fps = 1.0
    assert _load_ocr_cache(workdir, video, cfg_low) is not None
    cfg_low.ocr_sample_fps = old_fps
    # Changed media invalidates cache.
    video.write_bytes(b"different-video-bytes")
    assert _load_ocr_cache(workdir, video, config.subtitles) is None


def test_translation_cache_resume_skips_retranslation(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    cache_dir = tmp_path / "translation_cache"
    localizer = Localizer(config, logging.getLogger("test"))
    calls: list[list[str]] = []

    def fake_batch(lines, target):
        calls.append(list(lines))
        return [f"VI:{line}" for line in lines]

    localizer._tokenrouter_translate_batch = fake_batch  # type: ignore[assignment]
    first = localizer.translate_lines(["你好", "世界"], "vi", cache_dir=cache_dir)
    assert [item.text for item in first] == ["VI:你好", "VI:世界"]
    assert len(calls) == 1
    localizer2 = Localizer(config, logging.getLogger("test"))
    localizer2._tokenrouter_translate_batch = fake_batch  # type: ignore[assignment]
    second = localizer2.translate_lines(["你好", "世界"], "vi", cache_dir=cache_dir)
    assert [item.text for item in second] == ["VI:你好", "VI:世界"]
    assert [item.provider_used for item in second] == ["cache", "cache"]
    assert len(calls) == 1
