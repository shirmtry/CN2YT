from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import pytest

from cn2yt.config import Config
from cn2yt.discovery import youtube as yt
from cn2yt.models import (
    STATUS_BLOCKED_AGE_RESTRICTED,
    STATUS_BLOCKED_BOT_CHECK,
    STATUS_BLOCKED_DRM_OR_PAID,
    STATUS_BLOCKED_LOGIN_REQUIRED,
    STATUS_BLOCKED_PRIVATE_VIDEO,
    STATUS_BLOCKED_UNAVAILABLE,
)
from cn2yt.ytdlp import _redacted_command

URL = "https://youtu.be/NGpPTQlztBo?si=p7ZMli30ZrsLq6zb"


def make_config(tmp_path: Path, **youtube: object) -> Config:
    raw = {
        "discovery": {"keywords": ["x"]},
        "youtube": {
            "client_secret_file": str(tmp_path / "client.json"),
            "token_file": str(tmp_path / "token.json"),
            **youtube,
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
    }
    return Config.from_dict(raw)


def completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["yt-dlp"], returncode=returncode, stdout=stdout, stderr=stderr)


def info_payload(**overrides: object) -> str:
    info = {
        "id": "NGpPTQlztBo",
        "title": "Demo video",
        "uploader": "Demo uploader",
        "duration": 433,
        "availability": "public",
        "is_live": False,
        "age_limit": 0,
        "webpage_url": "https://www.youtube.com/watch?v=NGpPTQlztBo",
        "license": "",
        "view_count": 123,
        "thumbnail": "https://i.ytimg.com/vi/NGpPTQlztBo/hqdefault.jpg",
    }
    info.update(overrides)
    return json.dumps(info)


@pytest.mark.parametrize(
    ("message", "category", "status"),
    [
        (
            "ERROR: [youtube] NGpPTQlztBo: Sign in to confirm you're not a bot. Use --cookies",
            "bot_check",
            STATUS_BLOCKED_BOT_CHECK,
        ),
        (
            "ERROR: [youtube] NGpPTQlztBo: This video requires login",
            "login_required",
            STATUS_BLOCKED_LOGIN_REQUIRED,
        ),
        (
            "ERROR: [youtube] NGpPTQlztBo: Private video. Sign in if you've been granted access",
            "private_video",
            STATUS_BLOCKED_PRIVATE_VIDEO,
        ),
        (
            "ERROR: [youtube] NGpPTQlztBo: Sign in to confirm your age",
            "age_restricted",
            STATUS_BLOCKED_AGE_RESTRICTED,
        ),
        (
            "ERROR: [youtube] NGpPTQlztBo: This video is protected by DRM",
            "drm_or_paid",
            STATUS_BLOCKED_DRM_OR_PAID,
        ),
        (
            "ERROR: [youtube] NGpPTQlztBo: Video unavailable",
            "unavailable",
            STATUS_BLOCKED_UNAVAILABLE,
        ),
    ],
)
def test_probe_classifies_blocked_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
    category: str,
    status: str,
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(1, stderr=message)

    monkeypatch.setattr(yt, "run_ytdlp", fake_run)
    result = yt.probe_youtube_url(URL, make_config(tmp_path, max_probe_retries=5))

    assert result["ok"] is False
    assert result["error_category"] == category
    assert result["blocked_status"] == status
    assert result["id"] is None
    assert len(calls) == 1


def test_probe_bot_check_does_not_retry_by_default(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(1, stderr="Sign in to confirm you're not a bot")

    monkeypatch.setattr(yt, "run_ytdlp", fake_run)
    result = yt.probe_youtube_url(URL, make_config(tmp_path, max_probe_retries=5))
    assert result["error_category"] == "bot_check"
    assert len(calls) == 1


def test_probe_bot_check_retry_opt_in_is_finite(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(1, stderr="Sign in to confirm you're not a bot")

    monkeypatch.setattr(yt, "run_ytdlp", fake_run)
    result = yt.probe_youtube_url(
        URL,
        make_config(tmp_path, max_probe_retries=2, allow_bot_check_retry=True),
    )
    assert result["error_category"] == "bot_check"
    assert len(calls) == 3


def test_probe_network_error_retries_finite(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(1, stderr="Unable to download webpage: timed out")

    monkeypatch.setattr(yt, "run_ytdlp", fake_run)
    result = yt.probe_youtube_url(URL, make_config(tmp_path, max_probe_retries=1))
    assert result["error_category"] == "network_error"
    assert result["blocked_status"] is None
    assert len(calls) == 2


def test_probe_success(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(yt, "run_ytdlp", lambda *a, **k: completed(0, stdout=info_payload()))
    result = yt.probe_youtube_url(URL, make_config(tmp_path))
    assert result["ok"] is True
    assert result["error_category"] == "none"
    assert result["id"] == "NGpPTQlztBo"
    assert result["title"] == "Demo video"
    assert result["uploader"] == "Demo uploader"
    assert result["duration"] == 433
    assert result["availability"] == "public"
    assert result["is_live"] is False
    assert result["requires_login"] is False
    assert result["is_private"] is False
    assert result["is_age_restricted"] is False
    assert result["webpage_url"] == "https://www.youtube.com/watch?v=NGpPTQlztBo"
    assert result["extractor_error"] == ""


def test_probe_success_private_and_age_from_info(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        yt,
        "run_ytdlp",
        lambda *a, **k: completed(0, stdout=info_payload(availability="private")),
    )
    result = yt.probe_youtube_url(URL, make_config(tmp_path))
    assert result["ok"] is False
    assert result["error_category"] == "private_video"
    assert result["blocked_status"] == STATUS_BLOCKED_PRIVATE_VIDEO
    assert result["is_private"] is True

    monkeypatch.setattr(
        yt,
        "run_ytdlp",
        lambda *a, **k: completed(0, stdout=info_payload(age_limit=18)),
    )
    result = yt.probe_youtube_url(URL, make_config(tmp_path))
    assert result["ok"] is False
    assert result["error_category"] == "age_restricted"
    assert result["is_age_restricted"] is True


def test_probe_blocks_live_stream(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        yt,
        "run_ytdlp",
        lambda *a, **k: completed(0, stdout=info_payload(is_live=True, live_status="is_live")),
    )
    result = yt.probe_youtube_url(URL, make_config(tmp_path))
    assert result["ok"] is False
    assert result["is_live"] is True
    assert result["error_category"] == "unavailable"


def test_probe_missing_cookie_file_fails_without_running_ytdlp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(0, stdout=info_payload())

    monkeypatch.setattr(yt, "run_ytdlp", fake_run)
    missing = tmp_path / "missing-cookies.txt"
    result = yt.probe_youtube_url(URL, make_config(tmp_path, cookies_file=str(missing)))
    assert result["ok"] is False
    assert result["error_category"] == "unknown"
    assert "khong ton tai" in result["extractor_error"]
    assert calls == []


def test_probe_does_not_leak_cookie_or_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\nSESSION=SUPERSECRET\n", encoding="utf-8")

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        return completed(
            1,
            stderr=(
                "ERROR: Cookie: SESSION=SUPERSECRET; Authorization: Bearer TOPSECRET; "
                f"--cookies {cookie_file}"
            ),
        )

    monkeypatch.setattr(yt, "run_ytdlp", fake_run)
    caplog.set_level(logging.DEBUG)
    result = yt.probe_youtube_url(
        URL,
        make_config(tmp_path, cookies_file=str(cookie_file), max_probe_retries=0),
    )
    combined = result["extractor_error"] + "\n" + caplog.text
    assert "SUPERSECRET" not in combined
    assert "TOPSECRET" not in combined
    assert "cookies.txt" not in combined
    assert "<redacted>" in result["extractor_error"]


def test_canonical_url_strips_share_token() -> None:
    assert yt.canonical_youtube_url(URL) == "https://www.youtube.com/watch?v=NGpPTQlztBo"


def test_youtube_extractor_args_forms(tmp_path: Path) -> None:
    assert yt.youtube_extractor_args("") == []
    assert yt.youtube_extractor_args("bgutil-http") == []
    assert yt.youtube_extractor_args("http://127.0.0.1:4416") == [
        "--extractor-args",
        "youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416",
    ]
    raw = "youtubepot-bgutilscript:script_path=C:/pot/server.js"
    assert yt.youtube_extractor_args(raw) == ["--extractor-args", raw]


def test_redacted_command_hides_cookie_values() -> None:
    command = ["yt-dlp", "--cookies", "C:/secret/cookies.txt", "--username", "user", "URL"]
    redacted = " ".join(_redacted_command(command))
    assert "cookies.txt" not in redacted
    assert "--username <redacted>" in redacted
    assert redacted.count("<redacted>") == 2


def test_probe_passes_cookie_and_po_token_args(tmp_path: Path, monkeypatch) -> None:
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(0, stdout=info_payload())

    monkeypatch.setattr(yt, "run_ytdlp", fake_run)
    config = make_config(
        tmp_path,
        cookies_file=str(cookie_file),
        po_token_provider="youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416",
    )
    result = yt.probe_youtube_url(URL, config)
    assert result["ok"] is True
    args = calls[0]
    assert "--cookies" in args
    assert str(cookie_file) in args
    assert "--extractor-args" in args
    assert "youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416" in args
    assert args[-1] == "https://www.youtube.com/watch?v=NGpPTQlztBo"


def test_po_token_provider_plugin_check(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        yt,
        "run_ytdlp",
        lambda *a, **k: completed(
            0,
            stdout="youtube\nyoutubepot-bgutilhttp\nyoutubepot-bgutilscript\n",
        ),
    )
    level, detail = yt.po_token_provider_status("bgutil-http", "")
    assert level == "OK"
    assert "bgutil" in detail


def test_probe_generic_bilibili(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        yt,
        "run_ytdlp",
        lambda *a, **k: completed(0, stdout=info_payload(id="BV1xx411c7mD", title="Bili demo")),
    )
    result = yt.probe_url("https://www.bilibili.com/video/BV1xx411c7mD", make_config(tmp_path))
    assert result["ok"] is True
    assert result["platform"] == "bilibili"
    assert result["id"] == "BV1xx411c7mD"
