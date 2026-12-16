from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from fastapi.testclient import TestClient

from cn2yt.config import Config
from cn2yt.dashboard import create_app
from cn2yt.models import Candidate
from cn2yt.state import StateDB


def make_config(tmp_path: Path) -> Config:
    raw = {
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "cleanup": {
            "enabled": True,
            "keep_final_in": str(tmp_path / "final"),
            "numbered_final": True,
        },
    }
    return Config.from_dict(raw)


def _make_video_dir(
    config: Config,
    directory_name: str,
    video_id: str,
    *,
    title: str,
    status: str = "ready",
) -> Path:
    directory = config.cleanup.keep_final_in / "douyin" / directory_name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "edited.mp4").write_bytes(b"video")
    (directory / "thumbnail.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    (directory / "youtube_metadata.json").write_text(
        json.dumps(
            {
                "title": title,
                "translation": {"provider_used": "tokenrouter", "status": "ok"},
                "dubbing": {
                    "source_gender": "female",
                    "voice_used": "vi-VN-HoaiMyNeural",
                    "status": "ok",
                    "phrases_count": 4,
                    "trimmed_count": 1,
                },
                "subtitles": {"mask_mode": "box_blur_feather", "ocr_mode": "subtitle_only"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (directory / "source_info.json").write_text(
        json.dumps(
            {
                "video_id": video_id,
                "platform": "douyin",
                "url": f"https://www.douyin.com/video/{video_id}",
            }
        ),
        encoding="utf-8",
    )
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id=video_id,
                url=f"https://www.douyin.com/video/{video_id}",
            )
        )
        if status == "ready":
            state.set_ready(f"douyin:{video_id}")
        elif status == "blocked_license":
            state.block(f"douyin:{video_id}", status, "no license")
        elif status == "failed":
            state.fail(f"douyin:{video_id}", "boom", retryable=False)
    return directory


def _client(config: Config) -> TestClient:
    app = create_app(config, logging.getLogger("test"))
    return TestClient(app)


def test_dashboard_parse_input_and_invalid(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    client = _client(config)
    text = (
        "https://www.douyin.com/jingxuan?modal_id=7686439532220255488\n"
        "7716634663485757689\t士兵突击|abc\t0s\tblocked_license\n"
        "# comment\n"
        "rac rac\n"
        "https://www.douyin.com/video/7686439532220255488\n"
    )
    response = client.post("/api/parse-input", json={"text": text})
    assert response.status_code == 200
    payload = response.json()
    assert [entry["video_id"] for entry in payload["entries"]] == [
        "7686439532220255488",
        "7716634663485757689",
    ]
    assert payload["entries"][0]["stt_preview"] == "1"
    assert payload["entries"][1]["source"] == "table_row"
    assert len(payload["invalid"]) == 1
    assert payload["invalid"][0]["raw"] == "rac rac"
    assert payload["duplicates"] == 1


def test_dashboard_enqueue_non_blocking_and_status(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    calls: list[tuple[str, str]] = []

    class FakeState:
        def get(self, key: str):
            return {"status": "ready", "error": None}

    class FakeStats:
        def as_dict(self):
            return {"ready": 1}

    class FakePipeline:
        def __init__(self, *args, **kwargs):
            self.state = FakeState()

        def run_url(self, url: str, platform: str, title_override: str = ""):
            calls.append((url, platform))
            time.sleep(0.15)
            return FakeStats()

        def close(self):
            pass

    monkeypatch.setattr("cn2yt.dashboard.Pipeline", FakePipeline)
    client = _client(config)
    started = time.monotonic()
    response = client.post(
        "/api/enqueue",
        json={"text": "7686439532220255488", "run": True},
    )
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert elapsed < 1.0
    payload = response.json()
    run_id = payload["run_id"]
    assert run_id
    assert payload["total"] == 1
    status = client.get(f"/api/status/{run_id}")
    assert status.status_code == 200
    assert status.json()["total"] == 1
    deadline = time.time() + 3
    final = {}
    while time.time() < deadline:
        final = client.get(f"/api/status/{run_id}").json()
        if final["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert final["status"] == "done"
    assert final["completed"] == 1
    assert final["items"][0]["status"] == "ready"
    assert calls == [("https://www.douyin.com/video/7686439532220255488", "douyin")]


def test_dashboard_enqueue_without_run_adds_to_queue(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    client = _client(config)
    response = client.post(
        "/api/enqueue",
        json={"video_ids": ["7699409515608128138"], "run": False},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["run_id"]
    assert payload["status"] == "added"
    assert payload["added"] == 1
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:7699409515608128138")
        assert row is not None
        assert row["status"] == "discovered"
    bad = client.post("/api/enqueue", json={"text": "rac rac"})
    assert bad.status_code == 400


def test_dashboard_filter_search_sort_and_stats(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    _make_video_dir(
        config, "1__111", "111", title="Ukraine 乌克兰 travel", status="ready"
    )
    _make_video_dir(config, "2__222", "222", title="Other video", status="failed")
    _make_video_dir(
        config, "3__333", "333", title="Blocked video", status="blocked_license"
    )
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 60000)
    client = _client(config)
    all_videos = client.get("/api/videos")
    assert all_videos.status_code == 200
    assert len(all_videos.json()) == 3
    filtered = client.get("/api/videos", params={"status": "ready", "q": "乌克兰"})
    assert filtered.status_code == 200
    rows = filtered.json()
    assert len(rows) == 1
    assert rows[0]["video_id"] == "111"
    assert rows[0]["phrases_count"] == 4
    assert rows[0]["trimmed_count"] == 1
    assert rows[0]["mask_mode"] == "box_blur_feather"
    failed = client.get("/api/videos", params={"status": "failed", "q": "other"})
    assert [row["video_id"] for row in failed.json()] == ["222"]
    blocked = client.get("/api/videos", params={"status": "blocked"})
    assert [row["video_id"] for row in blocked.json()] == ["333"]
    titled = client.get("/api/videos", params={"sort": "title"})
    titles = [row["title"] for row in titled.json()]
    assert titles == sorted(titles, key=str.casefold)
    stats = client.get("/api/stats")
    assert stats.status_code == 200
    payload = stats.json()
    assert payload["total"] == 3
    assert payload["ready"] == 1
    assert payload["failed"] == 1
    assert payload["blocked"] == 1


def test_dashboard_thumbnail_served_and_placeholder(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    directory = _make_video_dir(config, "1__111", "111", title="Thumb")
    (directory / "thumbnail.jpg").write_bytes(b"\xff\xd8thumbnail")
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 1000)
    client = _client(config)
    response = client.get("/media/111/thumbnail.jpg")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/jpeg")
    assert response.content == b"\xff\xd8thumbnail"
    (directory / "thumbnail.jpg").unlink()
    monkeypatch.setattr(
        "cn2yt.dashboard.ensure_thumbnail", lambda *a, **k: None
    )
    placeholder = client.get("/media/111/thumbnail.jpg")
    assert placeholder.status_code == 200
    assert "image/svg+xml" in placeholder.headers["content-type"]
    missing = client.get("/media/nope/thumbnail.jpg")
    assert missing.status_code == 404


def test_dashboard_rerun_mask_endpoint(tmp_path: Path, monkeypatch) -> None:
    import cv2
    import numpy as np

    config = make_config(tmp_path)
    directory = _make_video_dir(config, "1__111", "111", title="Rerun")
    source_video = directory / "edited_zh.mp4"
    writer = cv2.VideoWriter(
        str(source_video), cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 180)
    )
    for _ in range(5):
        frame = np.full((180, 320, 3), 90, dtype=np.uint8)
        writer.write(frame)
    writer.release()
    (directory / "segments.json").write_text(
        json.dumps(
            [
                {
                    "start_ms": 0,
                    "end_ms": 1000,
                    "text_src": "你好",
                    "text_translated": "Xin chao",
                    "confidence": 0.99,
                    "bbox": [80, 110, 240, 150],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def fake_burn(video_in, video_out, ass_path, cfg, **kwargs):
        Path(video_out).write_bytes(b"new video")
        return Path(video_out)

    monkeypatch.setattr(
        "cn2yt.dashboard.mask_original_subtitle_and_burn", fake_burn
    )
    monkeypatch.setattr(
        "cn2yt.dashboard.verify_burned_subtitles",
        lambda *a, **k: {"ok": True, "checked_frames": 1, "remaining_cjk": []},
    )
    monkeypatch.setattr("cn2yt.dashboard._mux_audio", lambda *a, **k: False)
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 1000)
    client = _client(config)
    response = client.post("/api/videos/111/rerun-mask")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["mask_mode"] == "box_blur_feather"
    assert (directory / "edited_old_mask.mp4").is_file()
    assert (directory / "edited.mp4").read_bytes() == b"new video"
    metadata = json.loads(
        (directory / "youtube_metadata.json").read_text(encoding="utf-8")
    )
    assert metadata["subtitles"]["mask_mode"] == "box_blur_feather"
    missing = client.post("/api/videos/nope/rerun-mask")
    assert missing.status_code == 404


def test_dashboard_page_contains_modern_ui(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    client = _client(config)
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert "cn2yt" in html
    assert "parse-input" in html
    assert "localStorage" in html
    assert "data-theme" in html
    assert 'data-status="processing"' in html


def test_dashboard_enqueue_duplicate_without_run_rejected(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    client = _client(config)
    payload = {"video_ids": ["7699409515608128138"], "run": False}
    first = client.post("/api/enqueue", json=payload)
    assert first.status_code == 200
    assert first.json()["added"] == 1
    second = client.post("/api/enqueue", json=payload)
    assert second.status_code == 409
    with StateDB(config.state.db_path) as state:
        rows = [
            row
            for row in state.all_videos()
            if row.get("video_id") == "7699409515608128138"
        ]
        assert len(rows) == 1


def test_dashboard_enqueue_blocks_same_video_concurrent_job(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    calls: list[str] = []

    class FakeState:
        def get(self, key: str):
            return {"status": "ready", "error": None}

    class FakeStats:
        def as_dict(self):
            return {"ready": 1}

    class FakePipeline:
        def __init__(self, *args, **kwargs):
            self.state = FakeState()

        def run_url(self, url: str, platform: str, title_override: str = ""):
            calls.append(url)
            time.sleep(0.4)
            return FakeStats()

        def close(self):
            pass

    monkeypatch.setattr("cn2yt.dashboard.Pipeline", FakePipeline)
    client = _client(config)
    first = client.post(
        "/api/enqueue", json={"text": "7686439532220255488", "run": True}
    )
    assert first.status_code == 200
    run_id = first.json()["run_id"]
    second = client.post(
        "/api/enqueue", json={"text": "7686439532220255488", "run": True}
    )
    assert second.status_code == 409
    deadline = time.time() + 3
    final = {}
    while time.time() < deadline:
        final = client.get(f"/api/status/{run_id}").json()
        if final["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert final["status"] == "done"
    assert len(calls) == 1
    third = client.post(
        "/api/enqueue", json={"text": "7686439532220255488", "run": True}
    )
    assert third.status_code == 200


def test_dashboard_videos_validation_and_metadata_search(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    _make_video_dir(config, "1__111", "111", title="Video mot", status="ready")
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 1000)
    client = _client(config)
    assert client.get("/api/videos", params={"status": "unknown"}).status_code == 400
    assert client.get("/api/videos", params={"sort": "bad"}).status_code == 400
    assert client.get("/api/videos", params={"q": "x" * 201}).status_code == 400
    by_voice = client.get("/api/videos", params={"q": "HoaiMy"})
    assert [row["video_id"] for row in by_voice.json()] == ["111"]
    by_provider = client.get("/api/videos", params={"q": "tokenrouter"})
    assert [row["video_id"] for row in by_provider.json()] == ["111"]
    by_mask = client.get("/api/videos", params={"q": "box_blur_feather"})
    assert [row["video_id"] for row in by_mask.json()] == ["111"]
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="222",
                url="https://www.douyin.com/video/222",
            )
        )
    processing = client.get("/api/videos", params={"status": "processing"})
    assert [row["video_id"] for row in processing.json()] == ["222"]
    assert client.post("/api/run", content=b"not-json").status_code == 400
