from __future__ import annotations

from pathlib import Path

from cn2yt.models import (
    STATUS_BLOCKED_LICENSE,
    STATUS_DISCOVERED,
    STATUS_FAILED,
    STATUS_UPLOADED,
    Candidate,
)
from cn2yt.state import StateDB


def make_candidate(video_id: str = "BV1xx411c7mD") -> Candidate:
    return Candidate(
        platform="bilibili",
        video_id=video_id,
        url=f"https://www.bilibili.com/video/{video_id}",
        title="Demo",
        views=1234,
        duration=60.0,
    )


def test_add_candidate_deduplicates(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        assert state.add_candidate(candidate) is True
        assert state.add_candidate(candidate) is False
        row = state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_DISCOVERED
        assert row["views"] == 1234
        assert row["license_override"] is False
        assert state.total() == 1


def test_fail_sets_backoff_and_retry_queue(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        state.add_candidate(candidate)
        row = state.fail(candidate.key, "download boom")
        assert row is not None
        assert row["status"] == STATUS_FAILED
        assert row["attempts"] == 1
        assert row["next_retry_at"]
        assert candidate.key not in state.pending_keys(10)

        state.update(candidate.key, next_retry_at="2000-01-01T00:00:00Z")
        assert candidate.key in state.pending_keys(10)


def test_fail_stops_after_max_attempts(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        state.add_candidate(candidate)
        for _ in range(4):
            state.fail(candidate.key, "boom")
        row = state.fail(candidate.key, "boom")
        assert row is not None
        assert row["attempts"] == 5
        assert row["next_retry_at"] is None
        assert candidate.key not in state.pending_keys(10)


def test_approve_unblocks_and_sets_override(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        state.add_candidate(candidate)
        state.set_blocked(candidate.key, "no license")
        row = state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_BLOCKED_LICENSE

        assert state.approve(candidate.key) is True
        row = state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_DISCOVERED
        assert row["license_override"] is True


def test_uploaded_state_and_daily_count(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        state.add_candidate(candidate)
        assert state.set_uploaded(candidate.key, "yt123", "https://youtu.be/yt123")
        row = state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_UPLOADED
        assert row["youtube_video_id"] == "yt123"
        assert state.uploads_today() == 1
        assert candidate.key not in state.pending_keys(10)


def test_meta_roundtrip(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        state.add_candidate(candidate)
        state.update(candidate.key, meta={"info": {"title": "xin chao"}, "n": 2})
        row = state.get(candidate.key)
        assert row is not None
        assert row["meta"]["info"]["title"] == "xin chao"
        assert row["meta"]["n"] == 2


def test_mark_cleaned(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        state.add_candidate(candidate)
        assert state.mark_cleaned(candidate.key)
        row = state.get(candidate.key)
        assert row is not None
        assert row["cleaned_at"]


def test_retry_failed_requeues(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        state.add_candidate(candidate)
        state.fail(candidate.key, "boom", retryable=False)
        assert state.get(candidate.key)["status"] == STATUS_FAILED  # type: ignore[index]
        assert state.retry_failed(10) == 1
        row = state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_DISCOVERED
        assert row["attempts"] == 0



def test_block_and_fail_persist_status_info(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite3") as state:
        candidate = make_candidate()
        state.add_candidate(candidate)
        state.block(
            candidate.key,
            "blocked_douyin_all_strategies_failed",
            "avd: datacenter_ip_walled (chain=['douyin'])",
            category="douyin",
        )
        row = state.get(candidate.key)
        assert row is not None
        info = row["meta"]["status_info"]
        assert info["reason_code"] == "blocked_datacenter_ip"
        assert info["action_hint"] == "configure_cookie"
        assert info["can_retry_download"] is True
        assert info["can_approve"] is False

        # Approve license khong duoc xoa trang thai blocked tai Douyin.
        assert state.approve(candidate.key)
        row = state.get(candidate.key)
        assert row is not None
        assert row["status"] == "blocked_douyin_all_strategies_failed"
        assert row["license_override"] is True
        assert row["meta"]["status_info"]["reason_code"] == "blocked_datacenter_ip"

        assert state.reset(candidate.key)
        row = state.get(candidate.key)
        assert row is not None
        assert row["status"] == STATUS_DISCOVERED
        assert "status_info" not in (row.get("meta") or {})

        failed = state.fail(candidate.key, "download boom", retryable=False)
        assert failed is not None
        assert failed["meta"]["status_info"]["reason_code"] == "failed"
        assert failed["meta"]["status_info"]["can_retry_download"] is True

        state.block(
            candidate.key,
            "blocked_douyin_all_strategies_failed",
            "yt-dlp: ERROR: Failed to decrypt with DPAPI",
            category="douyin",
            reason_code="blocked_cookie_decrypt_failed",
        )
        row = state.get(candidate.key)
        assert row is not None
        assert row["meta"]["status_info"]["reason_code"] == "blocked_cookie_decrypt_failed"
