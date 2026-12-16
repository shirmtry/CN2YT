from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from cn2yt.config import Config
from cn2yt.localizer import Localizer, RateLimiter, TextTranslation
from cn2yt.models import Candidate


@pytest.fixture(autouse=True)
def clear_tokenrouter_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TOKENROUTER_API_KEY", raising=False)


def make_config(tmp_path: Path, **tokenrouter: Any) -> Config:
    raw = {
        "discovery": {"keywords": ["x"]},
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "lib"),
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "localize": {
            "provider": "tokenrouter",
            "fallback_providers": ["google", "none"],
            "target_language": "en",
            "tokenrouter": {
                "api_key": "test-tokenrouter-key",
                "base_url": "https://api.tokenrouter.com/v1",
                "model": "deepseek/deepseek-v4.1-flash-1017-free",
                "max_retries": 4,
                "requests_per_minute": 10000,
                "batch_size": 15,
                "batch_char_limit": 4000,
                **tokenrouter,
            },
            "hashtags": {"mode": "none", "count": 0},
        },
    }
    return Config.from_dict(raw)


class FakeResponse:
    def __init__(self, status_code: int, content: str = "", text: str = "") -> None:
        self.status_code = status_code
        self._content = content
        self.text = text or content

    def json(self) -> dict:
        return {"choices": [{"message": {"content": self._content}}]}


def test_tokenrouter_request_body_and_model(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    captured: dict[str, Any] = {}

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        captured["url"] = url
        captured.update(kwargs)
        return FakeResponse(200, "Hello world")

    monkeypatch.setattr("cn2yt.localizer.requests.post", fake_post)
    result = Localizer(config, logging.getLogger("test")).localize_text("你好世界", "en")

    assert result.text == "Hello world"
    assert result.provider_used == "tokenrouter"
    assert result.status == "ok"
    assert result.target_language == "en"
    assert captured["url"] == "https://api.tokenrouter.com/v1/chat/completions"
    assert captured["json"]["model"] == "deepseek/deepseek-v4.1-flash-1017-free"
    assert captured["json"]["temperature"] == 0.3
    assert captured["json"]["max_tokens"] == 2000
    messages = captured["json"]["messages"]
    assert messages[0]["role"] == "system"
    assert "Translate to en" in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": "你好世界"}
    assert captured["headers"]["Authorization"] == "Bearer test-tokenrouter-key"


def test_tokenrouter_env_key_precedence(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TOKENROUTER_API_KEY", "env-key")
    config = make_config(tmp_path)
    assert config.localizer.tokenrouter.effective_api_key == "env-key"


def test_rate_limiter_never_exceeds_25_per_minute() -> None:
    now = 0.0
    sleeps: list[float] = []

    def clock() -> float:
        return now

    def sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    limiter = RateLimiter(25, 60, clock=clock, sleep=sleep)
    times: list[float] = []
    for _ in range(30):
        limiter.acquire()
        times.append(now)

    assert sum(1 for value in times if value < 60) == 25
    assert sleeps


def test_retry_429_backoff(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    responses = [FakeResponse(429, "rate limited"), FakeResponse(200, "ok")]
    calls = 0
    sleeps: list[float] = []

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        nonlocal calls
        calls += 1
        return responses.pop(0)

    monkeypatch.setattr("cn2yt.localizer.requests.post", fake_post)
    monkeypatch.setattr("cn2yt.localizer.time.sleep", lambda seconds: sleeps.append(seconds))
    localizer = Localizer(config, logging.getLogger("test"))
    result = localizer.localize_text("hello", "en")
    assert result.provider_used == "tokenrouter"
    assert calls == 2
    assert sleeps and sleeps[0] >= 2


def test_auth_error_not_retried(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    config.localizer.fallback_providers = ["none"]
    calls = 0

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        nonlocal calls
        calls += 1
        return FakeResponse(401, "unauthorized", text="unauthorized")

    monkeypatch.setattr("cn2yt.localizer.requests.post", fake_post)
    localizer = Localizer(config, logging.getLogger("test"))
    result = localizer.localize_text("hello", "en")
    assert calls == 1
    assert result.provider_used == "none"
    assert result.status == "fallback_original"
    assert any("401" in warning for warning in result.warnings)


def test_batch_splits_20_lines_into_15_and_5(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    localizer = Localizer(config, logging.getLogger("test"))
    batches: list[list[str]] = []

    def fake_batch(lines: list[str], target: str) -> list[str]:
        batches.append(lines)
        return [f"T:{line}" for line in lines]

    monkeypatch.setattr(localizer, "_tokenrouter_translate_batch", fake_batch)
    results = localizer.translate_lines([f"line{i}" for i in range(20)], "en")
    assert [len(batch) for batch in batches] == [15, 5]
    assert len(results) == 20
    assert all(item.provider_used == "tokenrouter" for item in results)


def test_batch_failure_falls_back_per_line(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    localizer = Localizer(config, logging.getLogger("test"))

    def fake_batch(lines: list[str], target: str) -> list[str]:
        raise ValueError("delimiter mismatch")

    calls: list[str] = []

    def fake_text(text: str, target: str | None = None) -> TextTranslation:
        calls.append(text)
        return TextTranslation(f"G:{text}", "google", "ok", target or "en", [])

    monkeypatch.setattr(localizer, "_tokenrouter_translate_batch", fake_batch)
    monkeypatch.setattr(localizer, "localize_text", fake_text)
    results = localizer.translate_lines(["a", "b", "c"], "en")
    assert calls == ["a", "b", "c"]
    assert [item.text for item in results] == ["G:a", "G:b", "G:c"]
    assert all(item.warnings for item in results)


def test_fallback_chain_tokenrouter_to_google(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    localizer = Localizer(config, logging.getLogger("test"))

    def fail_tokenrouter(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("tokenrouter down")

    monkeypatch.setattr(localizer, "_tokenrouter_translate_text", fail_tokenrouter)
    monkeypatch.setattr(localizer, "_google_translate_text", lambda text, target: "Google text")
    result = localizer.localize_text("xin chao", "en")
    assert result.text == "Google text"
    assert result.provider_used == "google"
    assert result.status == "ok"
    assert result.warnings


def test_all_providers_fail_fallback_original(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path)
    localizer = Localizer(config, logging.getLogger("test"))
    monkeypatch.setattr(
        localizer, "_tokenrouter_translate_text", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("tr"))
    )
    monkeypatch.setattr(
        localizer, "_google_translate_text", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("gg"))
    )
    result = localizer.localize_text("nguyen van a", "en")
    assert result.text == "nguyen van a"
    assert result.provider_used == "none"
    assert result.status == "fallback_original"
    assert len(result.warnings) >= 2


def test_localize_truncates_title_description_tags(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    config.localizer.translator = "none"
    config.localizer.hashtags.mode = "local"
    config.localizer.hashtags.count = 30
    localizer = Localizer(config, logging.getLogger("test"))
    candidate = Candidate(
        platform="douyin",
        video_id="1",
        url="https://www.douyin.com/video/1",
        title="title " * 100,
    )
    info = {
        "title": "title " * 100,
        "description": "description " * 1000,
        "uploader": "author",
        "webpage_url": candidate.url,
    }
    result = localizer.localize(candidate, info)
    assert len(result.title) <= 100
    assert len(result.description) <= 5000
    assert len(result.tags) <= 15
    assert all(len(tag) <= 30 for tag in result.tags)
    assert result.translation_status == "fallback_original"


def test_tokenrouter_warning_does_not_leak_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = make_config(tmp_path)
    key = config.localizer.tokenrouter.effective_api_key
    assert key

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        return FakeResponse(500, "", text=f"upstream failure for Bearer {key}")

    monkeypatch.setattr("cn2yt.localizer.requests.post", fake_post)
    monkeypatch.setattr("cn2yt.localizer.time.sleep", lambda seconds: None)
    config.localizer.fallback_providers = ["none"]
    caplog.set_level(logging.DEBUG)
    result = Localizer(config, logging.getLogger("test")).localize_text("hello", "en")
    combined = "\n".join(result.warnings) + "\n" + caplog.text
    assert key not in combined
    assert "<redacted>" in combined


def test_localize_config_alias_and_defaults(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    assert config.localizer.translator == "tokenrouter"
    assert config.localizer.target_language == "en"
    assert config.localizer.fallback_providers == ["google", "none"]
    assert config.localizer.tokenrouter.model == "deepseek/deepseek-v4.1-flash-1017-free"
    assert config.localizer.max_tags == 15
    assert config.localizer.max_tag_chars == 30
