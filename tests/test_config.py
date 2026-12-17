from __future__ import annotations

from pathlib import Path

import pytest

from cn2yt.config import Config, ConfigError, PROJECT_ROOT


def minimal_raw(**discovery: object) -> dict:
    return {"discovery": {"keywords": ["美食"], **discovery}}


def test_load_example_config() -> None:
    config = Config.load(PROJECT_ROOT / "config" / "config.example.yaml")
    assert config.discovery.keywords
    assert config.editor.width == 1920
    assert config.editor.height == 1080
    assert config.youtube.dry_run is True
    assert config.legal.require_license is True
    assert config.state.db_path.name == "state.sqlite3"


def test_env_interpolation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CN2YT_TEST_LANG", "ja")
    raw = minimal_raw()
    raw["localizer"] = {"target_language": "${CN2YT_TEST_LANG}"}
    config = Config.from_dict(raw)
    assert config.localizer.target_language == "ja"


def test_env_default_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CN2YT_NOT_SET", raising=False)
    raw = minimal_raw()
    raw["app"] = {"log_level": "${CN2YT_NOT_SET:-debug}"}
    config = Config.from_dict(raw)
    assert config.app.log_level == "DEBUG"


def test_source_uses_global_min_views() -> None:
    raw = minimal_raw()
    raw["discovery"] = {
        "keywords": ["x"],
        "min_views": 5000,
        "sources": [{"platform": "bilibili"}, {"platform": "bilisearch", "min_views": 7, "search_prefix": "bilisearch"}],
    }
    config = Config.from_dict(raw)
    assert config.discovery.sources[0].min_views == 5000
    assert config.discovery.sources[1].min_views == 7
    assert config.discovery.sources[1].search_prefix == "bilisearch"


def test_missing_sources_rejected() -> None:
    with pytest.raises(ConfigError):
        Config.from_dict({"discovery": {}})


def test_invalid_editor_values_rejected() -> None:
    raw = minimal_raw()
    raw["editor"] = {"mode": "stretch"}
    with pytest.raises(ConfigError):
        Config.from_dict(raw)

    raw["editor"] = {"speed": 0}
    with pytest.raises(ConfigError):
        Config.from_dict(raw)

    raw["editor"] = {"width": 1921, "mode": "pad"}
    with pytest.raises(ConfigError):
        Config.from_dict(raw)


def test_invalid_privacy_rejected() -> None:
    raw = minimal_raw()
    raw["youtube"] = {"privacy_status": "secret"}
    with pytest.raises(ConfigError):
        Config.from_dict(raw)


def test_paths_resolved_relative_to_project() -> None:
    raw = minimal_raw()
    raw["state"] = {"db_path": "data/test.sqlite3"}
    config = Config.from_dict(raw)
    assert config.state.db_path == PROJECT_ROOT / "data" / "test.sqlite3"
    assert Path(config.state.db_path).is_absolute()


def test_null_max_duration_means_full_duration() -> None:
    raw = minimal_raw()
    raw["editor"] = {"max_duration_seconds": None, "speed": 1.0}
    config = Config.from_dict(raw)
    assert config.editor.max_duration_seconds == 0.0
    assert config.editor.speed == 1.0
    raw2 = minimal_raw()
    raw2["editor"] = {"max_duration_seconds": 0}
    assert Config.from_dict(raw2).editor.max_duration_seconds == 0.0
