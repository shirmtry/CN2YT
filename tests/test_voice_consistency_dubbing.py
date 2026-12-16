from __future__ import annotations

import json
import logging
from pathlib import Path

from cn2yt.config import Config
from cn2yt.dubbing import dub_video
from cn2yt.subtitles import SubtitleSegment


def make_config(tmp_path: Path) -> Config:
    raw = {
        "app": {"workdir": str(tmp_path / "work"), "library_dir": str(tmp_path / "library")},
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "cleanup": {"enabled": False},
        "dubbing": {"enabled": True, "provider": "edge", "voice": ""},
    }
    config = Config.from_dict(raw)
    config.dubbing.voice = ""
    config.dubbing.phrase_merge.enabled = False
    config.dubbing.segment_rebalance = False
    config.dubbing.silence_pad_ms = 0
    return config


def _install_dub_mocks(monkeypatch, tmp_path: Path, features, calls):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    output = tmp_path / "video_dubbed.mp4"

    class FakeProvider:
        def synthesize(self, text, voice, out_path: Path) -> Path:
            calls.append({"text": text, "voice": voice})
            out_path.write_bytes(b"mp3")
            return out_path

    monkeypatch.setattr("cn2yt.dubbing.make_provider", lambda name, cfg, log: FakeProvider())
    monkeypatch.setattr("cn2yt.dubbing.probe_duration_ms", lambda path, *a, **k: 4000)
    monkeypatch.setattr("cn2yt.dubbing.analyze_segment_pitches", lambda video_path, segments, config, workdir, logger=None: features)
    monkeypatch.setattr(
        "cn2yt.dubbing.prepare_segment_audio",
        lambda tts_path, output_wav, *a, **k: (Path(output_wav).write_bytes(b"wav"), Path(output_wav))[1],
    )
    monkeypatch.setattr(
        "cn2yt.dubbing.build_dub_track",
        lambda items, *a, **k: (Path(a[0]).write_bytes(b"dub"), Path(a[0]))[1],
    )
    monkeypatch.setattr(
        "cn2yt.dubbing.mix_audio",
        lambda video_path, dub, mixed, *a, **k: (
            (Path(mixed).write_bytes(b"mix"), Path(mixed))[1],
            "duck",
            [],
        ),
    )
    monkeypatch.setattr(
        "cn2yt.dubbing._mux_video",
        lambda video_path, audio_path, out_path, **k: (Path(out_path).write_bytes(b"final"), Path(out_path))[1],
    )
    return video, output


def test_single_speaker_uses_one_consistent_voice(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    calls: list[dict] = []
    features = [
        {"segment_id": "seg_0001", "f0_hz": 118.0, "confidence": 0.9},
        {"segment_id": "seg_0002", "f0_hz": 122.0, "confidence": 0.88},
        {"segment_id": "seg_0003", "f0_hz": 120.0, "confidence": 0.91},
    ]
    video, output = _install_dub_mocks(monkeypatch, tmp_path, features, calls)
    segments = [
        SubtitleSegment(0, 1000, "一", "Mot"),
        SubtitleSegment(1200, 2200, "二", "Hai"),
        SubtitleSegment(2400, 3400, "三", "Ba"),
    ]
    report = dub_video(video, segments, config, output_path=output, workdir=tmp_path / "dub", logger=logging.getLogger("test"), video_id="vid_single")
    assert report.status == "ok"
    assert report.speaker_count == 1
    assert report.unique_speech_speaker_count == 1
    assert report.unique_speech_voice_count == 1
    assert len(calls) == 3
    assert {call["voice"] for call in calls} == {"vi-VN-NamMinhNeural"}
    assert {seg.voice_used for seg in report.segments} == {"vi-VN-NamMinhNeural"}
    mapping_file = tmp_path / "dub" / "speaker_voice_mappings.json"
    assert mapping_file.is_file()
    mapping = json.loads(mapping_file.read_text(encoding="utf-8"))
    assert mapping["speakers"]["speaker_01"]["voice_id"] == "vi-VN-NamMinhNeural"


def test_two_speakers_get_two_distinct_consistent_voices(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    calls: list[dict] = []
    features = [
        {"segment_id": "seg_0001", "f0_hz": 115.0, "confidence": 0.9},
        {"segment_id": "seg_0002", "f0_hz": 212.0, "confidence": 0.92},
        {"segment_id": "seg_0003", "f0_hz": 118.0, "confidence": 0.88},
    ]
    video, output = _install_dub_mocks(monkeypatch, tmp_path, features, calls)
    segments = [
        SubtitleSegment(0, 1000, "一", "Mot"),
        SubtitleSegment(1200, 2200, "二", "Hai"),
        SubtitleSegment(2400, 3400, "三", "Ba"),
    ]
    report = dub_video(video, segments, config, output_path=output, workdir=tmp_path / "dub", logger=logging.getLogger("test"), video_id="vid_multi")
    assert report.status == "ok"
    assert report.speaker_count == 2
    assert report.unique_speech_speaker_count == 2
    assert report.unique_speech_voice_count == 2
    voices = [call["voice"] for call in calls]
    assert voices == ["vi-VN-NamMinhNeural", "vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"]
    assert [seg.speaker_id for seg in report.segments] == ["speaker_01", "speaker_02", "speaker_01"]
    assert [seg.voice_used for seg in report.segments] == voices


def test_low_confidence_diarization_keeps_one_narrator(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    calls: list[dict] = []
    features = [
        {"segment_id": "seg_0001", "f0_hz": 118.0, "confidence": 0.1},
        {"segment_id": "seg_0002", "f0_hz": 205.0, "confidence": 0.05},
    ]
    video, output = _install_dub_mocks(monkeypatch, tmp_path, features, calls)
    segments = [
        SubtitleSegment(0, 1000, "一", "Mot"),
        SubtitleSegment(1200, 2200, "二", "Hai"),
    ]
    report = dub_video(video, segments, config, output_path=output, workdir=tmp_path / "dub", logger=logging.getLogger("test"), video_id="vid_uncertain")
    assert report.speaker_count == 1
    assert report.unique_speech_speaker_count == 1
    assert report.unique_speech_voice_count == 1
    assert len({call["voice"] for call in calls}) == 1
    assert any("nhat quan" in warning or "narrator" in warning.lower() for warning in report.warnings)
