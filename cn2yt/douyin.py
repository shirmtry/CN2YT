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
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import Config
from .models import STATUS_BLOCKED_DOUYIN_ALL_STRATEGIES_FAILED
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

    def as_text(self) -> str:
        return f"{self.provider}: {'ok' if self.ok else (self.error or 'failed')}"


@dataclass
class DouyinResult:
    ok: bool
    provider: str = ""
    path: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    attempts: list[DouyinAttempt] = field(default_factory=list)
    error: str = ""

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


def _run_avd(url: str, dest: Path, logger: logging.Logger, timeout: int = 300) -> DouyinResult:
    executable = avd_executable()
    if not executable:
        return DouyinResult(
            ok=False,
            provider="avd",
            attempts=[DouyinAttempt("avd", False, "chua cai (pip install agent-video-downloader)")],
        )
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
    except (OSError, subprocess.TimeoutExpired) as exc:
        return DouyinResult(
            ok=False,
            provider="avd",
            attempts=[DouyinAttempt("avd", False, str(exc))],
        )
    payload = _extract_json(proc.stdout or "")
    if payload is None:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
        return DouyinResult(
            ok=False,
            provider="avd",
            attempts=[DouyinAttempt("avd", False, f"exit={proc.returncode}: {' | '.join(tail)}")],
        )
    if str(payload.get("status") or "") != "ok":
        error = str(payload.get("error") or payload.get("reason") or "avd status != ok")
        chain = payload.get("extractor_chain") or []
        if chain:
            error += f" (chain={chain})"
        return DouyinResult(
            ok=False,
            provider="avd",
            attempts=[DouyinAttempt("avd", False, error)],
        )
    artifact = payload.get("artifact_path")
    path = Path(str(artifact)) if artifact else None
    if path is None or not path.is_file():
        path = _find_video(dest)
    if path is None or not path.is_file():
        return DouyinResult(
            ok=False,
            provider="avd",
            attempts=[DouyinAttempt("avd", False, "khong tim thay file video sau khi tai")],
        )
    path = _move_to_root(path, dest)
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    return DouyinResult(
        ok=True,
        provider="avd",
        path=str(path),
        metadata=metadata,
        attempts=[DouyinAttempt("avd", True)],
    )


def _try_douyin_solver(url: str, dest: Path, logger: logging.Logger) -> DouyinResult:
    for module_name in ("douyin_downloader", "douyin_solver", "DouyinSolver"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        except Exception as exc:
            return DouyinResult(
                ok=False,
                provider="DouyinSolver",
                attempts=[DouyinAttempt("DouyinSolver", False, f"import loi: {exc}")],
            )

        downloader_class = getattr(module, "DouyinDownloader", None)
        if callable(downloader_class):
            try:
                downloader = downloader_class()
                info = downloader.parse(url)
                if getattr(info, "is_gallery", False):
                    raise ValueError("link la gallery/anh, pipeline chi xu ly video")
                path = downloader.download_video(info, str(dest))
                metadata = {
                    "title": str(getattr(info, "title", "") or ""),
                    "author": str(getattr(info, "author", "") or ""),
                    "author_id": str(getattr(info, "author_id", "") or ""),
                    "duration_s": (float(getattr(info, "duration", 0) or 0) / 1000.0) or None,
                    "thumbnail_url": str(getattr(info, "cover", "") or ""),
                    "source_platform_post_id": str(getattr(info, "aweme_id", "") or ""),
                    "play_url": str(getattr(info, "play_url", "") or ""),
                }
                path = Path(path)
                if path.is_file():
                    path = _move_to_root(path, dest)
                    return DouyinResult(
                        ok=True,
                        provider="DouyinSolver",
                        path=str(path),
                        metadata=metadata,
                        attempts=[DouyinAttempt("DouyinSolver", True)],
                    )
            except Exception as exc:
                return DouyinResult(
                    ok=False,
                    provider="DouyinSolver",
                    attempts=[DouyinAttempt("DouyinSolver", False, str(exc))],
                )

        for name in ("download", "download_video", "extract_video"):
            function = getattr(module, name, None)
            if not callable(function):
                continue
            try:
                try:
                    result = function(url, str(dest))
                except TypeError:
                    result = function(url=url, output_dir=str(dest))
            except Exception as exc:
                return DouyinResult(
                    ok=False,
                    provider="DouyinSolver",
                    attempts=[DouyinAttempt(f"DouyinSolver.{name}", False, str(exc))],
                )
            path = None
            if isinstance(result, (str, Path)):
                candidate = Path(str(result))
                if candidate.is_file():
                    path = candidate
            elif isinstance(result, dict):
                for key in ("path", "artifact_path", "file", "video_path"):
                    value = result.get(key)
                    if value and Path(str(value)).is_file():
                        path = Path(str(value))
                        break
            if path is None:
                path = _find_video(dest)
            if path is not None:
                path = _move_to_root(path, dest)
                return DouyinResult(
                    ok=True,
                    provider=f"DouyinSolver.{name}",
                    path=str(path),
                    metadata=result if isinstance(result, dict) else {},
                    attempts=[DouyinAttempt("DouyinSolver", True)],
                )
        return DouyinResult(
            ok=False,
            provider="DouyinSolver",
            attempts=[DouyinAttempt("DouyinSolver", False, "khong co API single-URL phu hop")],
        )
    return DouyinResult(
        ok=False,
        provider="DouyinSolver",
        attempts=[DouyinAttempt("DouyinSolver", False, "chua cai dat")],
    )


def download_douyin_via_strategies(
    url: str,
    workdir: Path,
    config: Config,
    logger: logging.Logger | None = None,
) -> DouyinResult:
    log = (logger or logging.getLogger("cn2yt.douyin")).getChild("douyin")
    workdir.mkdir(parents=True, exist_ok=True)
    attempts: list[DouyinAttempt] = []

    solver = _try_douyin_solver(url, workdir, log)
    attempts.extend(solver.attempts)
    if solver.ok:
        return DouyinResult(
            ok=True,
            provider=solver.provider,
            path=solver.path,
            metadata=solver.metadata,
            attempts=attempts,
        )

    avd = _run_avd(url, workdir, log, timeout=max(30, config.douyin.timeout_seconds))
    attempts.extend(avd.attempts)
    if avd.ok:
        return DouyinResult(
            ok=True,
            provider=avd.provider,
            path=avd.path,
            metadata=avd.metadata,
            attempts=attempts,
        )

    return DouyinResult(
        ok=False,
        attempts=attempts,
        error="Tat ca strategy Douyin deu that bai: " + " | ".join(a.as_text() for a in attempts),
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
    )
    log.warning("Probe Douyin that bai: %s", message[:300])
    return result
