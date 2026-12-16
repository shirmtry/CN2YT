from __future__ import annotations

import json
from pathlib import Path

from cn2yt.config import Config
from cn2yt.discovery.common import entry_to_candidate
from cn2yt.discovery.feed import FeedSource
from cn2yt.models import Candidate
from cn2yt.utils import derive_video_id, parse_duration, safe_name


def test_derive_bilibili_id() -> None:
    assert derive_video_id("https://www.bilibili.com/video/BV1xx411c7mD?spm=1") == "BV1xx411c7mD"
    assert derive_video_id("https://www.bilibili.com/video/av12345") == "av12345"


def test_derive_other_platform_ids() -> None:
    assert derive_video_id("https://www.douyin.com/video/7123456789012345678") == "7123456789012345678"
    assert (
        derive_video_id("https://www.xiaohongshu.com/explore/64f0abcdef1234567890")
        == "64f0abcdef1234567890"
    )
    assert derive_video_id("https://www.kuaishou.com/short-video/3xabcDEF123") == "3xabcDEF123"
    assert derive_video_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"


def test_unknown_url_is_stable() -> None:
    first = derive_video_id("https://example.com/some/video/1")
    second = derive_video_id("https://example.com/some/video/1")
    assert first == second
    assert len(first) == 16 or first == "1"


def test_parse_duration_formats() -> None:
    assert parse_duration("01:02:03") == 3723
    assert parse_duration("12:34") == 754
    assert parse_duration(90) == 90
    assert parse_duration(None) is None
    assert parse_duration("bad") is None


def test_safe_name() -> None:
    assert safe_name("a/b:c") == "a-b-c"
    assert safe_name("") == "item"


def test_feed_text_and_json(tmp_path: Path) -> None:
    feed = tmp_path / "feed.txt"
    feed.write_text(
        "# comment\nhttps://www.bilibili.com/video/BV1xx411c7mD\n\nhttps://www.douyin.com/video/7123456789012345678\n",
        encoding="utf-8",
    )
    raw = {
        "discovery": {"keywords": ["x"], "feed_file": str(feed)},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
    }
    config = Config.from_dict(raw)
    import logging

    candidates = FeedSource(config, logging.getLogger("test")).discover()
    assert {candidate.platform for candidate in candidates} == {"bilibili", "douyin"}

    feed.write_text(
        json.dumps({"urls": [{"url": "https://www.xiaohongshu.com/explore/64f0abcdef1234567890"}]}),
        encoding="utf-8",
    )
    candidates = FeedSource(config, logging.getLogger("test")).discover()
    assert len(candidates) == 1
    assert candidates[0].platform == "xiaohongshu"


def test_entry_to_candidate_builds_url() -> None:
    candidate = entry_to_candidate({"id": "BV1xx411c7mD", "title": "Demo"}, "bilibili")
    assert candidate is not None
    assert candidate.url == "https://www.bilibili.com/video/BV1xx411c7mD"


def test_candidate_key() -> None:
    assert Candidate(platform="bilibili", video_id="BV1", url="u").key == "bilibili:BV1"
