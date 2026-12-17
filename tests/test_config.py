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
    assert config.watermark.enabled is True
    assert config.watermark.type == "image"
    assert config.watermark.position == "bottom_right"
    assert config.watermark.image_path == PROJECT_ROOT / "assets" / "watermark.png"
    assert config.watermark.image_path.is_file()
    assert config.watermark.end_seconds is None


def test_watermark_config_parsing_and_validation() -> None:
    raw = minimal_raw()
    raw["watermark"] = {
        "enabled": True,
        "type": "image",
        "image_path": "assets/watermark.png",
        "position": "top_right",
        "opacity": 0.65,
        "scale": 0.16,
        "margin_percent": 4,
        "start_seconds": 1.5,
        "end_seconds": 9,
        "text": "",
        "font_path": "",
        "text_color": "#ABCDEF",
        "crf": 20,
        "preset": "fast",
    }
    config = Config.from_dict(raw)
    wm = config.watermark
    assert wm.enabled is True
    assert wm.image_path == PROJECT_ROOT / "assets" / "watermark.png"
    assert wm.font_path is None
    assert wm.position == "top_right"
    assert wm.opacity == 0.65
    assert wm.scale == 0.16
    assert wm.margin_percent == 4.0
    assert wm.start_seconds == 1.5
    assert wm.end_seconds == 9.0
    assert wm.text == ""
    assert wm.crf == 20
    assert wm.preset == "fast"

    raw_none = minimal_raw()
    raw_none["watermark"] = {"enabled": False, "end_seconds": None}
    wm_none = Config.from_dict(raw_none).watermark
    assert wm_none.enabled is False
    assert wm_none.end_seconds is None
    assert wm_none.text == "cn2yt"

    invalid_patches = [
        {"position": "middle_left"},
        {"type": "video"},
        {"opacity": 1.2},
        {"scale": 0},
        {"margin_percent": 50},
        {"start_seconds": -1},
        {"end_seconds": 2, "start_seconds": 2},
        {"crf": 52},
        {"preset": "  "},
    ]
    for patch in invalid_patches:
        invalid_raw = minimal_raw()
        invalid_raw["watermark"] = patch
        with pytest.raises(ConfigError):
            Config.from_dict(invalid_raw)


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
