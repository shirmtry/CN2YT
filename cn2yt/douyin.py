from __future__ import annotations

import importlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import Config
from .media_validation import validate_media_file
from .models import STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED
from .reason_codes import detect_download_reason_code
from .utils import derive_video_id, safe_name

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_VIDEO_PATH = re.compile(r"/video/(\d+)")
_SHARE_VIDEO_PATH = re.compile(r"/(?:share/)?video/(\d+)")


def normalize_douyin_url(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return text
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if not host.endswith("douyin.com") and not host.endswith("iesdouyin.com"):
        return text
    query = parse_qs(parsed.query)
    modal_id = (query.get("modal_id") or query.get("vid") or [""])[0]
    if modal_id and modal_id.isdigit():
        return f"https://www.douyin.com/video/{modal_id}"

    path = parsed.path.rstrip("/")
    match = _VIDEO_PATH.search(path)
    if match and (host.endswith("douyin.com") and not host.endswith("iesdouyin.com")):
        return f"https://www.douyin.com/video/{match.group(1)}"
    if host.endswith("iesdouyin.com"):
        share = _SHARE_VIDEO_PATH.search(path)
        if share:
            return f"https://www.iesdouyin.com/share/video/{share.group(1)}"
    if host in ("v.douyin.com", "www.v.douyin.com"):
        code = path.strip("/").split("/")[0]
        if code:
            return f"https://v.douyin.com/{code}"
    if host.endswith("douyin.com"):
        return f"https://www.douyin.com{path}" if path else "https://www.douyin.com/"
    return text


def redact_douyin_text(value: object, config: Config) -> str:
    text = str(value or "")
    paths = {
        config.douyin.cookies_file,
        config.cookie_for("douyin"),
        config.downloader.cookies_file,
    }
    for path in paths:
        if path:
            text = text.replace(str(path), "<redacted-cookie-file>")
    return text


@dataclass
class DouyinAttempt:
    provider: str
    ok: bool
    error: str = ""
    reason_code: str = ""
    started_at: str = ""
    ended_at: str = ""
    outcome: str = ""
    http_status: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def as_text(self) -> str:
        suffix = f" [{self.reason_code}]" if (not self.ok and self.reason_code) else ""
        return f"{self.provider}: {'ok' if self.ok else (self.error or 'failed') + suffix}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.provider,
            "outcome": self.outcome or ("ok" if self.ok else "failed"),
            "ok": bool(self.ok),
            "reason_code": self.reason_code,
            "http_status": self.http_status,
            "error_summary": str(self.error or "")[:500],
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "detail": self.detail,
        }


@dataclass
class DouyinResult:
    ok: bool
    provider: str = ""
    path: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    attempts: list[DouyinAttempt] = field(default_factory=list)
    error: str = ""
    reason_code: str = ""
    root_cause: str = ""
    diagnostics: list[dict[str, Any]] = field(default_factory=list)

    @property
    def attempt_text(self) -> str:
        return " | ".join(attempt.as_text() for attempt in self.attempts)


def _extract_json(text: str) -> dict[str, Any] | None:
    cleaned = _ANSI.sub("", text or "").strip()
    try:
        payload = json.loads(cleaned)
        return payload if isinstance(payload, dict) else None
    except ValueError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            payload = json.loads(cleaned[start : end + 1])
            return payload if isinstance(payload, dict) else None
        except ValueError:
            return None
    return None


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _http_status_from_text(text: str) -> int | None:
    match = re.search(r"(?:HTTP(?:\s+Error)?\s*:|status(?:_code)?\s*[=:]\s*)([45]\d\d)\b", text or "", re.I)
    return int(match.group(1)) if match else None


def _safe_summary(text: object, limit: int = 500) -> str:
    value = _ANSI.sub("", str(text or ""))
    value = re.sub(r"(?i)(cookie|authorization|token|sessionid)\s*[=:]\s*[^\s;|]+", r"\1=<redacted>", value)
    value = " ".join(value.split())
    return value[:limit]


def _attempt_error_code(text: str, http_status: int | None = None) -> str:
    code = detect_download_reason_code(text, http_status=http_status)
    return code if code != "failed" else "blocked_douyin_all_strategies_failed"


def _write_diagnostics(workdir: Path, payload: dict[str, Any]) -> None:
    try:
        workdir.mkdir(parents=True, exist_ok=True)
        path = workdir / "download_diagnostics.json"
        existing: dict[str, Any] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, ValueError):
                existing = {}
        attempts = existing.get("attempts") if isinstance(existing.get("attempts"), list) else []
        new_attempts = payload.get("attempts") if isinstance(payload.get("attempts"), list) else []
        if new_attempts:
            attempts = [*attempts, *new_attempts]
        merged = dict(existing)
        merged.update(payload)
        merged["attempts"] = attempts
        path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _choose_root_reason(attempts: list[DouyinAttempt]) -> str:
    priority = [
        "blocked_douyin_rate_limited",
        "blocked_douyin_access_challenge",
        "blocked_datacenter_ip",
        "blocked_cookie_decrypt_failed",
        "blocked_cookies_needed",
        "blocked_douyin_private",
        "blocked_region_restricted",
        "blocked_douyin_not_found",
        "download_media_invalid",
        "download_media_url_missing",
        "download_timeout",
        "download_network_error",
        "download_http_error",
        "extractor_bug",
    ]
    codes = {attempt.reason_code for attempt in attempts if not attempt.ok and attempt.reason_code}
    for code in priority:
        if code in codes:
            return code
    return "blocked_douyin_all_strategies_failed"


def _safe_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _safe_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _safe_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return text


def _first_url(obj: Any) -> str:
    data = _safe_dict(obj)
    for key in ("url_list", "urlList"):
        raw = data.get(key)
        if isinstance(raw, list):
            for item in raw:
                url = _safe_url(item)
                if url:
                    return url
    return _safe_url(data.get("url"))


def _safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _parse_share_payload_safe(data: Any, aweme_id: str) -> tuple[dict[str, Any] | None, str, str]:
    """Parse Douyin share-page JSON without crashing on None/missing keys."""
    if data is None:
        return None, "extractor_bug", "DouyinSolver tra ve None"
    if not isinstance(data, dict):
        return None, "extractor_bug", "response khong phai JSON object"
    if not data:
        return None, "download_media_url_missing", "empty_video_response"
    loader = _safe_dict(data.get("loaderData"))
    page = _safe_dict(loader.get("video_(id)/page"))
    res = _safe_dict(page.get("videoInfoRes"))
    item: dict[str, Any] | None = None
    items = res.get("item_list")
    if isinstance(items, list) and items and isinstance(items[0], dict):
        item = items[0]
    if item is None:
        for candidate in (
            data.get("aweme_detail"),
            page.get("aweme_detail"),
            loader.get("aweme_detail"),
        ):
            if isinstance(candidate, dict) and candidate:
                item = candidate
                break
    if item is None:
        filter_info = _safe_dict(res.get("filter_detail")) or _safe_dict(page.get("filter_detail"))
        filter_msg = str(
            filter_info.get("detail_msg")
            or filter_info.get("filter_reason")
            or filter_info.get("notice")
            or ""
        ).strip()
        if filter_msg:
            summary = _safe_summary(filter_msg, 200)
            code = detect_download_reason_code(summary)
            if code == "failed":
                code = "blocked_douyin_not_found"
            return None, code, f"share_page_filter: {summary}"
        if not res and not page:
            return None, "download_media_url_missing", "share page khong co videoInfoRes"
        return None, "blocked_douyin_not_found", "item_list rong hoac video khong ton tai"
    video = _safe_dict(item.get("video"))
    play_url = _first_url(video.get("play_addr"))
    if not play_url:
        for br in _safe_list(video.get("bit_rate")):
            play_url = _first_url(_safe_dict(br).get("play_addr"))
            if play_url:
                break
    if play_url:
        play_url = play_url.replace("playwm", "play")
    author = _safe_dict(item.get("author"))
    images: list[str] = []
    raw_images = item.get("images")
    if isinstance(raw_images, list):
        for image in raw_images:
            url = _first_url(image)
            if url:
                images.append(url)
    metadata = {
        "aweme_id": str(item.get("aweme_id") or aweme_id),
        "title": str(item.get("desc") or item.get("title") or ""),
        "author": str(author.get("nickname") or ""),
        "author_id": str(author.get("unique_id") or author.get("short_id") or author.get("uid") or ""),
        "duration_ms": _safe_int(video.get("duration") or item.get("duration")),
        "cover": _first_url(video.get("cover")) or _first_url(video.get("origin_cover")),
        "play_url": play_url,
        "images": images,
        "is_gallery": bool(images) and not play_url,
    }
    if images and not play_url:
        return None, "download_media_url_missing", "link la gallery/anh, khong co media video"
    if not play_url:
        return None, "download_media_url_missing", "无水印视频地址为空"
    parsed = urlparse(play_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None, "download_media_url_missing", "media URL khong hop le"
    return metadata, "", ""


def _extract_avd_slot_events(stderr: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw_line in (stderr or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        event = str(payload.get("event") or "")
        if "douyin_slot" not in event:
            continue
        events.append(
            {
                "slot": str(payload.get("slot") or ""),
                "event": event,
                "error": _safe_summary(payload.get("error") or "", 240),
            }
        )
    return events


def avd_executable() -> str | None:
    scripts = Path(sys.executable).parent
    for name in ("avd.exe", "avd"):
        candidate = scripts / name
        if candidate.is_file():
            return str(candidate)
    return shutil.which("avd") or shutil.which("avd.exe")


def _find_video(directory: Path) -> Path | None:
    if not directory.is_dir():
        return None
    videos = [
        path
        for path in directory.rglob("*")
        if path.is_file() and path.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}
        and ".part" not in path.name.lower()
    ]
    return max(videos, key=lambda path: path.stat().st_size) if videos else None


def _probe_duration(path: str | None, ffprobe_path: str) -> float | None:
    if not path or not Path(path).is_file():
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if proc.returncode == 0:
            return float((proc.stdout or "").strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return None


def _move_to_root(path: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    if path.parent.resolve() == dest.resolve():
        return path
    target = dest / path.name
    if target.exists():
        target.unlink()
    shutil.move(str(path), str(target))
    return target


def _run_avd(
    url: str,
    dest: Path,
    logger: logging.Logger,
    timeout: int = 300,
    *,
    config: Config | None = None,
) -> DouyinResult:
    started = _iso_now()
    executable = avd_executable()
    if not executable:
        attempt = DouyinAttempt(
            "avd",
            False,
            "chua cai (pip install agent-video-downloader)",
            reason_code="extractor_bug",
            started_at=started,
            ended_at=_iso_now(),
            outcome="failed",
        )
        return DouyinResult(ok=False, provider="avd", attempts=[attempt], error=attempt.error, reason_code=attempt.reason_code, root_cause=attempt.reason_code)
    command = [
        executable,
        "download",
        url,
        "--dest",
        str(dest),
        "--json",
        "--no-verify",
        "--no-truth",
    ]
    logger.info("Thu tai Douyin bang avd: %s", url)
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        proc = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        attempt = DouyinAttempt(
            "avd", False, f"timeout sau {timeout}s", reason_code="download_timeout",
            started_at=started, ended_at=_iso_now(), outcome="failed", detail={"timeout_s": timeout},
        )
        return DouyinResult(ok=False, provider="avd", attempts=[attempt], error=attempt.error, reason_code="download_timeout", root_cause="download_timeout")
    except OSError as exc:
        attempt = DouyinAttempt(
            "avd", False, _safe_summary(exc), reason_code="download_network_error",
            started_at=started, ended_at=_iso_now(), outcome="failed",
        )
        return DouyinResult(ok=False, provider="avd", attempts=[attempt], error=attempt.error, reason_code=attempt.reason_code, root_cause=attempt.reason_code)
    slot_events = _extract_avd_slot_events(proc.stderr or "")
    payload = _extract_json(proc.stdout or "")
    if payload is None:
        safe_tail = " | ".join(
            line.strip() for line in (proc.stderr or proc.stdout or "").splitlines()
            if line.strip() and not line.strip().startswith("{")
        )[-400:]
        reason_code = detect_download_reason_code(safe_tail)
        if reason_code == "failed":
            reason_code = "extractor_bug" if "json" in safe_tail.lower() else "blocked_douyin_all_strategies_failed"
        attempt = DouyinAttempt(
            "avd",
            False,
            f"exit={proc.returncode}: {safe_tail or 'khong co JSON output'}",
            reason_code=reason_code,
            started_at=started,
            ended_at=_iso_now(),
            outcome="failed",
            detail={"exit_code": proc.returncode, "slot_events": slot_events},
        )
        return DouyinResult(ok=False, provider="avd", attempts=[attempt], error=attempt.error, reason_code=reason_code, root_cause=reason_code, diagnostics=[attempt.as_dict()])
    if str(payload.get("status") or "") != "ok":
        error = str(payload.get("error") or payload.get("reason") or "avd status != ok")
        chain = payload.get("extractor_chain") if isinstance(payload.get("extractor_chain"), list) else []
        tried = payload.get("slots_tried") if isinstance(payload.get("slots_tried"), list) else []
        slot_failures = [event.get("error", "") for event in slot_events if event.get("error") and "fail" in event.get("event", "")]
        tried_signals = [str(item.get("failure_signal") or "") for item in tried if isinstance(item, dict) and item.get("failure_signal")]
        specific_text = " | ".join(part for part in [*slot_failures, *tried_signals] if part)
        reason_code = detect_download_reason_code(specific_text) if specific_text else "failed"
        if reason_code == "failed":
            reason_code = detect_download_reason_code(error + " | " + (proc.stderr or ""))
        if reason_code == "failed":
            reason_code = "blocked_douyin_all_strategies_failed"
        summary_parts = [f"avd_error={error}"]
        if chain:
            summary_parts.append(f"chain={chain}")
        if specific_text:
            summary_parts.append(f"slot_signals={specific_text[:260]}")
        attempt = DouyinAttempt(
            "avd",
            False,
            " | ".join(summary_parts),
            reason_code=reason_code,
            started_at=started,
            ended_at=_iso_now(),
            outcome="failed",
            detail={
                "exit_code": proc.returncode,
                "aggregate_error": error,
                "extractor_chain": chain,
                "slots_tried": tried,
                "slot_events": slot_events,
            },
        )
        return DouyinResult(ok=False, provider="avd", attempts=[attempt], error=attempt.error, reason_code=reason_code, root_cause=reason_code, diagnostics=[attempt.as_dict()])
    artifact = payload.get("artifact_path")
    path = Path(str(artifact)) if artifact else None
    if path is None or not path.is_file():
        path = _find_video(dest)
    if path is None or not path.is_file():
        attempt = DouyinAttempt(
            "avd", False, "khong tim thay file video sau khi tai", reason_code="download_media_invalid",
            started_at=started, ended_at=_iso_now(), outcome="failed",
            detail={"slot_events": slot_events},
        )
        return DouyinResult(ok=False, provider="avd", attempts=[attempt], error=attempt.error, reason_code=attempt.reason_code, root_cause=attempt.reason_code)
    validation = validate_media_file(
        path,
        ffprobe_path=(config.editor.ffprobe_path if config else "ffprobe"),
        ffmpeg_path=(config.editor.ffmpeg_path if config else "ffmpeg"),
        require_audio=False,
        full_decode=True,
        timeout=min(600, max(120, int(timeout) * 2)),
        include_sha256=True,
    )
    if not validation.get("valid"):
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass
        attempt = DouyinAttempt(
            "avd",
            False,
            f"media khong hop le: {validation.get('reason')}",
            reason_code="download_media_invalid",
            started_at=started,
            ended_at=_iso_now(),
            outcome="failed",
            detail={"slot_events": slot_events, "validation": validation},
        )
        return DouyinResult(ok=False, provider="avd", attempts=[attempt], error=attempt.error, reason_code="download_media_invalid", root_cause="download_media_invalid", diagnostics=[attempt.as_dict()])
    path = _move_to_root(path, dest)
    from .media_validation import save_validation
    save_validation(path, validation)
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    attempt = DouyinAttempt(
        "avd",
        True,
        reason_code="",
        started_at=started,
        ended_at=_iso_now(),
        outcome="ok",
        detail={"slot_events": slot_events, "provider": _slot_provider(slot_events), "validation": validation},
    )
    return DouyinResult(
        ok=True,
        provider="avd",
        path=str(path),
        metadata=metadata,
        attempts=[attempt],
        diagnostics=[attempt.as_dict()],
    )


def _slot_provider(slot_events: list[dict[str, Any]]) -> str:
    for event in reversed(slot_events):
        if event.get("event") == "douyin_slot_ok" and event.get("slot"):
            return str(event["slot"])
    return "avd:unknown"


def _solver_exception_reason(exc: BaseException) -> tuple[str, str]:
    code = getattr(exc, "code", None)
    name = exc.__class__.__name__.lower()
    message = _safe_summary(exc, 300)
    http_status: int | None = None
    try:
        if code is not None:
            http_status = int(code)
    except (TypeError, ValueError):
        http_status = None
    if http_status in (401, 403):
        return "blocked_cookies_needed", message
    if http_status == 404:
        return "blocked_douyin_not_found", message
    if http_status == 429:
        return "blocked_douyin_rate_limited", message
    if "timeout" in name or "timed out" in message.lower() or "timeout" in message.lower():
        return "download_timeout", message
    if "connection" in name or any(token in message.lower() for token in ("connection", "network", "dns", "ssl")):
        return "download_network_error", message
    detected = detect_download_reason_code(message, http_status=http_status)
    if detected != "failed":
        return detected, message
    if http_status is not None and http_status >= 500:
        return "download_http_error", message
    if any(token in message.lower() for token in ("json", "parse", "解析", "decode")):
        return "extractor_bug", message
    return "extractor_bug", message


def _try_douyin_solver(
    url: str,
    dest: Path,
    logger: logging.Logger,
    *,
    config: Config | None = None,
) -> DouyinResult:
    started = _iso_now()
    aweme_id = derive_video_id(normalize_douyin_url(url), "douyin")
    for module_name in ("douyin_downloader", "douyin_solver", "DouyinSolver"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        except Exception as exc:
            reason, summary = _solver_exception_reason(exc)
            attempt = DouyinAttempt("DouyinSolver", False, f"import loi: {summary}", reason_code=reason, started_at=started, ended_at=_iso_now(), outcome="failed")
            return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code=reason, root_cause=reason)
        downloader_class = getattr(module, "DouyinDownloader", None)
        if not callable(downloader_class):
            continue
        try:
            try:
                timeout = max(15, int(config.douyin.timeout_seconds)) if config else 120
                downloader = downloader_class(timeout=timeout)
            except TypeError:
                downloader = downloader_class()
        except Exception as exc:
            reason, summary = _solver_exception_reason(exc)
            attempt = DouyinAttempt("DouyinSolver", False, f"init loi: {summary}", reason_code=reason, started_at=started, ended_at=_iso_now(), outcome="failed")
            return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code=reason, root_cause=reason)
        info_obj: Any = None
        metadata: dict[str, Any] = {}
        fetch_share = getattr(downloader, "_fetch_share_page", None)
        parse_url = getattr(module, "extract_video_id", None) if aweme_id else None
        if not aweme_id and callable(parse_url):
            try:
                aweme_id = str(parse_url(url) or "")
            except Exception:
                aweme_id = ""
        if not aweme_id:
            reason = "extractor_bug"
            attempt = DouyinAttempt("DouyinSolver", False, "khong lay duoc aweme_id tu URL", reason_code=reason, started_at=started, ended_at=_iso_now(), outcome="failed")
            return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code=reason, root_cause=reason)
        try:
            if callable(fetch_share):
                raw_data = fetch_share(aweme_id)
                parsed, code, parse_error = _parse_share_payload_safe(raw_data, aweme_id)
                if parsed is None:
                    attempt = DouyinAttempt("DouyinSolver", False, parse_error, reason_code=code, started_at=started, ended_at=_iso_now(), outcome="failed")
                    return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=parse_error, reason_code=code, root_cause=code)
                metadata = {
                    "title": str(parsed.get("title") or ""),
                    "author": str(parsed.get("author") or ""),
                    "author_id": str(parsed.get("author_id") or ""),
                    "duration_s": (float(parsed.get("duration_ms") or 0) / 1000.0) or None,
                    "thumbnail_url": str(parsed.get("cover") or ""),
                    "source_platform_post_id": str(parsed.get("aweme_id") or aweme_id),
                    "play_url": str(parsed.get("play_url") or ""),
                }
                play_url = str(parsed.get("play_url") or "")
            else:
                info_obj = downloader.parse(url)
                if getattr(info_obj, "is_gallery", False):
                    reason = "download_media_url_missing"
                    attempt = DouyinAttempt("DouyinSolver", False, "link la gallery/anh, pipeline chi xu ly video", reason_code=reason, started_at=started, ended_at=_iso_now(), outcome="failed")
                    return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code=reason, root_cause=reason)
                play_url = _safe_url(getattr(info_obj, "play_url", "") or "")
                if not play_url:
                    reason = "download_media_url_missing"
                    attempt = DouyinAttempt("DouyinSolver", False, "DouyinSolver khong tra ve media URL", reason_code=reason, started_at=started, ended_at=_iso_now(), outcome="failed")
                    return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code=reason, root_cause=reason)
                metadata = {
                    "title": str(getattr(info_obj, "title", "") or ""),
                    "author": str(getattr(info_obj, "author", "") or ""),
                    "author_id": str(getattr(info_obj, "author_id", "") or ""),
                    "duration_s": (float(getattr(info_obj, "duration", 0) or 0) / 1000.0) or None,
                    "thumbnail_url": str(getattr(info_obj, "cover", "") or ""),
                    "source_platform_post_id": str(getattr(info_obj, "aweme_id", "") or aweme_id),
                    "play_url": play_url,
                }
        except Exception as exc:
            reason, summary = _solver_exception_reason(exc)
            attempt = DouyinAttempt("DouyinSolver", False, f"parse loi: {summary}", reason_code=reason, started_at=started, ended_at=_iso_now(), outcome="failed")
            return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code=reason, root_cause=reason)

        dest.mkdir(parents=True, exist_ok=True)
        video_id = safe_name(aweme_id, 60) or aweme_id
        canonical = dest / f"{video_id}.mp4"
        tmp_path = dest / f".{video_id}.solver.part.mp4"
        try:
            if tmp_path.exists():
                tmp_path.unlink()
            download_method = getattr(downloader, "download", None)
            if callable(download_method):
                download_method(play_url, tmp_path)
            else:
                download_video = getattr(downloader, "download_video", None)
                if not callable(download_video) or info_obj is None:
                    raise RuntimeError("DouyinSolver khong co download API")
                produced = download_video(info_obj, str(dest))
                produced_path = Path(str(produced))
                if produced_path.is_file():
                    if tmp_path.exists():
                        tmp_path.unlink()
                    shutil.move(str(produced_path), str(tmp_path))
            if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
                raise ValueError("DouyinSolver khong tao duoc file video")
            validation = validate_media_file(
                tmp_path,
                ffprobe_path=(config.editor.ffprobe_path if config else "ffprobe"),
                ffmpeg_path=(config.editor.ffmpeg_path if config else "ffmpeg"),
                require_audio=False,
                full_decode=True,
                timeout=300,
                include_sha256=True,
            )
            if not validation.get("valid"):
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
                reason = "download_media_invalid"
                attempt = DouyinAttempt("DouyinSolver", False, f"media khong hop le: {validation.get('reason')}", reason_code=reason, started_at=started, ended_at=_iso_now(), outcome="failed", detail={"validation": validation})
                return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code=reason, root_cause=reason)
            os.replace(tmp_path, canonical)
            from .media_validation import save_validation
            save_validation(canonical, validation)
            attempt = DouyinAttempt("DouyinSolver", True, started_at=started, ended_at=_iso_now(), outcome="ok", detail={"validation": validation})
            return DouyinResult(ok=True, provider="DouyinSolver", path=str(canonical), metadata=metadata, attempts=[attempt], diagnostics=[attempt.as_dict()])
        except Exception as exc:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            reason, summary = _solver_exception_reason(exc)
            if reason == "extractor_bug" and "khong tao duoc" in summary.lower():
                reason = "download_media_invalid"
            attempt = DouyinAttempt("DouyinSolver", False, f"download loi: {summary}", reason_code=reason, started_at=started, ended_at=_iso_now(), outcome="failed")
            return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code=reason, root_cause=reason)
    attempt = DouyinAttempt("DouyinSolver", False, "chua cai dat", reason_code="extractor_bug", started_at=started, ended_at=_iso_now(), outcome="failed")
    return DouyinResult(ok=False, provider="DouyinSolver", attempts=[attempt], error=attempt.error, reason_code="extractor_bug", root_cause="extractor_bug")


def download_douyin_via_strategies(
    url: str,
    workdir: Path,
    config: Config,
    logger: logging.Logger | None = None,
) -> DouyinResult:
    log = (logger or logging.getLogger("cn2yt.douyin")).getChild("douyin")
    workdir.mkdir(parents=True, exist_ok=True)
    attempts: list[DouyinAttempt] = []
    diagnostics: list[dict[str, Any]] = []

    solver = _try_douyin_solver(url, workdir, log, config=config)
    attempts.extend(solver.attempts)
    diagnostics.extend(solver.diagnostics)
    if solver.ok:
        _write_diagnostics(
            workdir,
            {
                "video_id": derive_video_id(normalize_douyin_url(url), "douyin"),
                "url": normalize_douyin_url(url),
                "checked_at": _iso_now(),
                "outcome": "ok",
                "provider": solver.provider,
                "reason_code": "",
                "attempts": [a.as_dict() for a in solver.attempts],
            },
        )
        return DouyinResult(
            ok=True,
            provider=solver.provider,
            path=solver.path,
            metadata=solver.metadata,
            attempts=attempts,
        )

    avd = _run_avd(
        url,
        workdir,
        log,
        timeout=max(30, config.douyin.timeout_seconds),
        config=config,
    )
    attempts.extend(avd.attempts)
    diagnostics.extend(avd.diagnostics)
    if avd.ok:
        _write_diagnostics(
            workdir,
            {
                "video_id": derive_video_id(normalize_douyin_url(url), "douyin"),
                "url": normalize_douyin_url(url),
                "checked_at": _iso_now(),
                "outcome": "ok",
                "provider": avd.provider,
                "reason_code": "",
                "attempts": [a.as_dict() for a in avd.attempts],
            },
        )
        return DouyinResult(
            ok=True,
            provider=avd.provider,
            path=avd.path,
            metadata=avd.metadata,
            attempts=attempts,
        )

    root = _choose_root_reason(attempts)
    error_text = "Tat ca strategy Douyin deu that bai: " + " | ".join(
        a.as_text() for a in attempts
    )
    _write_diagnostics(
        workdir,
        {
            "video_id": derive_video_id(normalize_douyin_url(url), "douyin"),
            "url": normalize_douyin_url(url),
            "checked_at": _iso_now(),
            "outcome": "failed",
            "provider": "",
            "reason_code": root,
            "root_cause": root,
            "attempts": [a.as_dict() for a in attempts],
        },
    )
    return DouyinResult(
        ok=False,
        attempts=attempts,
        error=error_text,
        reason_code=root,
        root_cause=root,
        diagnostics=diagnostics,
    )


def _probe_base(url: str) -> dict[str, Any]:
    normalized = normalize_douyin_url(url)
    return {
        "ok": False,
        "platform": "douyin",
        "id": derive_video_id(normalized, "douyin"),
        "title": "",
        "uploader": "",
        "duration": None,
        "availability": "unknown",
        "is_live": False,
        "requires_login": False,
        "is_private": False,
        "is_age_restricted": False,
        "webpage_url": normalized,
        "extractor_error": "",
        "error_category": "none",
        "error_hint": "",
        "blocked_status": None,
        "license": "",
        "view_count": 0,
        "thumbnail": "",
        "play_url": "",
    }


def probe_douyin_url(
    url: str,
    config: Config | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    log = (logger or logging.getLogger("cn2yt.douyin")).getChild("probe")
    normalized = normalize_douyin_url(url)
    result = _probe_base(normalized)
    if config is None:
        result.update(
            ok=False,
            error_category="douyin_all_strategies_failed",
            extractor_error="Can Config de probe Douyin.",
            blocked_status=STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED,
        )
        return result
    if not config.douyin.enabled:
        result.update(
            ok=False,
            error_category="douyin_all_strategies_failed",
            extractor_error="douyin.enabled=false trong config.",
            blocked_status=STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED,
        )
        return result

    from .discovery.youtube import probe_with_ytdlp

    yt_error = ""
    has_cookie = config.douyin_cookie_configured()
    if config.douyin.cookies_file is not None and not config.douyin.cookies_file.is_file():
        yt_error = f"douyin.cookies_file khong ton tai: {config.douyin.cookies_file}"
    if has_cookie:
        log.info("Probe Douyin bang yt-dlp + cookie: %s", normalized)
        yt = probe_with_ytdlp(normalized, config, log, platform="douyin")
        if yt.get("ok"):
            yt["platform"] = "douyin"
            yt["webpage_url"] = normalized
            yt["play_url"] = normalized
            log.info("Probe Douyin OK bang yt-dlp: %s", yt.get("id"))
            return yt
        yt_error = str(yt.get("extractor_error") or yt.get("error_category") or "")
        yt_error = redact_douyin_text(yt_error, config)
        if "dpapi" in yt_error.lower() or "decrypt" in yt_error.lower():
            log.warning(
                "Chrome cookie bi DPAPI/App-Bound Encryption chan. Hay export cookies.txt "
                "(Netscape) va set douyin.cookies_file, hoac dung Firefox."
            )
        elif "cookie" in yt_error.lower():
            log.warning(
                "yt-dlp bao thieu cookie Douyin. Mo Chrome -> douyin.com -> dong Chrome, "
                "roi kiem tra douyin.cookies_from_browser."
            )
    else:
        log.warning("Chua cau hinh cookie Douyin; bo qua buoc yt-dlp uu tien.")

    probe_dir = config.state.db_path.parent / "probe" / "douyin" / safe_name(
        str(result["id"]), 60
    )
    strategy = download_douyin_via_strategies(normalized, probe_dir, config, log)
    if strategy.ok:
        metadata = strategy.metadata or {}
        duration = metadata.get("duration_s") or _probe_duration(
            strategy.path, config.editor.ffprobe_path
        )
        result.update(
            ok=True,
            id=str(metadata.get("source_platform_post_id") or result["id"]),
            title=str(metadata.get("title") or ""),
            uploader=str(metadata.get("author") or ""),
            duration=duration,
            availability="public",
            thumbnail=str(metadata.get("thumbnail_url") or ""),
            play_url=str(strategy.path or ""),
            error_category="none",
            extractor_error="",
            blocked_status=None,
            license="",
        )
        log.info("Probe Douyin OK bang %s: %s", strategy.provider, result["id"])
        return result

    reason = strategy.error or strategy.attempt_text
    message = reason + (f" | yt-dlp: {yt_error}" if yt_error else "")
    message = redact_douyin_text(message, config)
    if "dpapi" in message.lower() or "decrypt" in message.lower():
        hint = (
            "Chrome cookie bi DPAPI/App-Bound Encryption. Hay export cookies.txt (Netscape) "
            "va set douyin.cookies_file, hoac dung Firefox; dong browser truoc khi doc cookie. "
            "Khong scrape HTML thu cong."
        )
    else:
        hint = (
            "Mo Chrome/Edge -> https://www.douyin.com (khong can dang nhap) -> dong browser -> "
            "set douyin.cookies_from_browser hoac douyin.cookies_file. "
            "Khong scrape HTML thu cong, khong retry vo han."
        )
    result.update(
        ok=False,
        error_category="douyin_all_strategies_failed",
        extractor_error=message[:1500],
        error_hint=hint,
        blocked_status=STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED,
        availability="blocked",
        reason_code=strategy.root_cause or strategy.reason_code or "",
    )
    log.warning("Probe Douyin that bai: %s", message[:300])
    return result
