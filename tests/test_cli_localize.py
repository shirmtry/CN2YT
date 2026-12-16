from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from cn2yt import cli
from cn2yt.localizer import TextTranslation


@pytest.fixture(autouse=True)
def quiet_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "setup_logging", lambda *a, **k: logging.getLogger("test"))


def write_config(tmp_path: Path) -> Path:
    raw = {
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "localize": {
            "provider": "tokenrouter",
            "target_language": "en",
            "tokenrouter": {"api_key": "test-key", "requests_per_minute": 10000},
        },
    }
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


class FakeLocalizer:
    def __init__(self, config, logger) -> None:
        pass

    def localize_text(self, text: str, target: str | None = None) -> TextTranslation:
        return TextTranslation("Hello world", "tokenrouter", "ok", target or "en", [])


def test_cli_localize_test(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = write_config(tmp_path)
    monkeypatch.setattr(cli, "Localizer", FakeLocalizer)
    rc = cli.main(
        [
            "--config",
            str(config_path),
            "localize-test",
            "--text",
            "你好世界",
            "--target",
            "en",
        ]
    )
    assert rc == 0
    output = capsys.readouterr().out
    assert "provider_used=tokenrouter" in output
    assert "status=ok" in output
    assert "text=Hello world" in output


def test_cli_localize_test_json(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = write_config(tmp_path)
    monkeypatch.setattr(cli, "Localizer", FakeLocalizer)
    rc = cli.main(
        [
            "--config",
            str(config_path),
            "localize-test",
            "--text",
            "你好世界",
            "--target",
            "en",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["provider_used"] == "tokenrouter"
    assert payload["text"] == "Hello world"
