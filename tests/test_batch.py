from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from cn2yt.batch import BatchFileError, parse_urls_file
from cn2yt.config import Config
from cn2yt.models import (
    STATUS_BLOCKED_LICENSE,
    Candidate,
    RunStats,
)
from cn2yt.orchestrator import Pipeline
from cn2yt.state import StateDB
from cn2yt.utils import derive_video_id


def make_config(tmp_path: Path) -> Config:
    raw = {
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "discovery": {"keywords": ["x"]},
        "youtube": {
            "dry_run": True,
            "client_secret_file": str(tmp_path / "client.json"),
            "token_file": str(tmp_path / "token.json"),
        },
        "legal": {"require_license": True},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
    }
    return Config.from_dict(raw)


def test_parse_txt_comments_blank_and_duplicates(tmp_path: Path) -> None:
    path = tmp_path / "urls.txt"
    path.write_text(
        "# comment\n"
        "https://v.douyin.com/abc123/\n"
        "\n"
        "https://www.douyin.com/video/1234567890?previous_page=web\n"
        "https://v.douyin.com/abc123\n"
        "# end\n",
        encoding="utf-8",
    )
    items, duplicates = parse_urls_file(path, "douyin")
    assert len(items) == 2
    assert duplicates == 1
    assert items[0].video_id == "abc123"
    assert items[1].video_id == "1234567890"
    assert all(item.source == "douyin" for item in items)


def test_parse_json_with_title_override(tmp_path: Path) -> None:
    path = tmp_path / "urls.json"
    path.write_text(
        json.dumps(
            [
                {"url": "https://v.douyin.com/abc123/", "title_override": "Custom title"},
                {"url": "https://www.douyin.com/video/987654321"},
            ]
        ),
        encoding="utf-8",
    )
    items, duplicates = parse_urls_file(path, "douyin")
    assert duplicates == 0
    assert len(items) == 2
    assert items[0].title_override == "Custom title"
    assert items[1].title_override == ""


def test_parse_rejects_wrong_source(tmp_path: Path) -> None:
    path = tmp_path / "urls.txt"
    path.write_text("https://www.youtube.com/watch?v=dQw4w9WgXcQ\n", encoding="utf-8")
    with pytest.raises(BatchFileError, match="khong khop"):
        parse_urls_file(path, "douyin")


def fake_run_url_factory(pipeline: Pipeline, calls: list[tuple[str, str, str]]):
    def fake_run_url(url: str, source: str, title_override: str = "") -> RunStats:
        calls.append((url, source, title_override))
        video_id = derive_video_id(url, source)
        candidate = Candidate(platform=source, video_id=video_id, url=url)
        pipeline.state.add_candidate(candidate)
        key = f"{source}:{video_id}"
        if "fail" in url:
            pipeline.state.fail(key, "boom", retryable=False)
        elif "blocked" in url:
            pipeline.state.block(key, STATUS_BLOCKED_LICENSE, "no license", category="license")
        else:
            pipeline.state.set_uploaded(key, f"yt-{video_id}", f"https://youtu.be/{video_id}")
        return RunStats(discovered=1, processed=1)

    return fake_run_url


def test_run_batch_dedupes_and_reports(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    pipeline = Pipeline(config, logging.getLogger("test"), dry_run=True)
    calls: list[tuple[str, str, str]] = []
    pipeline.run_url = fake_run_url_factory(pipeline, calls)  # type: ignore[assignment]
    urls = tmp_path / "urls.txt"
    urls.write_text(
        "https://v.douyin.com/abc/\n"
        "https://v.douyin.com/abc\n"
        "https://www.douyin.com/video/111\n"
        "https://www.douyin.com/video/222\n",
        encoding="utf-8",
    )
    try:
        report = pipeline.run_batch(urls, "douyin", continue_on_error=True)
    finally:
        pipeline.close()
    assert report.total == 3
    assert report.duplicates == 1
    assert report.processed == 3
    assert report.uploaded == 3
    assert len(calls) == 3
    payload = json.loads(Path(report.report_path).read_text(encoding="utf-8"))
    assert payload["total"] == 3
    assert payload["processed"] == 3
    assert payload["uploaded"] == 3
    assert payload["cleanup"] == {"freed_bytes": 0, "videos_cleaned": 0}
    assert len(payload["items"]) == 3
    assert {"url", "source", "video_id", "status", "reason"} <= set(payload["items"][0])


def test_run_batch_stop_on_error(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    pipeline = Pipeline(config, logging.getLogger("test"), dry_run=True)
    calls: list[tuple[str, str, str]] = []
    pipeline.run_url = fake_run_url_factory(pipeline, calls)  # type: ignore[assignment]
    urls = tmp_path / "urls.txt"
    urls.write_text(
        "https://www.douyin.com/video/fail-1\n"
        "https://www.douyin.com/video/2\n"
        "https://www.douyin.com/video/3\n",
        encoding="utf-8",
    )
    try:
        report = pipeline.run_batch(
            urls, "douyin", continue_on_error=False, stop_on_error=True
        )
    finally:
        pipeline.close()
    assert report.processed == 1
    assert report.failed == 1
    assert report.skipped == 2
    assert len(calls) == 1
    assert [item.status for item in report.items[1:]] == ["skipped", "skipped"]


def test_run_batch_continue_on_error(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    pipeline = Pipeline(config, logging.getLogger("test"), dry_run=True)
    calls: list[tuple[str, str, str]] = []
    pipeline.run_url = fake_run_url_factory(pipeline, calls)  # type: ignore[assignment]
    urls = tmp_path / "urls.txt"
    urls.write_text(
        "https://www.douyin.com/video/fail-1\n"
        "https://www.douyin.com/video/2\n"
        "https://www.douyin.com/video/blocked-3\n",
        encoding="utf-8",
    )
    try:
        report = pipeline.run_batch(urls, "douyin", continue_on_error=True)
    finally:
        pipeline.close()
    assert report.processed == 3
    assert report.failed == 1
    assert report.blocked_license == 1
    assert report.uploaded == 1


def test_run_batch_resume_skips_completed_and_failed_when_requested(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    pipeline = Pipeline(config, logging.getLogger("test"), dry_run=True)
    calls: list[tuple[str, str, str]] = []
    pipeline.run_url = fake_run_url_factory(pipeline, calls)  # type: ignore[assignment]
    urls = tmp_path / "urls.txt"
    urls.write_text(
        "https://www.douyin.com/video/111\n"
        "https://www.douyin.com/video/fail-2\n",
        encoding="utf-8",
    )
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(platform="douyin", video_id="111", url="https://www.douyin.com/video/111")
        )
        state.set_uploaded("douyin:111", "yt111", "https://youtu.be/yt111")
        state.add_candidate(
            Candidate(
                platform="douyin",
                video_id="fail-2",
                url="https://www.douyin.com/video/fail-2",
            )
        )
        state.fail("douyin:fail-2", "boom", retryable=False)
    try:
        report = pipeline.run_batch(urls, "douyin", skip_failed=True)
    finally:
        pipeline.close()
    assert report.processed == 0
    assert report.skipped == 2
    assert calls == []


def test_run_batch_title_override_passed(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    pipeline = Pipeline(config, logging.getLogger("test"), dry_run=True)
    calls: list[tuple[str, str, str]] = []
    pipeline.run_url = fake_run_url_factory(pipeline, calls)  # type: ignore[assignment]
    urls = tmp_path / "urls.json"
    urls.write_text(
        json.dumps([{"url": "https://v.douyin.com/abc/", "title_override": "Custom"}]),
        encoding="utf-8",
    )
    try:
        report = pipeline.run_batch(urls, "douyin")
    finally:
        pipeline.close()
    assert calls[0][2] == "Custom"
    assert report.items[0].title_override == "Custom"
    payload = json.loads(Path(report.report_path).read_text(encoding="utf-8"))
    assert payload["items"][0]["title_override"] == "Custom"



def test_run_batch_after_approve_is_not_skipped(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    pipeline = Pipeline(config, logging.getLogger("test"), dry_run=True)
    calls: list[tuple[str, str, str]] = []
    pipeline.run_url = fake_run_url_factory(pipeline, calls)  # type: ignore[assignment]
    with StateDB(config.state.db_path) as state:
        candidate = Candidate(
            platform="douyin",
            video_id="7716634663485757689",
            url="https://www.douyin.com/video/7716634663485757689",
        )
        state.add_candidate(candidate)
        state.block(
            candidate.key,
            STATUS_BLOCKED_LICENSE,
            "no license",
            category="license",
        )
        assert state.approve(candidate.key)
        row = state.get(candidate.key)
        assert row is not None
        assert row["status"] == "discovered"
        assert row["license_override"] is True
    urls = tmp_path / "urls.txt"
    urls.write_text(
        "https://www.douyin.com/video/7716634663485757689\n", encoding="utf-8"
    )
    try:
        report = pipeline.run_batch(urls, "douyin")
    finally:
        pipeline.close()
    assert calls == [
        ("https://www.douyin.com/video/7716634663485757689", "douyin", "")
    ]
    assert report.processed == 1
    assert report.skipped == 0
    assert report.uploaded == 1
