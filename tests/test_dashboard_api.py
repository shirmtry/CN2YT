from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import yaml
from fastapi.testclient import TestClient
from PIL import Image

from cn2yt.config import Config
from cn2yt.dashboard import create_app, ensure_thumbnail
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
    third_id = third.json()["run_id"]
    deadline = time.time() + 3
    while time.time() < deadline:
        if client.get(f"/api/status/{third_id}").json()["status"] in ("done", "failed"):
            break
        time.sleep(0.05)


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


def test_dashboard_page_contains_full_modern_ui(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    client = _client(config)
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    html = page.text
    lowered = html.lower()
    for token in (
        "localStorage",
        "data-theme",
        'data-status="processing"',
        'data-status="blocked_failed"',
        'id="stats"',
        'id="stat-total"',
        'id="stat-blocked-failed"',
        'id="themeBtn"',
        'id="enqueueCard"',
        'id="quickUrl"',
        'id="dropzone"',
        'id="pasteInput"',
        'id="parsePreview"',
        'id="searchInput"',
        'id="sortSelect"',
        'id="viewToggle"',
        'id="videoTableBody"',
        'id="gridView"',
        'id="playerModal"',
        'id="playerVideo"',
        'id="detailModal"',
        'id="progressPanel"',
        'id="progressSummary"',
        'id="approveModal"',
        'id="approveConfirmCheck"',
        'id="approveConfirmBtn"',
        'id="reasonPopover"',
        'Xác nhận quyền sử dụng video',
        "Reused Content",
        "Approve &amp; Chạy tiếp",
        "Thử lại tải",
        "openApproveModal",
        "openApproveAllModal",
        "confirmApproveAll",
        'id="approveAllBtn"',
        'id="approveAllModal"',
        'id="approveAllConfirmCheck"',
        "retryDownload",
        "showReasonPopover",
        'id="toast"',
        "openPlayer",
        "dropzone",
        "blocked_failed",
        "localStorage",
    ):
        assert token in html, token
    assert "<style>" in lowered
    assert "cdn.jsdelivr" not in lowered
    assert "cdnjs" not in lowered
    assert "unpkg.com" not in lowered
    assert "googleapis" not in lowered
    assert 'src="http' not in lowered
    assert 'href="http' not in lowered


def test_dashboard_api_videos_schema_and_notes(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    directory = _make_video_dir(config, "1__111", "111", title="Video schema", status="ready")
    metadata_path = directory / "youtube_metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["dubbing"].update(
        {
            "status": "partial",
            "warnings": ["segment 10 edge-tts failed"],
            "failed_phrases": [
                {
                    "phrase_index": 10,
                    "error_code": "edge_close_1006",
                    "retries": 3,
                }
            ],
        }
    )
    metadata["subtitles"]["warnings"] = ["ocr small box ignored"]
    metadata["mask_fix"] = {
        "fixed": True,
        "note": "OCR+soft mask rerun mode=box_blur_feather",
    }
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 60000)
    client = _client(config)
    response = client.get("/api/videos")
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    row = rows[0]
    assert row["stt"] == "1"
    assert row["video_id"] == "111"
    assert row["title"] == "Video schema"
    assert row["duration"] == 60.0
    assert row["duration_s"] == 60.0
    assert row["duration_text"] == "01:00"
    assert row["status"] == "partial"
    assert row["dubbing_status"] == "partial"
    assert row["voice"] == "vi-VN-HoaiMyNeural"
    assert row["voice_used"] == "vi-VN-HoaiMyNeural"
    assert row["provider"] == "tokenrouter"
    assert row["translation_provider"] == "tokenrouter"
    assert row["source_gender"] == "female"
    assert row["mask_mode"] == "box_blur_feather"
    assert row["has_file"] is True
    assert row["has_video"] is True
    assert row["mask_fixed"] is True
    assert row["thumbnail_url"] == "/media/111/thumbnail.jpg"
    assert row["created_at"]
    assert any("phrase 10" in note or "edge_close_1006" in note for note in row["notes"])
    assert any("fix mask" in note.lower() for note in row["notes"])
    assert "segment 10 edge-tts failed" in row["warnings"]
    assert "ocr small box ignored" in row["warnings"]


def test_dashboard_stats_contract(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    _make_video_dir(config, "1__111", "111", title="Ready", status="ready")
    _make_video_dir(config, "2__222", "222", title="Failed", status="failed")
    _make_video_dir(config, "3__333", "333", title="Blocked", status="blocked_license")
    partial_dir = _make_video_dir(config, "4__444", "444", title="Partial", status="ready")
    meta = json.loads((partial_dir / "youtube_metadata.json").read_text(encoding="utf-8"))
    meta["dubbing"]["status"] = "partial"
    (partial_dir / "youtube_metadata.json").write_text(
        json.dumps(meta), encoding="utf-8"
    )
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(platform="douyin", video_id="555", url="https://www.douyin.com/video/555")
        )
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 1000)
    client = _client(config)
    payload = client.get("/api/stats").json()
    assert payload["total"] == 5
    assert payload["ready"] == 1
    assert payload["partial"] == 1
    assert payload["processing"] == 1
    assert payload["blocked"] == 1
    assert payload["failed"] == 1
    assert payload["blocked_failed"] == 2
    assert payload["skipped"] == 0
    assert "by_status" in payload
    combined = client.get("/api/videos", params={"status": "blocked_failed"}).json()
    assert {row["video_id"] for row in combined} == {"222", "333"}


def test_dashboard_thumbnail_auto_generated_scaled_jpeg(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    directory = _make_video_dir(config, "1__111", "111", title="Thumb auto")
    (directory / "thumbnail.jpg").unlink()
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append([str(part) for part in cmd])
        output = Path(cmd[-1])
        output.write_bytes(b"\xff\xd8\xff\xe0generated\xff\xd9")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("cn2yt.dashboard.subprocess.run", fake_run)
    generated = ensure_thumbnail(directory, directory / "edited.mp4", "ffmpeg")
    assert generated == directory / "thumbnail.jpg"
    assert calls
    cmd = calls[0]
    assert cmd[0] == "ffmpeg"
    assert cmd[cmd.index("-ss") + 1] == "1"
    vf = cmd[cmd.index("-vf") + 1]
    assert "scale=320:180" in vf
    assert cmd[cmd.index("-frames:v") + 1] == "1"

    (directory / "thumbnail.jpg").unlink()
    client = _client(config)
    response = client.get("/media/111/thumbnail.jpg")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/jpeg")
    assert response.content.startswith(b"\xff\xd8")
    assert len(calls) >= 2
    missing = client.get("/media/nope/thumbnail.jpg")
    assert missing.status_code == 404
    empty_dir = config.cleanup.keep_final_in / "douyin" / "9__999"
    empty_dir.mkdir(parents=True)
    no_video = client.get("/media/999/thumbnail.jpg")
    assert no_video.status_code == 404


def test_dashboard_parse_input_and_enqueue_multiline_table(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    client = _client(config)
    text = (
        "https://www.douyin.com/jingxuan?modal_id=7686439532220255488\n"
        "7716634663485757689\t士兵突击|abc\t0s\tblocked_license\n"
        "7686439532220255488\n"
        "rac rac\n"
    )
    parsed = client.post("/api/parse-input", json={"text": text})
    assert parsed.status_code == 200
    data = parsed.json()
    assert [entry["video_id"] for entry in data["entries"]] == [
        "7686439532220255488",
        "7716634663485757689",
    ]
    assert data["entries"][1]["source"] == "table_row"
    assert data["duplicates"] == 1
    assert data["invalid"][0]["raw"] == "rac rac"
    queued = client.post("/api/enqueue", json={"text": text, "run": False})
    assert queued.status_code == 200
    assert queued.json()["added"] == 2
    with StateDB(config.state.db_path) as state:
        assert state.get("douyin:7686439532220255488") is not None
        assert state.get("douyin:7716634663485757689") is not None


def test_dashboard_blocks_second_concurrent_batch_job(tmp_path: Path, monkeypatch) -> None:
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
            time.sleep(0.25)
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
        "/api/enqueue", json={"text": "7699409515608128138", "run": True}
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



def test_dashboard_reason_codes_for_blocked_and_failed(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    id_license = "1111111111111111111"
    id_download = "2222222222222222222"
    id_failed = "3333333333333333333"
    with StateDB(config.state.db_path) as state:
        for vid in (id_license, id_download, id_failed):
            state.add_candidate(
                Candidate(
                    platform="douyin",
                    video_id=vid,
                    url=f"https://www.douyin.com/video/{vid}",
                )
            )
        state.block(f"douyin:{id_license}", "blocked_license", "Chua xac minh duoc giay phep", category="license")
        state.block(
            f"douyin:{id_download}",
            "blocked_douyin_all_strategies_failed",
            "yt-dlp: ERROR: Failed to decrypt with DPAPI | avd: datacenter_ip_walled (chain=['douyin'])",
            category="douyin",
        )
        state.fail(f"douyin:{id_failed}", "download boom", retryable=True)
    client = _client(config)
    response = client.get("/api/videos")
    assert response.status_code == 200
    rows = {row["video_id"]: row for row in response.json()}
    for vid in (id_license, id_download, id_failed):
        for field in (
            "reason_code",
            "reason_message",
            "action_hint",
            "can_approve",
            "can_retry_download",
        ):
            assert field in rows[vid]
    license_row = rows[id_license]
    assert license_row["reason_code"] == "blocked_license"
    assert "approve" in license_row["reason_message"].lower()
    assert license_row["action_hint"] == "approve"
    assert license_row["can_approve"] is True
    assert license_row["can_retry_download"] is False
    download_row = rows[id_download]
    assert download_row["reason_code"] == "blocked_cookie_decrypt_failed"
    assert "cookie" in download_row["reason_message"].lower()
    assert "dpapi" in download_row["reason_message"].lower()
    assert download_row["action_hint"] == "configure_cookie"
    assert download_row["can_approve"] is False
    assert download_row["can_retry_download"] is True
    failed_row = rows[id_failed]
    assert failed_row["reason_code"] == "failed"
    assert failed_row["reason_message"]
    assert failed_row["can_retry_download"] is True
    parsed = client.post("/api/parse-input", json={"text": id_license}).json()
    entry = parsed["entries"][0]
    assert entry["can_approve"] is True
    assert entry["expected_action"] == "approve"
    assert "license gate" in entry["expected_label"].lower()
    parsed222 = client.post("/api/parse-input", json={"text": id_download}).json()
    entry222 = parsed222["entries"][0]
    assert entry222["can_retry_download"] is True
    assert entry222["expected_action"] == "retry"


def test_dashboard_approve_requires_confirm_and_resets_state(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="111",
                url="https://www.douyin.com/video/111",
            )
        )
        state.block("douyin:111", "blocked_license", "Chua xac minh duoc giay phep", category="license")
    client = _client(config)
    no_body = client.post("/api/videos/111/approve")
    assert no_body.status_code == 400
    missing_confirm = client.post("/api/videos/111/approve", json={"note": "x"})
    assert missing_confirm.status_code == 400
    false_confirm = client.post("/api/videos/111/approve", json={"confirm": False})
    assert false_confirm.status_code == 400
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:111")
        assert row is not None
        assert row["status"] == "blocked_license"
        assert row["license_override"] is False
    approved = client.post(
        "/api/videos/111/approve",
        json={"confirm": True, "note": "da xac minh giay phep"},
    )
    assert approved.status_code == 200
    payload = approved.json()
    assert payload["approved"] is True
    assert payload["id"] == "111"
    assert payload["status"] == "ready"
    assert payload["run_id"] is None
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:111")
        assert row is not None
        assert row["status"] == "discovered"
        assert row["license_override"] is True
        assert row["error"] is None
        assert "status_info" not in (row.get("meta") or {})
        audit_actions = [
            event["action"]
            for event in state._conn.execute(
                "SELECT action FROM audit WHERE video_key=? ORDER BY id", ("douyin:111",)
            )
        ]
        assert "license_approved" in audit_actions


def test_dashboard_approve_run_after_launches_job_and_rejects_non_license(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="111",
                url="https://www.douyin.com/video/111",
            )
        )
        state.block("douyin:111", "blocked_license", "no license", category="license")
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="222",
                url="https://www.douyin.com/video/222",
            )
        )
        state.block(
            "douyin:222",
            "blocked_douyin_all_strategies_failed",
            "avd: datacenter_ip_walled (chain=['douyin'])",
            category="douyin",
        )
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="333",
                url="https://www.douyin.com/video/333",
            )
        )
    captured: dict = {}

    def fake_start(cfg, logger, items, **kwargs):
        if kwargs.get("on_claimed"):
            kwargs["on_claimed"](items)
        captured["items"] = list(items)
        return "runapprove123", list(items), kwargs.get("duplicates", 0)

    monkeypatch.setattr("cn2yt.dashboard._start_background_job", fake_start)
    client = _client(config)
    download_resp = client.post(
        "/api/videos/222/approve", json={"confirm": True, "run_after": True}
    )
    assert download_resp.status_code == 409
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:222")
        assert row is not None
        assert row["status"] == "blocked_douyin_all_strategies_failed"
        assert row["license_override"] is False
    discovered_resp = client.post(
        "/api/videos/333/approve", json={"confirm": True, "run_after": True}
    )
    assert discovered_resp.status_code == 409
    assert client.post("/api/videos/missing/approve", json={"confirm": True}).status_code == 404

    approved = client.post(
        "/api/videos/111/approve", json={"confirm": True, "run_after": True}
    )
    assert approved.status_code == 200
    payload = approved.json()
    assert payload["status"] == "queued"
    assert payload["run_id"] == "runapprove123"
    assert payload["approved"] is True
    assert captured["items"][0]["video_id"] == "111"
    assert captured["items"][0]["status"] == "queued"
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:111")
        assert row is not None
        assert row["status"] == "discovered"
        assert row["license_override"] is True


def test_dashboard_retry_download_blocked(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="444",
                url="https://www.douyin.com/video/444",
            )
        )
        state.block(
            "douyin:444",
            "blocked_douyin_all_strategies_failed",
            "yt-dlp: Failed to decrypt with DPAPI | avd: datacenter_ip_walled",
            category="douyin",
        )
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="555",
                url="https://www.douyin.com/video/555",
            )
        )
        state.block("douyin:555", "blocked_license", "no license", category="license")
    captured: dict = {}

    def fake_start(cfg, logger, items, **kwargs):
        captured["items"] = list(items)
        return "runretry123", list(items), 0

    monkeypatch.setattr("cn2yt.dashboard._start_background_job", fake_start)
    client = _client(config)
    retry = client.post("/api/videos/444/retry", json={"force": True})
    assert retry.status_code == 200
    payload = retry.json()
    assert payload["status"] == "queued"
    assert payload["run_id"] == "runretry123"
    assert payload["reset"] is True
    assert captured["items"][0]["video_id"] == "444"
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:444")
        assert row is not None
        assert row["status"] == "discovered"
        assert row["error"] is None
        assert row["license_override"] is False
        audit_actions = [
            event["action"]
            for event in state._conn.execute(
                "SELECT action FROM audit WHERE video_key=? ORDER BY id", ("douyin:444",)
            )
        ]
        assert "retry_download" in audit_actions
    assert client.post("/api/videos/444/retry", json={"force": True}).status_code == 409
    assert client.post("/api/videos/555/retry", json={"force": True}).status_code == 409
    assert client.post("/api/videos/missing/retry", json={"force": True}).status_code == 404


def test_dashboard_enqueue_blocked_license_needs_approval_and_after_approve(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="7686439532220255488",
                url="https://www.douyin.com/video/7686439532220255488",
            )
        )
        state.block(
            "douyin:7686439532220255488",
            "blocked_license",
            "Chua xac minh duoc giay phep",
            category="license",
        )
    captured: dict = {}

    def fake_start(cfg, logger, items, **kwargs):
        if kwargs.get("on_claimed"):
            kwargs["on_claimed"](items)
        captured["items"] = list(items)
        return "runafterapprove", list(items), 0

    monkeypatch.setattr("cn2yt.dashboard._start_background_job", fake_start)
    client = _client(config)
    blocked = client.post(
        "/api/enqueue",
        json={
            "text": "https://www.douyin.com/jingxuan?modal_id=7686439532220255488",
            "run": True,
        },
    )
    assert blocked.status_code == 200
    payload = blocked.json()
    assert payload["run_id"] is None
    assert payload["status"] == "needs_approval"
    assert payload["needs_approval"] == 1
    assert payload["queued"] == 0
    assert payload["items"][0]["needs_approval"] is True
    assert payload["items"][0]["action_hint"] == "approve"
    assert payload["items"][0]["can_approve"] is True
    assert "captured" not in captured
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:7686439532220255488")
        assert row is not None
        assert row["status"] == "blocked_license"
        assert row["license_override"] is False

    retry_attempt = client.post(
        "/api/enqueue",
        json={
            "text": "https://www.douyin.com/jingxuan?modal_id=7686439532220255488",
            "run": True,
            "retry": True,
        },
    )
    assert retry_attempt.status_code == 200
    retry_payload = retry_attempt.json()
    assert retry_payload["run_id"] is None
    assert retry_payload["status"] == "needs_approval"
    assert "captured" not in captured
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:7686439532220255488")
        assert row is not None
        assert row["status"] == "blocked_license"
        assert row["license_override"] is False

    approved = client.post(
        "/api/videos/7686439532220255488/approve", json={"confirm": True}
    )
    assert approved.status_code == 200
    queued = client.post(
        "/api/enqueue",
        json={
            "text": "https://www.douyin.com/jingxuan?modal_id=7686439532220255488",
            "run": True,
        },
    )
    assert queued.status_code == 200
    data = queued.json()
    assert data["run_id"] == "runafterapprove"
    assert data["queued"] == 1
    assert data["items"][0]["needs_approval"] is False
    assert captured["items"][0]["video_id"] == "7686439532220255488"
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:7686439532220255488")
        assert row is not None
        assert row["status"] == "discovered"
        assert row["license_override"] is True


def test_dashboard_enqueue_retry_flag_resets_download_blocked(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    with StateDB(config.state.db_path) as state:
        for vid, err in (
            ("4444444444444444444", "avd: datacenter_ip_walled"),
            ("5555555555555555555", "yt-dlp: ERROR: Failed to decrypt with DPAPI"),
        ):
            state.add_candidate(
                Candidate(
                    platform="douyin",
                    video_id=vid,
                    url=f"https://www.douyin.com/video/{vid}",
                )
            )
            state.block(
                f"douyin:{vid}",
                "blocked_douyin_all_strategies_failed",
                err,
                category="douyin",
            )
    captured: dict = {}

    def fake_start(cfg, logger, items, **kwargs):
        if kwargs.get("on_claimed"):
            kwargs["on_claimed"](items)
        captured["items"] = list(items)
        return "runenqueueretry", list(items), 0

    monkeypatch.setattr("cn2yt.dashboard._start_background_job", fake_start)
    client = _client(config)
    no_retry = client.post("/api/enqueue", json={"text": "5555555555555555555", "run": True})
    assert no_retry.status_code == 200
    body = no_retry.json()
    assert body["run_id"] is None
    assert body["status"] == "needs_action"
    assert body["items"][0]["can_retry_download"] is True
    assert body["items"][0]["action_hint"] == "configure_cookie"
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:5555555555555555555")
        assert row is not None
        assert row["status"] == "blocked_douyin_all_strategies_failed"

    retried = client.post(
        "/api/enqueue", json={"text": "4444444444444444444", "run": True, "retry": True}
    )
    assert retried.status_code == 200
    payload = retried.json()
    assert payload["run_id"] == "runenqueueretry"
    assert payload["queued"] == 1
    assert captured["items"][0]["video_id"] == "4444444444444444444"
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:4444444444444444444")
        assert row is not None
        assert row["status"] == "discovered"
        assert row["error"] is None


def test_dashboard_rerun_mask_missing_source_returns_400(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    _make_video_dir(config, "1__111", "111", title="No source")
    client = _client(config)
    response = client.post("/api/videos/111/rerun-mask")
    assert response.status_code == 400
    assert "Khong con video goc sach" in response.json()["detail"]



def test_dashboard_enqueue_existing_ready_does_not_create_job(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    video_id = "7714996039913160441"
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id=video_id,
                url=f"https://www.douyin.com/video/{video_id}",
            )
        )
        state.set_ready(f"douyin:{video_id}")
    calls: list[str] = []

    def fake_start(cfg, logger, items, **kwargs):
        calls.append("started")
        return "should-not-start", list(items), 0

    monkeypatch.setattr("cn2yt.dashboard._start_background_job", fake_start)
    client = _client(config)
    response = client.post(
        "/api/enqueue",
        json={"text": f"https://www.douyin.com/jingxuan?modal_id={video_id}", "run": True},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["run_id"] is None
    assert payload["status"] == "exists"
    assert payload["queued"] == 0
    assert payload["items"][0]["expected_action"] == "exists"
    assert payload["items"][0]["status"] == "ready"
    assert calls == []



def test_dashboard_stage_fields_and_download_reason_codes(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    blocked_id = "7711391420342390054"
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id=blocked_id,
                url=f"https://www.douyin.com/video/{blocked_id}",
            )
        )
        state.block(
            f"douyin:{blocked_id}",
            "blocked_douyin_all_strategies_failed",
            "avd: HTTP 429 Too Many Requests",
            category="douyin",
            attempts=[
                {"strategy": "yt-dlp", "outcome": "failed", "reason_code": "blocked_cookie_decrypt_failed"},
                {"strategy": "avd", "outcome": "failed", "reason_code": "blocked_douyin_rate_limited"},
            ],
        )
    directory = _make_video_dir(config, "1__7715628488968208064", "7715628488968208064", title="Stage fields")
    meta_path = directory / "youtube_metadata.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["dubbing"].update(
        {
            "speaker_count": 2,
            "speakers": {
                "speaker_01": {"voice_id": "vi-VN-NamMinhNeural", "provider": "edge"},
                "speaker_02": {"voice_id": "vi-VN-HoaiMyNeural", "provider": "edge"},
            },
            "voice_mapping": {
                "video_id": "7715628488968208064",
                "speaker_count": 2,
                "speakers": {
                    "speaker_01": {"voice_id": "vi-VN-NamMinhNeural"},
                    "speaker_02": {"voice_id": "vi-VN-HoaiMyNeural"},
                },
            },
        }
    )
    meta["subtitles"].update({"segments_count": 3, "translation_provider": "tokenrouter", "translation_status": "ok"})
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    (directory / "segments.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr("cn2yt.dashboard.probe_duration_ms", lambda *a, **k: 1000)
    client = _client(config)
    rows = {row["video_id"]: row for row in client.get("/api/videos").json()}
    blocked = rows[blocked_id]
    assert blocked["reason_code"] == "blocked_douyin_rate_limited"
    assert blocked["action_hint"] == "retry_later"
    assert blocked["can_retry_download"] is True
    assert blocked["can_approve"] is False
    assert blocked["last_strategy"] == "avd"
    assert blocked["source_exists"] is False
    assert blocked["final_exists"] is False
    assert blocked["ocr_ran"] is False
    assert blocked["translation_ran"] is False
    assert blocked["dubbing_ran"] is False
    assert blocked["manual_action_required"] is True
    ready = rows["7715628488968208064"]
    assert ready["final_exists"] is True
    assert ready["ocr_ran"] is True
    assert ready["translation_ran"] is True
    assert ready["dubbing_ran"] is True
    assert ready["speaker_count"] == 2
    assert ready["voice_mapping"]["speakers"]["speaker_01"]["voice_id"] == "vi-VN-NamMinhNeural"
    assert ready["voice_mapping"]["speakers"]["speaker_02"]["voice_id"] == "vi-VN-HoaiMyNeural"
    assert ready["manual_action_required"] is False


def test_dashboard_approve_all_excludes_demo_and_runs(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    ids = ["7000000000000000011", "7000000000000000012"]
    with StateDB(config.state.db_path) as state:
        for vid in ids:
            state.add_candidate(Candidate(platform="douyin", video_id=vid, url=f"https://www.douyin.com/video/{vid}"))
            state.block(f"douyin:{vid}", "blocked_license", "no license", category="license")
        state.add_candidate(Candidate(platform="youtube", video_id="dQw4w9WgXcQ", url="https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        state.block("youtube:dQw4w9WgXcQ", "blocked_license", "no license", category="license")
    captured: dict = {}

    def fake_start(cfg, logger, items, **kwargs):
        captured["items"] = [item["video_id"] for item in items]
        return "runapproveall", list(items), kwargs.get("duplicates", 0)

    monkeypatch.setattr("cn2yt.dashboard._start_background_job", fake_start)
    client = _client(config)
    assert client.post("/api/videos/approve-all", json={}).status_code == 400
    resp = client.post(
        "/api/videos/approve-all",
        json={"confirm": True, "run_after": True, "ids": ids + ["dQw4w9WgXcQ"]},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["approved"] == 2
    assert payload["run_id"] == "runapproveall"
    assert set(captured["items"]) == set(ids)
    with StateDB(config.state.db_path) as state:
        for vid in ids:
            row = state.get(f"douyin:{vid}")
            assert row["license_override"] == 1
            assert row["status"] == "discovered"
        assert state.get("youtube:dQw4w9WgXcQ")["status"] == "blocked_license"
        assert state.get("youtube:dQw4w9WgXcQ")["license_override"] == 0
    page = client.get("/").text
    assert 'id="approveAllBtn"' in page
    assert 'id="approveAllModal"' in page
    assert 'id="approveAllConfirmCheck"' in page


def _write_watermark_config(tmp_path: Path, *, include_watermark: bool = True) -> Path:
    work = (tmp_path / "work").as_posix()
    library = (tmp_path / "library").as_posix()
    db = (tmp_path / "state.sqlite3").as_posix()
    lines = [
        "# keep this header comment",
        "app:",
        f'  workdir: "{work}"',
        f'  library_dir: "{library}"',
        "discovery:",
        "  keywords:",
        '    - "x"',
        "state:",
        f'  db_path: "{db}"',
    ]
    if include_watermark:
        lines.extend(
            [
                "watermark:",
                "  enabled: false",
                "  type: image",
                '  image_path: "assets/watermark.png"',
                "  position: bottom_right",
                "  opacity: 0.75",
                "  scale: 0.12",
                "  margin_percent: 3",
                "  # keep this block comment",
            ]
        )
    lines.extend(
        [
            "editor:",
            "  crf: 20",
            "dashboard:",
            "  refresh_seconds: 7",
        ]
    )
    path = tmp_path / "config.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _png_bytes() -> bytes:
    image = Image.new("RGBA", (64, 32), (0, 0, 0, 0))
    image.putpixel((4, 4), (255, 0, 0, 200))
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_dashboard_watermark_get_and_settings_persist(tmp_path: Path) -> None:
    config_path = _write_watermark_config(tmp_path)
    config = Config.load(config_path)
    client = _client(config)

    initial = client.get("/api/watermark")
    assert initial.status_code == 200
    initial_payload = initial.json()
    assert initial_payload["enabled"] is False
    assert initial_payload["position"] == "bottom_right"
    assert "top_right" in initial_payload["positions"]
    assert any(asset["path"] == "assets/watermark.png" for asset in initial_payload["assets"])

    payload = {
        "enabled": True,
        "type": "image",
        "image_path": "assets/watermark.png",
        "position": "top_right",
        "opacity": 0.6,
        "scale": 0.2,
        "margin_percent": 4,
        "start_seconds": 1.25,
        "end_seconds": 12.5,
        "text": "fallback",
        "text_color": "#FFFFFF",
        "crf": 20,
        "preset": "fast",
    }
    response = client.post("/api/watermark/settings", json=payload)
    assert response.status_code == 200
    saved_payload = response.json()["watermark"]
    assert saved_payload["enabled"] is True
    assert saved_payload["position"] == "top_right"
    assert saved_payload["opacity"] == 0.6
    assert saved_payload["scale"] == 0.2
    assert saved_payload["margin_percent"] == 4.0
    assert saved_payload["start_seconds"] == 1.25
    assert saved_payload["end_seconds"] == 12.5
    assert saved_payload["image_path"] == "assets/watermark.png"
    assert config.watermark.enabled is True
    assert config.watermark.position == "top_right"

    text = config_path.read_text(encoding="utf-8")
    assert "# keep this header comment" in text
    assert "refresh_seconds: 7" in text
    saved_yaml = yaml.safe_load(text)
    assert saved_yaml["discovery"]["keywords"] == ["x"]
    assert saved_yaml["dashboard"]["refresh_seconds"] == 7
    assert saved_yaml["watermark"]["enabled"] is True
    assert saved_yaml["watermark"]["position"] == "top_right"
    assert saved_yaml["watermark"]["opacity"] == 0.6
    assert saved_yaml["watermark"]["end_seconds"] == 12.5
    reloaded = Config.load(config_path)
    assert reloaded.watermark.enabled is True
    assert reloaded.watermark.position == "top_right"
    assert reloaded.watermark.opacity == 0.6
    assert reloaded.watermark.start_seconds == 1.25
    assert reloaded.watermark.end_seconds == 12.5

    previous_text = config_path.read_text(encoding="utf-8")
    for invalid in (
        {"opacity": 2},
        {"position": "middle_left"},
        {"start_seconds": 10, "end_seconds": 5},
        {"crf": 99},
    ):
        bad = client.post("/api/watermark/settings", json=invalid)
        assert bad.status_code == 400
        assert config_path.read_text(encoding="utf-8") == previous_text
        assert config.watermark.position == "top_right"
        assert config.watermark.opacity == 0.6


def test_dashboard_watermark_settings_appends_missing_block(tmp_path: Path) -> None:
    config_path = _write_watermark_config(tmp_path, include_watermark=False)
    config = Config.load(config_path)
    client = _client(config)
    response = client.post(
        "/api/watermark/settings",
        json={"enabled": True, "type": "text", "text": "brand", "position": "top_left"},
    )
    assert response.status_code == 200
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert raw["watermark"]["enabled"] is True
    assert raw["watermark"]["type"] == "text"
    assert raw["watermark"]["position"] == "top_left"
    assert raw["editor"]["crf"] == 20
    reloaded = Config.load(config_path)
    assert reloaded.watermark.enabled is True
    assert reloaded.watermark.type == "text"
    assert reloaded.watermark.position == "top_left"


def test_dashboard_watermark_upload_and_asset_serving(tmp_path: Path, monkeypatch) -> None:
    assets_dir = tmp_path / "assets"
    monkeypatch.setattr("cn2yt.dashboard.WATERMARK_ASSETS_DIR", assets_dir)
    config = make_config(tmp_path)
    client = _client(config)

    raw = _png_bytes()
    encoded = base64.b64encode(raw).decode("ascii")
    response = client.post(
        "/api/watermark/upload",
        json={"filename": "My Logo.PNG", "content_base64": "data:image/png;base64," + encoded},
    )
    assert response.status_code == 200
    uploaded = response.json()
    expected_name = f"watermark_{hashlib.sha256(raw).hexdigest()[:12]}.png"
    assert uploaded["name"] == expected_name
    assert uploaded["path"] == f"assets/{expected_name}"
    assert uploaded["url"] == f"/api/watermark/asset/{expected_name}"
    assert (assets_dir / expected_name).read_bytes() == raw

    served = client.get(f"/api/watermark/asset/{expected_name}")
    assert served.status_code == 200
    assert served.content == raw
    assert served.headers["content-type"].startswith("image/png")
    assert "default-src 'none'" in served.headers["content-security-policy"]
    assert "sandbox" in served.headers["content-security-policy"]
    assert served.headers["x-content-type-options"] == "nosniff"

    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="10"><rect width="20" height="10"/></svg>'
    svg_response = client.post(
        "/api/watermark/upload",
        json={"filename": "brand.svg", "content_base64": base64.b64encode(svg).decode("ascii")},
    )
    assert svg_response.status_code == 200
    svg_name = svg_response.json()["name"]
    served_svg = client.get(f"/api/watermark/asset/{svg_name}")
    assert served_svg.status_code == 200
    assert served_svg.content == svg
    assert served_svg.headers["content-type"].startswith("image/svg+xml")
    assert "default-src 'none'" in served_svg.headers["content-security-policy"]

    (assets_dir / "notes.txt").write_text("not an asset", encoding="utf-8")
    assert client.get("/api/watermark/asset/notes.txt").status_code == 404
    assert client.get("/api/watermark/asset/missing.png").status_code == 404
    assert client.get("/api/watermark/asset/..%2Fconfig.yaml").status_code == 404

    invalid_uploads = [
        {"filename": "logo.gif", "content_base64": base64.b64encode(b"GIF89a").decode("ascii")},
        {"filename": "logo.png", "content_base64": "not-base64!"},
        {"filename": "logo.png", "content_base64": base64.b64encode(b"not an image").decode("ascii")},
        {"filename": "logo.svg", "content_base64": base64.b64encode(b"<html>no svg</html>").decode("ascii")},
        {"filename": "empty.png", "content_base64": ""},
    ]
    for payload in invalid_uploads:
        bad = client.post("/api/watermark/upload", json=payload)
        assert bad.status_code == 400, payload["filename"]

    oversized = base64.b64encode(b"0" * (3 * 1024 * 1024 + 1)).decode("ascii")
    too_big = client.post("/api/watermark/upload", json={"filename": "big.png", "content_base64": oversized})
    assert too_big.status_code == 400


def test_dashboard_page_contains_watermark_ui(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    client = _client(config)
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    for token in (
        'id="watermarkBtn"',
        'id="watermarkModal"',
        'id="wmEnabled"',
        'id="wmType"',
        'id="wmAsset"',
        'id="wmFileInput"',
        'id="wmUploadBtn"',
        'id="wmText"',
        'id="wmPosition"',
        'id="wmOpacity"',
        'id="wmScale"',
        'id="wmMargin"',
        'id="wmStart"',
        'id="wmEnd"',
        'id="wmSaveBtn"',
        'id="wmPreviewStage"',
        'id="wmPreviewBg"',
        'id="wmPreviewOverlay"',
        "openWatermarkModal",
        "loadWatermarkSettings",
        "saveWatermarkSettings",
        "uploadWatermarkLogo",
        "updateWatermarkPreview",
        "/api/watermark/settings",
        "/api/watermark/upload",
        "wm-preview-overlay",
    ):
        assert token in html, token
