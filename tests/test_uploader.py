from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from cn2yt.config import Config
from cn2yt.errors import UploadError
from cn2yt.models import Localization
from cn2yt.uploader import YouTubeUploader


def make_config(tmp_path: Path, dry_run: bool = True) -> Config:
    raw = {
        "discovery": {"keywords": ["x"]},
        "youtube": {
            "dry_run": dry_run,
            "client_secret_file": str(tmp_path / "missing-secret.json"),
            "token_file": str(tmp_path / "missing-token.json"),
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
    }
    return Config.from_dict(raw)


def localization() -> Localization:
    return Localization(
        title="Tiêu đề video",
        description="Mô tả video\n\nNguồn: https://example.com/v/1",
        tags=["demo", "video"],
        hashtags=["demo", "video"],
        language="en",
        translation_provider="tokenrouter",
        translation_status="ok",
        translation_target_language="en",
        translation_warnings=[],
    )


def test_dry_run_writes_manifest(tmp_path: Path) -> None:
    config = make_config(tmp_path, dry_run=True)
    uploader = YouTubeUploader(config, logging.getLogger("test"))
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 1024)
    source = {
        "platform": "youtube",
        "video_id": "NGpPTQlztBo",
        "url": "https://www.youtube.com/watch?v=NGpPTQlztBo",
    }

    result = uploader.upload(localization(), video, source=source)
    assert result.dry_run is True
    assert result.video_id.startswith("dryrun-")

    manifests = list((tmp_path / "upload_manifests").glob("*.json"))
    assert len(manifests) == 1
    payload = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert payload["dry_run"] is True
    assert payload["source"] == source
    assert payload["translation"]["provider_used"] == "tokenrouter"
    assert payload["translation"]["status"] == "ok"
    assert payload["translation"]["target_language"] == "en"
    assert payload["request_body"]["snippet"]["title"] == "Tiêu đề video"
    assert payload["request_body"]["status"]["privacyStatus"] == "private"
    assert payload["result"]["dry_run"] is True


def test_block_manifest_contains_source_and_reason(tmp_path: Path) -> None:
    config = make_config(tmp_path, dry_run=True)
    uploader = YouTubeUploader(config, logging.getLogger("test"))
    source = {
        "platform": "youtube",
        "video_id": "NGpPTQlztBo",
        "url": "https://www.youtube.com/watch?v=NGpPTQlztBo",
        "title": "Demo",
    }
    path = uploader.write_block_manifest(
        source,
        "blocked_bot_check",
        "Sign in to confirm you're not a bot",
        {"probe": {"error_category": "bot_check"}},
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["blocked"] is True
    assert payload["status"] == "blocked_bot_check"
    assert payload["source"] == source
    assert payload["block_reason"].startswith("Sign in")
    assert payload["dry_run"] is True


def test_authenticate_without_secret_fails_clearly(tmp_path: Path) -> None:
    config = make_config(tmp_path, dry_run=True)
    uploader = YouTubeUploader(config, logging.getLogger("test"))
    with pytest.raises(UploadError) as excinfo:
        uploader.authenticate()
    assert "client secret" in str(excinfo.value).lower() or "token" in str(excinfo.value).lower()
