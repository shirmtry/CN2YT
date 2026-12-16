from __future__ import annotations

import json
from pathlib import Path

from cn2yt.config import Config
from cn2yt.dashboard import collect_videos
from cn2yt.library_index import assign_final_dir, load_index
from cn2yt.models import Candidate
from cn2yt.state import StateDB


def make_config(tmp_path: Path) -> Config:
    raw = {
        "app": {"workdir": str(tmp_path / "work"), "library_dir": str(tmp_path / "library")},
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "cleanup": {
            "enabled": True,
            "keep_final_in": str(tmp_path / "final"),
            "numbered_final": True,
        },
    }
    return Config.from_dict(raw)


def test_index_assigns_and_reuses(tmp_path: Path) -> None:
    root = tmp_path / "final"
    first = assign_final_dir(root, "douyin", "111")
    assert first.name == "1__111"
    second = assign_final_dir(root, "douyin", "222")
    assert second.name == "2__222"
    assert assign_final_dir(root, "douyin", "111") == first
    assert load_index(root) == {"1": "111", "2": "222"}


def test_collect_videos_dashboard(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    directory = config.cleanup.keep_final_in / "douyin" / "1__111"
    directory.mkdir(parents=True)
    (directory / "edited.mp4").write_bytes(b"video")
    (directory / "youtube_metadata.json").write_text(
        json.dumps(
            {
                "title": "Demo",
                "translation": {"provider_used": "tokenrouter", "status": "ok"},
                "dubbing": {
                    "source_gender": "male",
                    "voice_used": "vi-VN-NamMinhNeural",
                    "status": "ok",
                },
            }
        ),
        encoding="utf-8",
    )
    (directory / "source_info.json").write_text(
        json.dumps({"video_id": "111", "platform": "douyin"}), encoding="utf-8"
    )
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(platform="douyin", video_id="111", url="https://example/111")
        )
        state.set_ready("douyin:111")
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 60000)
    videos = collect_videos(config)
    assert len(videos) == 1
    item = videos[0]
    assert item["stt"] == "1"
    assert item["title"] == "Demo"
    assert item["status"] == "ready"
    assert item["duration"] == 60.0
    assert item["voice_used"] == "vi-VN-NamMinhNeural"
    assert item["translation_provider"] == "tokenrouter"


def test_collect_videos_marks_partial_dubbing(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    directory = config.cleanup.keep_final_in / "douyin" / "2__222"
    directory.mkdir(parents=True)
    (directory / "edited.mp4").write_bytes(b"video")
    (directory / "youtube_metadata.json").write_text(
        json.dumps(
            {
                "title": "Demo partial",
                "dubbing": {
                    "source_gender": "female",
                    "voice_used": "vi-VN-HoaiMyNeural",
                    "status": "partial",
                    "failed_phrases": [
                        {
                            "phrase_index": 3,
                            "text": "x",
                            "error_code": "edge_close_1006",
                            "retries": 11,
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 60000)
    videos = collect_videos(config)
    assert len(videos) == 1
    item = videos[0]
    assert item["status"] == "partial"
    assert "phrase 3" in item["reason"]
    assert "edge_close_1006" in item["reason"]
