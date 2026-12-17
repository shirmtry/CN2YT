from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from cn2yt.config import Config
from cn2yt.douyin import (
    DouyinAttempt,
    DouyinResult,
    _parse_share_payload_safe,
    _run_avd,
    _safe_summary,
    _try_douyin_solver,
    download_douyin_via_strategies,
    normalize_douyin_url,
)
from cn2yt.downloader import Downloader
from cn2yt.errors import DownloadBlockedError
from cn2yt.link_parser import parse_video_ids
from cn2yt.media_validation import validate_media_file
from cn2yt.reason_codes import classify_status, detect_download_reason_code
from cn2yt.subtitles import SubtitleSegment
from cn2yt.dubbing import merge_phrase_segments
from cn2yt.voice_engine import (
    VoiceAssignmentError,
    assign_speakers_from_features,
    assign_voices_to_speakers,
    available_vietnamese_voices,
    validate_voice_id,
)

SIX_IDS = [
    "7711391420342390054",
    "7715628488968208064",
    "7719838045704925171",
    "7714945433566448906",
    "7719491306779136335",
    "7706478771020303652",
]


def make_config(tmp_path: Path) -> Config:
    raw = {
        "app": {"workdir": str(tmp_path / "work"), "library_dir": str(tmp_path / "library")},
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "cleanup": {"enabled": False},
    }
    return Config.from_dict(raw)


def make_valid_mp4(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 90))
    for i in range(12):
        frame = np.full((90, 160, 3), (30 + i * 5, 80, 140), dtype=np.uint8)
        writer.write(frame)
    writer.release()
    return path


def test_all_six_target_urls_parse() -> None:
    for vid in SIX_IDS:
        url = f"https://www.douyin.com/jingxuan?modal_id={vid}"
        assert normalize_douyin_url(url) == f"https://www.douyin.com/video/{vid}"
        parsed = parse_video_ids(url)
        assert [entry["video_id"] for entry in parsed.entries] == [vid]


def test_safe_share_parser_handles_none_malformed_and_missing_urls() -> None:
    meta, code, _ = _parse_share_payload_safe(None, "111")
    assert meta is None and code == "extractor_bug"
    meta, code, _ = _parse_share_payload_safe("not-json-object", "111")
    assert meta is None and code == "extractor_bug"
    meta, code, _ = _parse_share_payload_safe({}, "111")
    assert meta is None and code == "download_media_url_missing"
    weird = {
        "loaderData": {
            "video_(id)/page": {
                "videoInfoRes": {
                    "item_list": [
                        {
                            "aweme_id": "111",
                            "desc": "Video",
                            "video": {
                                "duration": 12000,
                                "play_addr": {"url_list": [None, "https://cdn.example/v.mp4"]},
                                "cover": {"url_list": [None, "https://cdn.example/c.jpg"]},
                            },
                            "author": {"nickname": "A", "avatar_medium": None},
                            "images": None,
                        }
                    ]
                }
            }
        }
    }
    meta, code, err = _parse_share_payload_safe(weird, "111")
    assert code == "" and meta is not None
    assert meta["play_url"] == "https://cdn.example/v.mp4"
    assert meta["is_gallery"] is False
    missing = {
        "loaderData": {
            "video_(id)/page": {
                "videoInfoRes": {
                    "item_list": [
                        {"aweme_id": "111", "video": {"play_addr": {"url_list": []}}, "images": []}
                    ]
                }
            }
        }
    }
    meta, code, err = _parse_share_payload_safe(missing, "111")
    assert meta is None and code == "download_media_url_missing"
    gallery = {
        "loaderData": {
            "video_(id)/page": {
                "videoInfoRes": {
                    "item_list": [
                        {
                            "aweme_id": "111",
                            "video": {},
                            "images": [{"url_list": ["https://cdn.example/i.jpg"]}],
                        }
                    ]
                }
            }
        }
    }
    meta, code, err = _parse_share_payload_safe(gallery, "111")
    assert meta is None and code == "download_media_url_missing"


def test_reason_code_mapping_distinguishes_real_causes() -> None:
    assert detect_download_reason_code("yt-dlp: ERROR: Failed to decrypt with DPAPI") == "blocked_cookie_decrypt_failed"
    assert detect_download_reason_code("HTTP Error 429: Too Many Requests") == "blocked_douyin_rate_limited"
    assert detect_download_reason_code("HTTP Error 404: Not Found") == "blocked_douyin_not_found"
    assert detect_download_reason_code("HTTP Error 403: Forbidden") == "blocked_cookies_needed"
    assert detect_download_reason_code("read operation timed out") == "download_timeout"
    assert detect_download_reason_code("Connection reset by peer") == "download_network_error"
    assert detect_download_reason_code("magic_byte mismatch; file is HTML") == "download_media_invalid"
    assert detect_download_reason_code("no_video_url > 无水印视频地址为空") == "download_media_url_missing"
    assert detect_download_reason_code("'NoneType' object is not iterable") == "extractor_bug"
    assert detect_download_reason_code("avd: datacenter_ip_walled") == "blocked_datacenter_ip"
    assert detect_download_reason_code("captcha required") == "blocked_douyin_access_challenge"
    assert detect_download_reason_code("not available in your country") == "blocked_region_restricted"
    assert detect_download_reason_code("video is private") == "blocked_douyin_private"
    group = classify_status("blocked_douyin_all_strategies_failed", "avd: datacenter_ip_walled")
    assert group["reason_code"] == "blocked_datacenter_ip"
    assert group["can_retry_download"] is True


def test_safe_summary_redacts_cookie_and_token_values() -> None:
    text = _safe_summary("ERROR cookie=SECRET123 authorization: BearerABC token=XYZ sessionid=ABCDEF")
    assert "SECRET123" not in text
    assert "BearerABC" not in text
    assert "ABCDEF" not in text
    assert "<redacted>" in text


def test_media_validation_rejects_html_partial_and_accepts_valid(tmp_path: Path) -> None:
    html = tmp_path / "fake.mp4"
    html.write_text("<html>not a video</html>", encoding="utf-8")
    report = validate_media_file(html)
    assert report["valid"] is False
    assert report["reason_code"] == "download_media_invalid"
    partial = tmp_path / "partial.mp4"
    partial.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 128)
    report = validate_media_file(partial)
    assert report["valid"] is False
    assert report["reason_code"] == "download_media_invalid"
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    assert validate_media_file(empty)["valid"] is False
    valid = make_valid_mp4(tmp_path / "ok.mp4")
    report = validate_media_file(valid, full_decode=True)
    assert report["valid"] is True
    assert report["has_video"] is True
    assert report["duration_s"] > 0
    assert len(report["sha256"]) == 64


def test_run_avd_slot_failure_preserves_root_cause(tmp_path: Path, monkeypatch) -> None:
    dest = tmp_path / "work"
    dest.mkdir()

    def fake_run(command, **kwargs):
        stderr = json.dumps(
            {"slot": "douyin:dtk_demo", "event": "douyin_slot_fail", "error": "HTTP 429 Too Many Requests"}
        )
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout=json.dumps({"status": "failed", "error": "datacenter_ip_walled", "extractor_chain": ["douyin"], "slots_tried": [{"extractor_name": "douyin", "failure_signal": "HTTP 429"}]}),
            stderr=stderr,
        )

    monkeypatch.setattr("cn2yt.douyin.avd_executable", lambda: "avd")
    monkeypatch.setattr("cn2yt.douyin.subprocess.run", fake_run)
    result = _run_avd("https://www.douyin.com/video/111", dest, logging.getLogger("test"))
    assert result.ok is False
    assert result.reason_code == "blocked_douyin_rate_limited"
    assert result.attempts[0].reason_code == "blocked_douyin_rate_limited"
    assert result.attempts[0].detail["slot_events"]


def test_run_avd_rejects_invalid_artifact_and_timeout(tmp_path: Path, monkeypatch) -> None:
    dest = tmp_path / "work"
    dest.mkdir()
    bad = dest / "bad.mp4"
    bad.write_text("<html>error page</html>", encoding="utf-8")

    def fake_ok(command, **kwargs):
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout=json.dumps({"status": "ok", "artifact_path": str(bad), "metadata": {"title": "x"}}),
            stderr="",
        )

    monkeypatch.setattr("cn2yt.douyin.avd_executable", lambda: "avd")
    monkeypatch.setattr("cn2yt.douyin.subprocess.run", fake_ok)
    result = _run_avd("https://www.douyin.com/video/111", dest, logging.getLogger("test"))
    assert result.ok is False
    assert result.reason_code == "download_media_invalid"
    assert not bad.exists()

    def fake_timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, timeout=1)

    monkeypatch.setattr("cn2yt.douyin.subprocess.run", fake_timeout)
    result = _run_avd("https://www.douyin.com/video/111", dest, logging.getLogger("test"))
    assert result.ok is False
    assert result.reason_code == "download_timeout"


def test_douyin_solver_none_malformed_missing_and_valid(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    dest = tmp_path / "solver"
    dest.mkdir()

    def run_with(payload=None, exc=None, valid=False):
        class FakeDownloader:
            def __init__(self, timeout=120):
                self.timeout = timeout

            def _fetch_share_page(self, aweme_id):
                if exc is not None:
                    raise exc
                return payload

            def download(self, url, path):
                if valid:
                    make_valid_mp4(Path(path))
                else:
                    Path(path).write_bytes(b"not-video")

        class FakeModule:
            DouyinDownloader = FakeDownloader

        import types
        import cn2yt.douyin as douyin_module

        monkeypatch.setattr(
            douyin_module,
            "importlib",
            types.SimpleNamespace(import_module=lambda name: FakeModule),
        )
        return _try_douyin_solver(
            "https://www.douyin.com/video/7711391420342390054",
            dest,
            logging.getLogger("test"),
            config=config,
        )

    result = run_with(payload=None)
    assert result.ok is False and result.reason_code == "extractor_bug"
    result = run_with(exc=ValueError("JSON decode error"))
    assert result.ok is False and result.reason_code == "extractor_bug"
    result = run_with(payload={})
    assert result.ok is False and result.reason_code == "download_media_url_missing"
    valid_payload = {
        "loaderData": {
            "video_(id)/page": {
                "videoInfoRes": {
                    "item_list": [
                        {
                            "aweme_id": "7711391420342390054",
                            "desc": "Solver video",
                            "video": {
                                "duration": 5000,
                                "play_addr": {"url_list": ["https://cdn.example/v.mp4"]},
                            },
                            "author": {"nickname": "Tac gia"},
                            "images": None,
                        }
                    ]
                }
            }
        }
    }
    result = run_with(payload=valid_payload, valid=True)
    assert result.ok is True
    assert result.provider == "DouyinSolver"
    assert Path(str(result.path)).is_file()
    assert result.metadata["title"] == "Solver video"


def test_aggregate_failure_preserves_attempts_and_secret_redaction(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    work = tmp_path / "douyin" / "7711391420342390054"
    monkeypatch.setattr(
        "cn2yt.douyin._try_douyin_solver",
        lambda *a, **k: DouyinResult(
            ok=False,
            attempts=[DouyinAttempt("DouyinSolver", False, "NoneType object is not iterable", reason_code="extractor_bug")],
            error="solver failed",
            reason_code="extractor_bug",
        ),
    )
    monkeypatch.setattr(
        "cn2yt.douyin._run_avd",
        lambda *a, **k: DouyinResult(
            ok=False,
            attempts=[DouyinAttempt("avd", False, "avd: HTTP 429 Too Many Requests", reason_code="blocked_douyin_rate_limited")],
            error="rate limited",
            reason_code="blocked_douyin_rate_limited",
        ),
    )
    result = download_douyin_via_strategies("https://www.douyin.com/video/7711391420342390054", work, config, logging.getLogger("test"))
    assert result.ok is False
    assert result.reason_code == "blocked_douyin_rate_limited"
    diag = json.loads((work / "download_diagnostics.json").read_text(encoding="utf-8"))
    assert len(diag["attempts"]) == 2
    assert {item["strategy"] for item in diag["attempts"]} == {"DouyinSolver", "avd"}
    assert diag["root_cause"] == "blocked_douyin_rate_limited"


def test_downloader_dpapi_attempt_kept_and_cookie_file_redacted(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    config.douyin.cookies_from_browser = "chrome"
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    config.douyin.cookies_file = cookie_file
    candidate = __import__("cn2yt.models", fromlist=["Candidate"]).Candidate(
        platform="douyin",
        video_id="7711391420342390054",
        url="https://www.douyin.com/video/7711391420342390054",
    )
    captured: list[list[str]] = []

    def fake_ytdlp(args, **kwargs):
        captured.append(list(args))
        return subprocess.CompletedProcess(args=args, returncode=1, stdout="", stderr="ERROR: Failed to decrypt with DPAPI for cookies.txt")

    def fake_strategy(url, workdir, cfg, logger):
        return DouyinResult(
            ok=False,
            attempts=[DouyinAttempt("avd", False, "HTTP 404 Not Found", reason_code="blocked_douyin_not_found")],
            error="all failed",
            reason_code="blocked_douyin_not_found",
            root_cause="blocked_douyin_not_found",
        )

    monkeypatch.setattr("cn2yt.downloader.run_ytdlp", fake_ytdlp)
    monkeypatch.setattr("cn2yt.downloader.download_douyin_via_strategies", fake_strategy)
    downloader = Downloader(config, logging.getLogger("test"))
    with pytest.raises(DownloadBlockedError) as excinfo:
        downloader.download(candidate)
    assert "--cookies" in captured[0]
    assert str(cookie_file) in captured[0]
    assert "--cookies-from-browser" not in captured[0]
    assert str(cookie_file) not in str(excinfo.value)
    diag = json.loads((downloader.workdir_for(candidate) / "download_diagnostics.json").read_text(encoding="utf-8"))
    reasons = {item["strategy"]: item["reason_code"] for item in diag["attempts"]}
    assert reasons.get("yt-dlp") == "blocked_cookie_decrypt_failed"


def test_voice_catalog_and_validation() -> None:
    voices = available_vietnamese_voices("edge")
    ids = {v["voice_id"] for v in voices}
    assert {"vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"} <= ids
    assert {"en-US-AvaMultilingualNeural", "en-US-AndrewMultilingualNeural"} <= ids
    assert validate_voice_id("vi-VN-HoaiMyNeural", "edge") is True
    assert validate_voice_id("en-US-AvaMultilingualNeural", "edge") is True
    assert validate_voice_id("vi-VN-FakeNeural", "edge") is False


def test_speaker_assignment_single_multi_and_uncertain() -> None:
    single = assign_speakers_from_features(
        [
            {"segment_id": "seg_0001", "f0_hz": 120.0, "confidence": 0.9},
            {"segment_id": "seg_0002", "f0_hz": 125.0, "confidence": 0.85},
        ]
    )
    assert single["speaker_count"] == 1
    assert {a["speaker_id"] for a in single["assignments"]} == {"speaker_01"}
    multi = assign_speakers_from_features(
        [
            {"segment_id": "seg_0001", "f0_hz": 115.0, "confidence": 0.9},
            {"segment_id": "seg_0002", "f0_hz": 210.0, "confidence": 0.92},
            {"segment_id": "seg_0003", "f0_hz": 118.0, "confidence": 0.88},
        ]
    )
    assert multi["speaker_count"] == 2
    ids = [a["speaker_id"] for a in multi["assignments"]]
    assert ids == ["speaker_01", "speaker_02", "speaker_01"]
    uncertain = assign_speakers_from_features(
        [
            {"segment_id": "seg_0001", "f0_hz": 0.0, "confidence": 0.0},
            {"segment_id": "seg_0002", "f0_hz": 140.0, "confidence": 0.1},
        ]
    )
    assert uncertain["speaker_count"] == 1
    assert {a["speaker_id"] for a in uncertain["assignments"]} == {"speaker_01"}


def test_voice_assignment_distinct_consistent_persistent_and_invalid(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    config.dubbing.voice = ""
    speaker_info = assign_speakers_from_features(
        [
            {"segment_id": "seg_0001", "f0_hz": 115.0, "confidence": 0.9},
            {"segment_id": "seg_0002", "f0_hz": 210.0, "confidence": 0.92},
        ]
    )
    mapping = assign_voices_to_speakers("7711391420342390054", speaker_info, config)
    voices = [item["voice_id"] for item in mapping["speakers"].values()]
    assert len(voices) == 2 and len(set(voices)) == 2
    assert mapping["unique_speech_voice_count"] == 2
    # Reprocessing reuses previous mapping unless explicit remap.
    custom = {
        "video_id": "7711391420342390054",
        "speakers": {
            "speaker_01": {"voice_id": "vi-VN-HoaiMyNeural"},
            "speaker_02": {"voice_id": "vi-VN-NamMinhNeural"},
        },
    }
    reused = assign_voices_to_speakers("7711391420342390054", speaker_info, config, existing_mapping=custom)
    assert reused["speakers"]["speaker_01"]["voice_id"] == "vi-VN-HoaiMyNeural"
    assert reused["speakers"]["speaker_02"]["voice_id"] == "vi-VN-NamMinhNeural"
    remapped = assign_voices_to_speakers(
        "7711391420342390054", speaker_info, config, existing_mapping=custom, remap_voices=True
    )
    assert remapped["speakers"]["speaker_01"]["voice_id"] == "vi-VN-NamMinhNeural"
    assert remapped["speakers"]["speaker_02"]["voice_id"] == "vi-VN-HoaiMyNeural"
    config.dubbing.voice = "vi-VN-NotRealNeural"
    with pytest.raises(VoiceAssignmentError):
        assign_voices_to_speakers("7711391420342390054", speaker_info, config)


def test_phrase_merge_does_not_merge_different_speakers(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    segments = [
        SubtitleSegment(0, 1000, "a", "Xin chao", speaker_id="speaker_01", speaker_confidence=0.9, voice_id="vi-VN-NamMinhNeural"),
        SubtitleSegment(1100, 2000, "b", "Ban khoe khong", speaker_id="speaker_02", speaker_confidence=0.9, voice_id="vi-VN-HoaiMyNeural"),
        SubtitleSegment(2100, 3000, "c", "Toi khoe", speaker_id="speaker_02", speaker_confidence=0.9, voice_id="vi-VN-HoaiMyNeural"),
    ]
    merged = merge_phrase_segments(segments, config.dubbing)
    assert len(merged) == 2
    assert merged[0].speaker_id == "speaker_01"
    assert merged[1].speaker_id == "speaker_02"
    assert merged[1].voice_id == "vi-VN-HoaiMyNeural"
    assert "Ban khoe khong" in merged[1].text_translated and "Toi khoe" in merged[1].text_translated


def test_tts_cache_key_varies_by_voice_video_segment_speaker(tmp_path: Path) -> None:
    from cn2yt.dubbing import tts_cache_path

    config = make_config(tmp_path)
    base = tts_cache_path(config, "edge", "Xin chao", "vi-VN-HoaiMyNeural", "+0%", video_id="v1", segment_id="seg_0001", speaker_id="speaker_01")
    same = tts_cache_path(config, "edge", "Xin chao", "vi-VN-HoaiMyNeural", "+0%", video_id="v1", segment_id="seg_0001", speaker_id="speaker_01")
    assert base == same
    assert base != tts_cache_path(config, "edge", "Xin chao", "vi-VN-NamMinhNeural", "+0%", video_id="v1", segment_id="seg_0001", speaker_id="speaker_01")
    assert base != tts_cache_path(config, "edge", "Xin chao", "vi-VN-HoaiMyNeural", "+0%", video_id="v2", segment_id="seg_0001", speaker_id="speaker_01")
    assert base != tts_cache_path(config, "edge", "Xin chao", "vi-VN-HoaiMyNeural", "+0%", video_id="v1", segment_id="seg_0002", speaker_id="speaker_01")
    assert base != tts_cache_path(config, "edge", "Xin chao", "vi-VN-HoaiMyNeural", "+0%", video_id="v1", segment_id="seg_0001", speaker_id="speaker_02")


def test_voice_pool_restricts_available_voices_and_rejects_invalid(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    config.dubbing.voice = ""
    config.dubbing.voice_pool = ["en-US-AvaMultilingualNeural", "en-US-AndrewMultilingualNeural"]
    speaker_info = assign_speakers_from_features(
        [
            {"segment_id": "seg_0001", "f0_hz": 115.0, "confidence": 0.9},
            {"segment_id": "seg_0002", "f0_hz": 210.0, "confidence": 0.92},
        ]
    )
    mapping = assign_voices_to_speakers("vid_pool", speaker_info, config)
    voices = [item["voice_id"] for item in mapping["speakers"].values()]
    assert voices == ["en-US-AndrewMultilingualNeural", "en-US-AvaMultilingualNeural"]
    assert mapping["available_voice_count"] == 2
    config.dubbing.voice_pool = ["vi-VN-NotRealNeural"]
    with pytest.raises(VoiceAssignmentError):
        assign_voices_to_speakers("vid_pool", speaker_info, config)
