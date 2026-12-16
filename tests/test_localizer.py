from __future__ import annotations

import logging

from cn2yt.config import Config
from cn2yt.localizer import (
    Localizer,
    _chunk_text,
    _extract_json_payload,
    extract_local_hashtags,
    normalize_hashtag,
    sanitize_hashtags,
    sanitize_youtube_text,
)
from cn2yt.models import Candidate


def make_config(**localizer: object) -> Config:
    raw = {"discovery": {"keywords": ["x"]}, "localizer": localizer}
    return Config.from_dict(raw)


def test_normalize_hashtag() -> None:
    assert normalize_hashtag("##Hello, World!!") == "HelloWorld"
    assert normalize_hashtag("   ") is None
    assert normalize_hashtag("123") is None
    assert normalize_hashtag("bài_học") == "bài_học"
    assert normalize_hashtag("đường phố") == "đườngphố"


def test_sanitize_youtube_text_removes_invalid_chars() -> None:
    assert sanitize_youtube_text("a<b>c\x00d") == "abcd"


def test_sanitize_hashtags_order_dedup_blocklist() -> None:
    tags = sanitize_hashtags(
        ["#Tag", "tag", "BadOne", "123", "Good"],
        count=10,
        blocklist=["bad"],
        always_include=["Always"],
    )
    assert tags == ["Always", "Tag", "Good"]


def test_local_hashtag_extraction_skips_stopwords() -> None:
    tags = extract_local_hashtags("the video about technology and technology review", 10)
    lowered = [tag.lower() for tag in tags]
    assert "technology" in lowered
    assert "the" not in lowered
    assert "video" not in lowered


def test_chunk_text_respects_size_roughly() -> None:
    text = "Câu một. " * 2000
    chunks = _chunk_text(text, size=1000)
    assert len(chunks) > 1
    assert all(chunk for chunk in chunks)


def test_extract_json_payload_from_code_fence() -> None:
    fenced = '```json\n["a", "b"]\n```'
    assert _extract_json_payload(fenced) == ["a", "b"]
    assert _extract_json_payload('{"title": "x"}') == {"title": "x"}
    assert _extract_json_payload("no json here") is None


def test_build_description_uses_template_and_hashtags() -> None:
    config = make_config(
        description_template="Mô tả: {description}\nNguồn: {source_url}\n{hashtags}",
        max_description_length=500,
    )
    log = logging.getLogger("test")
    localizer = Localizer(config, log)
    result = localizer._build_description(
        "Nội dung",
        source_url="https://example.com/v/1",
        author="Tác giả",
        license_label="CC BY",
        hashtags=["amthuc", "video"],
    )
    assert "Mô tả: Nội dung" in result
    assert "https://example.com/v/1" in result
    assert "#amthuc #video" in result


def test_localize_without_translation_preserves_text_and_truncates() -> None:
    config = make_config(translator="none", hashtags={"mode": "none", "count": 0}, max_title_length=20)
    localizer = Localizer(config, logging.getLogger("test"))
    candidate = Candidate(
        platform="bilibili",
        video_id="BV1",
        url="https://www.bilibili.com/video/BV1",
        title="Tiêu đề rất dài " * 10,
    )
    info = {
        "title": "Tiêu đề rất dài " * 10,
        "description": "Mô tả video",
        "uploader": "Tác giả",
        "license": "CC BY",
    }
    result = localizer.localize(candidate, info, "CC BY")
    assert len(result.title) <= 20
    assert "Mô tả video" in result.description
    assert "https://www.bilibili.com/video/BV1" in result.description
    assert result.tags == []
    assert result.language == "vi"


def test_tags_limited_by_total_length() -> None:
    tags = Localizer._build_tags(["x" * 100] * 20)
    total = sum(len(tag) + 1 for tag in tags)
    assert total <= 450
    assert len(tags) <= 30
