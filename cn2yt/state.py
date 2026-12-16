from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import (
    STATUS_BLOCKED_LICENSE,
    STATUS_DISCOVERED,
    STATUS_FAILED,
    STATUS_READY,
    STATUS_UPLOADED,
    Candidate,
)
from .reason_codes import classify_status

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    video_key TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    video_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    author_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT,
    license TEXT NOT NULL DEFAULT '',
    license_override INTEGER NOT NULL DEFAULT 0,
    duration REAL,
    views INTEGER,
    local_path TEXT,
    edited_path TEXT,
    thumbnail_path TEXT,
    youtube_video_id TEXT,
    youtube_url TEXT,
    error TEXT,
    cleaned_at TEXT,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
CREATE INDEX IF NOT EXISTS idx_videos_retry ON videos(status, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_videos_youtube ON videos(youtube_video_id);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    stats TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_key TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);
"""

BACKOFF_MINUTES = (5, 15, 60, 240, 720)
UPDATABLE_COLUMNS = {
    "platform",
    "video_id",
    "source_url",
    "title",
    "author",
    "author_id",
    "status",
    "attempts",
    "next_retry_at",
    "license",
    "license_override",
    "duration",
    "views",
    "local_path",
    "edited_path",
    "thumbnail_path",
    "youtube_video_id",
    "youtube_url",
    "error",
    "cleaned_at",
    "meta",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def _meta_load(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


class StateDB:
    def __init__(self, db_path: Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.executescript(SCHEMA)
            columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(videos)").fetchall()
            }
            if "cleaned_at" not in columns:
                self._conn.execute("ALTER TABLE videos ADD COLUMN cleaned_at TEXT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "StateDB":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _audit(self, action: str, video_key: str | None, detail: str = "") -> None:
        self._conn.execute(
            "INSERT INTO audit (video_key, action, detail, created_at) VALUES (?, ?, ?, ?)",
            (video_key, action, detail[:2000], iso()),
        )

    def audit(self, video_key: str | None, action: str, detail: str = "") -> None:
        with self._lock, self._conn:
            self._audit(action, video_key, detail)

    def _meta_for(self, video_key: str) -> dict[str, Any]:
        row = self.get(video_key)
        if not row:
            return {}
        meta = row.get("meta")
        return dict(meta) if isinstance(meta, dict) else {}

    def _clear_status_info_fields(
        self, video_key: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        if "meta" in fields and isinstance(fields["meta"], dict):
            meta = dict(fields["meta"])
        else:
            meta = self._meta_for(video_key)
            if not meta:
                return fields
        meta.pop("status_info", None)
        fields["meta"] = meta
        return fields

    def add_candidate(self, candidate: Candidate) -> bool:
        now = iso()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO videos (
                    video_key, platform, video_id, source_url, title, author, author_id,
                    status, views, duration, meta, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    candidate.key,
                    candidate.platform,
                    candidate.video_id,
                    candidate.url,
                    candidate.title,
                    candidate.author,
                    candidate.author_id,
                    STATUS_DISCOVERED,
                    candidate.views,
                    candidate.duration,
                    json.dumps(candidate.raw, ensure_ascii=False) if candidate.raw else "{}",
                    now,
                    now,
                ),
            )
            inserted = cursor.rowcount > 0
            if inserted:
                self._audit("discovered", candidate.key, candidate.url)
            return inserted

    def get(self, video_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM videos WHERE video_key = ?", (video_key,)).fetchone()
        return self._row_to_dict(row) if row else None

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["meta"] = _meta_load(data.get("meta"))
        data["license_override"] = bool(data.get("license_override"))
        return data

    def update(self, video_key: str, **fields: Any) -> bool:
        clean: dict[str, Any] = {}
        for name, value in fields.items():
            if name not in UPDATABLE_COLUMNS:
                raise ValueError(f"Khong the cap nhat cot '{name}'.")
            if name == "meta" and isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            clean[name] = value
        clean["updated_at"] = iso()
        assignments = ", ".join(f"{name} = ?" for name in clean)
        with self._lock, self._conn:
            cursor = self._conn.execute(
                f"UPDATE videos SET {assignments} WHERE video_key = ?",
                (*clean.values(), video_key),
            )
            return cursor.rowcount > 0

    def mark(self, video_key: str, status: str, **fields: Any) -> bool:
        if status == STATUS_DISCOVERED:
            fields.setdefault("next_retry_at", None)
        return self.update(video_key, status=status, **fields)

    def fail(
        self,
        video_key: str,
        error: str,
        *,
        retryable: bool = True,
        max_attempts: int = 5,
        reason_code: str | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        row = self.get(video_key)
        if row is None:
            return None
        attempt_count = int(row.get("attempts") or 0) + 1
        next_retry: str | None = None
        if retryable and attempt_count < max_attempts:
            delay = BACKOFF_MINUTES[min(attempt_count - 1, len(BACKOFF_MINUTES) - 1)]
            next_retry = iso(utc_now() + timedelta(minutes=delay))
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        meta = dict(meta)
        meta["status_info"] = classify_status(
            STATUS_FAILED, str(error), reason_code=reason_code
        )
        if attempts is not None:
            meta["download_attempts"] = attempts
        self.update(
            video_key,
            status=STATUS_FAILED,
            attempts=attempt_count,
            error=str(error)[:2000],
            next_retry_at=next_retry,
            meta=meta,
        )
        with self._lock, self._conn:
            self._audit("failed", video_key, f"attempt={attempt_count} retry_at={next_retry} error={str(error)[:500]}")
        return self.get(video_key)

    def set_ready(self, video_key: str, **fields: Any) -> bool:
        fields = self._clear_status_info_fields(video_key, dict(fields))
        return self.update(video_key, status=STATUS_READY, error=None, next_retry_at=None, **fields)

    def set_uploaded(self, video_key: str, video_id: str, url: str) -> bool:
        with self._lock, self._conn:
            self._audit("uploaded", video_key, f"{video_id} {url}")
        fields = self._clear_status_info_fields(video_key, {})
        return self.update(
            video_key,
            status=STATUS_UPLOADED,
            youtube_video_id=video_id,
            youtube_url=url,
            error=None,
            next_retry_at=None,
            **fields,
        )

    def set_blocked(self, video_key: str, reason: str, license_name: str = "") -> bool:
        fields: dict[str, Any] = {}
        if license_name:
            fields["license"] = license_name
        if fields:
            self.update(video_key, **fields)
        return self.block(video_key, STATUS_BLOCKED_LICENSE, reason, category="license")

    def block(
        self,
        video_key: str,
        status: str,
        reason: str,
        *,
        category: str = "",
        reason_code: str | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> bool:
        with self._lock, self._conn:
            self._audit(f"blocked:{category or status}", video_key, reason[:500])
        meta = self._meta_for(video_key)
        meta["status_info"] = classify_status(status, reason, reason_code=reason_code)
        if attempts is not None:
            meta["download_attempts"] = attempts
        return self.update(
            video_key,
            status=status,
            error=str(reason)[:2000],
            next_retry_at=None,
            meta=meta,
        )

    def pending_keys(self, limit: int, include_ready: bool = True) -> list[str]:
        now = iso()
        statuses = [STATUS_DISCOVERED]
        if include_ready:
            statuses.append(STATUS_READY)
        placeholders = ", ".join("?" for _ in statuses)
        sql = f"""
            SELECT video_key FROM videos
            WHERE status IN ({placeholders})
               OR (status = ? AND next_retry_at IS NOT NULL AND next_retry_at <= ?)
            ORDER BY CASE status WHEN ? THEN 0 ELSE 1 END, updated_at ASC
            LIMIT ?
        """
        params: list[Any] = [*statuses, STATUS_FAILED, now, STATUS_READY, max(1, limit)]
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [row["video_key"] for row in rows]

    def retry_failed(self, limit: int = 100) -> int:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                UPDATE videos
                SET status = ?, attempts = 0, next_retry_at = NULL, error = NULL, updated_at = ?
                WHERE video_key IN (
                    SELECT video_key FROM videos WHERE status = ? LIMIT ?
                )
                """,
                (STATUS_DISCOVERED, iso(), STATUS_FAILED, max(1, limit)),
            )
            count = cursor.rowcount
            if count:
                self._audit("retry_failed", None, f"count={count}")
            return count

    def approve(self, video_key: str, note: str = "") -> bool:
        row = self.get(video_key)
        if row is None:
            return False
        status = row["status"]
        fields: dict[str, Any] = {"license_override": 1}
        if status in (STATUS_BLOCKED_LICENSE, STATUS_FAILED):
            fields.update(status=STATUS_DISCOVERED, error=None, attempts=0, next_retry_at=None)
            fields = self._clear_status_info_fields(video_key, fields)
        detail = "manual override"
        note_text = str(note or "").strip()
        if note_text:
            detail += f": {note_text[:300]}"
        with self._lock, self._conn:
            self._audit("license_approved", video_key, detail)
        return self.update(video_key, **fields)

    def reset(self, video_key: str, status: str = STATUS_DISCOVERED) -> bool:
        fields = self._clear_status_info_fields(video_key, {})
        return self.update(
            video_key,
            status=status,
            attempts=0,
            next_retry_at=None,
            error=None,
            **fields,
        )

    def mark_cleaned(self, video_key: str) -> bool:
        return self.update(video_key, cleaned_at=iso())

    def all_videos(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM videos ORDER BY updated_at ASC"
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS total FROM videos GROUP BY status ORDER BY status"
            ).fetchall()
        return {row["status"]: int(row["total"]) for row in rows}

    def total(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS total FROM videos").fetchone()
        return int(row["total"]) if row else 0

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM videos ORDER BY updated_at DESC LIMIT ?", (max(1, limit),)
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def list_by_status(self, status: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM videos WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                (status, max(1, limit)),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def uploads_today(self) -> int:
        start = utc_now().strftime("%Y-%m-%dT00:00:00Z")
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total FROM videos WHERE status = ? AND updated_at >= ?",
                (STATUS_UPLOADED, start),
            ).fetchone()
        return int(row["total"]) if row else 0

    def start_run(self) -> int:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT INTO runs (started_at, stats) VALUES (?, '{}')", (iso(),)
            )
            return int(cursor.lastrowid)

    def finish_run(self, run_id: int, stats: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE runs SET finished_at = ?, stats = ? WHERE id = ?",
                (iso(), json.dumps(stats, ensure_ascii=False), run_id),
            )

    def audit_log(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (max(1, limit),)
            ).fetchall()
        return [dict(row) for row in rows]
