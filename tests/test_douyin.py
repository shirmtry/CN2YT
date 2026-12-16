from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import pytest

from cn2yt.config import Config
from cn2yt.discovery.youtube import _probe_args
from cn2yt.douyin import (
    DouyinAttempt,
    DouyinResult,
    _run_avd,
    normalize_douyin_url,
    probe_douyin_url,
    redact_douyin_text,
)
from cn2yt.downloader import Downloader
from cn2yt.errors import DownloadBlockedError
from cn2yt.models import STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED, Candidate


def _make_valid_mp4(path: Path) -> Path:
    import cv2
    import numpy as np

    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 90)
    )
    for i in range(12):
        frame = np.full((90, 160, 3), (30 + i * 5, 80, 140), dtype=np.uint8)
        writer.write(frame)
    writer.release()
    return path


def test_normalize_modal_id_to_video() -> None:
    expected = "https://www.douyin.com/video/7718094648614456630"
    assert (
        normalize_douyin_url(
            "https://www.douyin.com/jingxuan?modal_id=7718094648614456630"
        )
        == expected
    )
    assert (
        normalize_douyin_url(
            "https://www.douyin.com/discover?modal_id=7718094648614456630"
        )
        == expected
    )
    assert normalize_douyin_url(expected) == expected
    assert normalize_douyin_url(normalize_douyin_url(expected)) == expected


def test_normalize_keeps_supported_forms() -> None:
    short = "https://v.douyin.com/abc123/"
    assert normalize_douyin_url(short) == "https://v.douyin.com/abc123"
    share = "https://www.iesdouyin.com/share/video/7718094648614456630?foo=1"
    assert (
        normalize_douyin_url(share)
        == "https://www.iesdouyin.com/share/video/7718094648614456630"
    )


def make_config(tmp_path: Path) -> Config:
    raw = {
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "cleanup": {"enabled": False},
    }
    return Config.from_dict(raw)


def douyin_candidate() -> Candidate:
    return Candidate(
        platform="douyin",
        video_id="7126745726494821640",
        url="https://www.douyin.com/video/7126745726494821640",
    )


def test_run_avd_parses_json_and_moves_artifact(tmp_path: Path, monkeypatch) -> None:
    dest = tmp_path / "work"
    nested = dest / "douyin"
    nested.mkdir(parents=True)
    artifact = nested / "7126745726494821640.mp4"
    _make_valid_mp4(artifact)

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout=json.dumps(
                {
                    "status": "ok",
                    "artifact_path": str(artifact),
                    "metadata": {
                        "title": "Demo",
                        "author": "Author",
                        "duration_s": 12.5,
                        "source_platform_post_id": "7126745726494821640",
                    },
                }
            ),
            stderr="",
        )

    monkeypatch.setattr("cn2yt.douyin.avd_executable", lambda: "avd")
    monkeypatch.setattr("cn2yt.douyin.subprocess.run", fake_run)
    monkeypatch.setattr(
        "cn2yt.douyin.validate_media_file",
        lambda path, **kwargs: {
            "valid": True,
            "reason_code": "",
            "reason": "ok",
            "size_bytes": Path(path).stat().st_size,
            "sha256": "abc",
        },
    )
    result = _run_avd("https://www.douyin.com/video/1", dest, logging.getLogger("test"))

    assert result.ok is True
    assert result.provider == "avd"
    assert Path(str(result.path)).parent == dest
    assert result.metadata["title"] == "Demo"


def test_douyin_avd_success_writes_info(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    candidate = douyin_candidate()
    downloader = Downloader(config, logging.getLogger("test"))

    def fake_strategy(url, workdir, cfg, logger):
        workdir.mkdir(parents=True, exist_ok=True)
        path = workdir / "7126745726494821640.mp4"
        _make_valid_mp4(path)
        return DouyinResult(
            ok=True,
            provider="avd",
            path=str(path),
            metadata={
                "title": "Douyin title",
                "author": "Douyin author",
                "duration_s": 20,
                "source_platform_post_id": "7126745726494821640",
            },
            attempts=[DouyinAttempt("avd", True)],
        )

    monkeypatch.setattr("cn2yt.downloader.download_douyin_via_strategies", fake_strategy)
    media = downloader.download(candidate)

    assert Path(media.path).is_file()
    assert media.info["title"] == "Douyin title"
    assert media.info["uploader"] == "Douyin author"
    info_path = Path(media.info_path or "")
    assert info_path.is_file()


def test_douyin_all_strategies_failed_blocks_without_infinite_retry(
    tmp_path: Path, monkeypatch
) -> None:
    config = make_config(tmp_path)
    config.douyin.cookies_from_browser = "chrome"
    candidate = douyin_candidate()
    downloader = Downloader(config, logging.getLogger("test"))
    yt_calls = 0

    monkeypatch.setattr(
        "cn2yt.downloader.download_douyin_via_strategies",
        lambda *a, **k: DouyinResult(
            ok=False,
            attempts=[
                DouyinAttempt("douyin_solver", False, "chua cai dat"),
                DouyinAttempt("avd", False, "public demo unavailable"),
            ],
            error="Tat ca strategy Douyin deu that bai",
        ),
    )

    def fake_ytdlp(args, **kwargs):
        nonlocal yt_calls
        yt_calls += 1
        return subprocess.CompletedProcess(
            args=args,
            returncode=1,
            stdout="",
            stderr="ERROR: login required",
        )

    monkeypatch.setattr("cn2yt.downloader.run_ytdlp", fake_ytdlp)

    with pytest.raises(DownloadBlockedError) as excinfo:
        downloader.download(candidate)

    assert excinfo.value.status == STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED
    assert excinfo.value.category == "douyin_all_strategies_failed"
    assert "douyin_solver" in str(excinfo.value)
    assert "avd" in str(excinfo.value)
    assert yt_calls == 1


def test_douyin_ytdlp_fallback_uses_browser_cookies(tmp_path: Path, monkeypatch) -> None:
    raw = {
        "app": {"workdir": str(tmp_path / "work"), "library_dir": str(tmp_path / "library")},
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "downloader": {"cookies_from_browser": "chrome"},
    }
    config = Config.from_dict(raw)
    downloader = Downloader(config, logging.getLogger("test"))
    captured: list[list[str]] = []
    monkeypatch.setattr(
        "cn2yt.downloader.download_douyin_via_strategies",
        lambda *a, **k: DouyinResult(ok=False, attempts=[DouyinAttempt("avd", False, "walled")]),
    )

    def fake_ytdlp(args, **kwargs):
        captured.append(args)
        return subprocess.CompletedProcess(args=args, returncode=1, stdout="", stderr="ERROR: login")

    monkeypatch.setattr("cn2yt.downloader.run_ytdlp", fake_ytdlp)
    with pytest.raises(DownloadBlockedError):
        downloader.download(douyin_candidate())
    assert "--cookies-from-browser" in captured[0]
    assert "chrome" in captured[0]


def test_probe_douyin_avd_success(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)

    def fake_strategy(url, workdir, cfg, logger):
        return DouyinResult(
            ok=True,
            provider="avd",
            path=str(tmp_path / "probe.mp4"),
            metadata={
                "title": "Probe title",
                "author": "Probe author",
                "duration_s": 30,
                "source_platform_post_id": "7126745726494821640",
                "thumbnail_url": "https://example.com/t.jpg",
            },
            attempts=[DouyinAttempt("avd", True)],
        )

    monkeypatch.setattr("cn2yt.douyin.download_douyin_via_strategies", fake_strategy)
    result = probe_douyin_url(
        "https://www.douyin.com/video/7126745726494821640", config, logging.getLogger("test")
    )
    assert result["ok"] is True
    assert result["title"] == "Probe title"
    assert result["uploader"] == "Probe author"
    assert result["play_url"].endswith("probe.mp4")
    assert result["blocked_status"] is None


def test_probe_douyin_all_fail_reports_status(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    config.douyin.cookies_from_browser = "chrome"
    monkeypatch.setattr(
        "cn2yt.douyin.download_douyin_via_strategies",
        lambda *a, **k: DouyinResult(
            ok=False,
            attempts=[DouyinAttempt("avd", False, "demo down")],
            error="Tat ca strategy Douyin deu that bai: avd: demo down",
        ),
    )
    monkeypatch.setattr(
        "cn2yt.discovery.youtube.probe_with_ytdlp",
        lambda *a, **k: {
            "ok": False,
            "error_category": "login_required",
            "extractor_error": "login required",
        },
    )
    result = probe_douyin_url(
        "https://www.douyin.com/video/7126745726494821640", config, logging.getLogger("test")
    )
    assert result["ok"] is False
    assert result["error_category"] == "douyin_all_strategies_failed"
    assert result["blocked_status"] == STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED
    assert "avd" in result["extractor_error"]
    assert "yt-dlp" in result["extractor_error"]

def yt_ok() -> dict:
    return {
        "ok": True,
        "platform": "douyin",
        "id": "7718094648614456630",
        "title": "YT title",
        "uploader": "YT author",
        "duration": 12,
        "availability": "public",
        "is_live": False,
        "requires_login": False,
        "is_private": False,
        "is_age_restricted": False,
        "webpage_url": "https://www.douyin.com/video/7718094648614456630",
        "extractor_error": "",
        "error_category": "none",
        "blocked_status": None,
        "license": "",
        "view_count": 0,
        "thumbnail": "",
    }


def test_probe_prefers_ytdlp_when_cookie_configured(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    config.douyin.cookies_from_browser = "chrome"
    monkeypatch.setattr("cn2yt.discovery.youtube.probe_with_ytdlp", lambda *a, **k: yt_ok())
    monkeypatch.setattr(
        "cn2yt.douyin.download_douyin_via_strategies",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("strategy should not run")),
    )
    result = probe_douyin_url(
        "https://www.douyin.com/jingxuan?modal_id=7718094648614456630",
        config,
        logging.getLogger("test"),
    )
    assert result["ok"] is True
    assert result["title"] == "YT title"
    assert result["webpage_url"] == "https://www.douyin.com/video/7718094648614456630"
    assert result["play_url"] == result["webpage_url"]


def test_probe_ytdlp_fail_then_solver(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    config.douyin.cookies_from_browser = "chrome"
    monkeypatch.setattr(
        "cn2yt.discovery.youtube.probe_with_ytdlp",
        lambda *a, **k: {
            "ok": False,
            "error_category": "login_required",
            "extractor_error": "Fresh cookies are needed",
        },
    )
    monkeypatch.setattr(
        "cn2yt.douyin.download_douyin_via_strategies",
        lambda *a, **k: DouyinResult(
            ok=True,
            provider="DouyinSolver",
            path=str(tmp_path / "video.mp4"),
            metadata={
                "title": "Solver title",
                "author": "Solver author",
                "duration_s": 30,
                "source_platform_post_id": "7718094648614456630",
            },
            attempts=[DouyinAttempt("DouyinSolver", True)],
        ),
    )
    result = probe_douyin_url(
        "https://www.douyin.com/video/7718094648614456630",
        config,
        logging.getLogger("test"),
    )
    assert result["ok"] is True
    assert result["title"] == "Solver title"


def test_probe_skips_ytdlp_without_cookie_config(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    calls = 0

    def fake_yt(*args, **kwargs):
        nonlocal calls
        calls += 1
        return yt_ok()

    monkeypatch.setattr("cn2yt.discovery.youtube.probe_with_ytdlp", fake_yt)
    monkeypatch.setattr(
        "cn2yt.douyin.download_douyin_via_strategies",
        lambda *a, **k: DouyinResult(
            ok=True,
            provider="DouyinSolver",
            path=str(tmp_path / "video.mp4"),
            metadata={"title": "Solver", "author": "A", "duration_s": 1},
            attempts=[DouyinAttempt("DouyinSolver", True)],
        ),
    )
    result = probe_douyin_url(
        "https://www.douyin.com/video/7718094648614456630",
        config,
        logging.getLogger("test"),
    )
    assert result["ok"] is True
    assert calls == 0


def test_cookie_file_passed_instead_of_browser(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    config.douyin.cookies_file = cookie_file
    config.douyin.cookies_from_browser = "chrome"
    args = _probe_args(
        "https://www.douyin.com/video/7718094648614456630", config, "douyin"
    )
    assert "--cookies" in args
    assert str(cookie_file) in args
    assert "--cookies-from-browser" not in args


def test_cookie_file_path_redacted(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("secret", encoding="utf-8")
    config.douyin.cookies_file = cookie_file
    text = redact_douyin_text(f"error while reading {cookie_file}", config)
    assert str(cookie_file) not in text
    assert "<redacted-cookie-file>" in text
