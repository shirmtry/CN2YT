from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from cn2yt import cli
from cn2yt.config import Config
from cn2yt.models import RunStats


def write_config(tmp_path: Path, *, dry_run: bool = True) -> Path:
    config = {
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "discovery": {"keywords": ["x"]},
        "youtube": {
            "enabled": True,
            "dry_run": dry_run,
            "client_secret_file": str(tmp_path / "client.json"),
            "token_file": str(tmp_path / "token.json"),
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
    }
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def blocked_probe() -> dict:
    return {
        "ok": False,
        "platform": "youtube",
        "id": "NGpPTQlztBo",
        "title": "",
        "uploader": "",
        "duration": None,
        "availability": "public",
        "is_live": False,
        "requires_login": False,
        "is_private": False,
        "is_age_restricted": False,
        "webpage_url": "https://www.youtube.com/watch?v=NGpPTQlztBo",
        "extractor_error": "Sign in to confirm you're not a bot",
        "error_category": "bot_check",
        "error_hint": "update yt-dlp / cookies",
        "blocked_status": "blocked_bot_check",
        "license": "",
        "view_count": 0,
        "thumbnail": "",
    }


@pytest.fixture(autouse=True)
def quiet_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "setup_logging", lambda *a, **k: logging.getLogger("test"))


def test_cli_probe_youtube_prints_classification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = write_config(tmp_path)
    monkeypatch.setattr(cli, "probe_url", lambda *a, **k: blocked_probe())

    rc = cli.main(["--config", str(config_path), "probe", "https://youtu.be/NGpPTQlztBo"])

    output = capsys.readouterr().out
    assert rc == 1
    assert "bot_check" in output
    assert "blocked_bot_check" in output
    assert "update yt-dlp" in output


def test_cli_probe_json(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = write_config(tmp_path)
    monkeypatch.setattr(cli, "probe_url", lambda *a, **k: blocked_probe())

    rc = cli.main(
        ["--config", str(config_path), "probe", "https://youtu.be/NGpPTQlztBo", "--json"]
    )

    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["error_category"] == "bot_check"


class FakePipeline:
    instances: list["FakePipeline"] = []

    def __init__(self, config: Config, logger: logging.Logger, dry_run: bool | None = None) -> None:
        self.config = config
        self.dry_run = dry_run
        self.run_url_args: tuple[str, str] | None = None
        self.closed = False
        self.stats = RunStats(discovered=1, processed=1, blocked=1)
        FakePipeline.instances.append(self)

    def run_url(self, url: str, source: str = "youtube") -> RunStats:
        self.run_url_args = (url, source)
        return self.stats

    def close(self) -> None:
        self.closed = True


def test_cli_run_youtube_defaults_to_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = write_config(tmp_path, dry_run=False)
    FakePipeline.instances.clear()
    monkeypatch.setattr(cli, "Pipeline", FakePipeline)

    rc = cli.main(
        [
            "--config",
            str(config_path),
            "run",
            "--source",
            "youtube",
            "--url",
            "https://youtu.be/NGpPTQlztBo",
        ]
    )

    assert rc == 0
    assert len(FakePipeline.instances) == 1
    pipeline = FakePipeline.instances[0]
    assert pipeline.dry_run is True
    assert pipeline.run_url_args == ("https://youtu.be/NGpPTQlztBo", "youtube")
    assert pipeline.closed is True
    assert json.loads(capsys.readouterr().out)["blocked"] == 1


def test_cli_run_youtube_live_requires_dry_run_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = write_config(tmp_path, dry_run=True)
    FakePipeline.instances.clear()
    monkeypatch.setattr(cli, "Pipeline", FakePipeline)

    rc = cli.main(
        [
            "--config",
            str(config_path),
            "run",
            "--source",
            "youtube",
            "--url",
            "https://youtu.be/NGpPTQlztBo",
            "--live",
        ]
    )

    assert rc == 2
    assert FakePipeline.instances == []
    assert "youtube.dry_run=false" in capsys.readouterr().out


def test_cli_run_youtube_live_when_allowed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = write_config(tmp_path, dry_run=False)
    FakePipeline.instances.clear()
    monkeypatch.setattr(cli, "Pipeline", FakePipeline)

    rc = cli.main(
        [
            "--config",
            str(config_path),
            "run",
            "--source",
            "youtube",
            "--url",
            "https://youtu.be/NGpPTQlztBo",
            "--live",
        ]
    )

    assert rc == 0
    assert FakePipeline.instances[0].dry_run is False


def test_cli_run_source_without_url_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = write_config(tmp_path)
    rc = cli.main(["--config", str(config_path), "run", "--source", "youtube"])
    assert rc == 2
    assert "--url" in capsys.readouterr().out


def test_cli_source_mismatch_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = write_config(tmp_path)
    rc = cli.main(
        [
            "--config",
            str(config_path),
            "run",
            "--source",
            "bilibili",
            "--url",
            "https://youtu.be/NGpPTQlztBo",
        ]
    )
    assert rc == 2
    assert "khong khop" in capsys.readouterr().out
