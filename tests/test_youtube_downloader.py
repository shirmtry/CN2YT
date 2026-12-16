from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytest

from cn2yt.config import Config
from cn2yt.downloader import Downloader
from cn2yt.errors import DownloadBlockedError, DownloadError
from cn2yt.models import (
    STATUS_BLOCKED_BOT_CHECK,
    STATUS_BLOCKED_LOGIN_REQUIRED,
    Candidate,
)


def make_config(tmp_path: Path, **youtube: object) -> Config:
    raw = {
        "app": {"workdir": str(tmp_path / "work"), "library_dir": str(tmp_path / "library")},
        "discovery": {"keywords": ["x"]},
        "youtube": {
            "client_secret_file": str(tmp_path / "client.json"),
            "token_file": str(tmp_path / "token.json"),
            **youtube,
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
    }
    return Config.from_dict(raw)


def candidate() -> Candidate:
    return Candidate(
        platform="youtube",
        video_id="NGpPTQlztBo",
        url="https://youtu.be/NGpPTQlztBo?si=secret",
    )


def completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["yt-dlp"], returncode=returncode, stdout=stdout, stderr=stderr)


def test_download_bot_check_blocks_once(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(1, stderr="ERROR: Sign in to confirm you're not a bot")

    monkeypatch.setattr("cn2yt.downloader.run_ytdlp", fake_run)
    downloader = Downloader(make_config(tmp_path), logging.getLogger("test"))

    with pytest.raises(DownloadBlockedError) as excinfo:
        downloader.download(candidate())

    assert excinfo.value.status == STATUS_BLOCKED_BOT_CHECK
    assert excinfo.value.category == "bot_check"
    assert len(calls) == 1


def test_download_passes_cookie_po_and_canonical_url(tmp_path: Path, monkeypatch) -> None:
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(1, stderr="ERROR: Sign in to confirm you're not a bot")

    monkeypatch.setattr("cn2yt.downloader.run_ytdlp", fake_run)
    downloader = Downloader(
        make_config(
            tmp_path,
            cookies_file=str(cookie_file),
            po_token_provider="http://127.0.0.1:4416",
        ),
        logging.getLogger("test"),
    )
    with pytest.raises(DownloadBlockedError):
        downloader.download(candidate())
    args = calls[0]
    assert "--cookies" in args
    assert str(cookie_file) in args
    assert "--extractor-args" in args
    assert "youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416" in args
    assert args[-1] == "https://www.youtube.com/watch?v=NGpPTQlztBo"
    assert not any("si=" in arg for arg in args)


def test_download_login_required_maps_status(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "cn2yt.downloader.run_ytdlp",
        lambda *a, **k: completed(1, stderr="ERROR: This video requires login"),
    )
    downloader = Downloader(make_config(tmp_path), logging.getLogger("test"))
    with pytest.raises(DownloadBlockedError) as excinfo:
        downloader.download(candidate())
    assert excinfo.value.status == STATUS_BLOCKED_LOGIN_REQUIRED


def test_download_youtube_disabled(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(args)
        return completed(0)

    monkeypatch.setattr("cn2yt.downloader.run_ytdlp", fake_run)
    downloader = Downloader(make_config(tmp_path, enabled=False), logging.getLogger("test"))
    with pytest.raises(DownloadError, match="dang tat"):
        downloader.download(candidate())
    assert calls == []


def test_download_missing_cookie_file(tmp_path: Path) -> None:
    missing = tmp_path / "missing-cookies.txt"
    downloader = Downloader(
        make_config(tmp_path, cookies_file=str(missing)),
        logging.getLogger("test"),
    )
    with pytest.raises(DownloadError, match="khong ton tai"):
        downloader.download(candidate())


def test_download_error_does_not_leak_cookie(tmp_path: Path, monkeypatch) -> None:
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("SESSION=SUPERSECRET\n", encoding="utf-8")

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        return completed(
            1,
            stderr=(
                "ERROR: Sign in to confirm you're not a bot | Cookie: SESSION=SUPERSECRET; "
                f"Authorization: Bearer TOPSECRET; --cookies {cookie_file}"
            ),
        )

    monkeypatch.setattr("cn2yt.downloader.run_ytdlp", fake_run)
    downloader = Downloader(
        make_config(tmp_path, cookies_file=str(cookie_file)),
        logging.getLogger("test"),
    )
    with pytest.raises(DownloadBlockedError) as excinfo:
        downloader.download(candidate())
    message = str(excinfo.value)
    assert "SUPERSECRET" not in message
    assert "TOPSECRET" not in message
    assert str(cookie_file) not in message
    assert "<redacted>" in message
