from __future__ import annotations

import importlib.util
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .discovery.youtube import po_token_provider_status
from .localizer import TokenRouterClient
from .state import StateDB
from .ytdlp import YtDlpError, find_ytdlp, run_ytdlp

LEVELS = {"OK": "OK", "WARN": "WARN", "FAIL": "FAIL"}


@dataclass
class Check:
    name: str
    level: str
    detail: str


def _module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _browser_profile_check(spec: str) -> tuple[str, str]:
    browser, _, profile = spec.partition(":")
    browser = browser.strip().lower()
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming = Path(os.environ.get("APPDATA", ""))
    candidates = {
        "chrome": local / "Google" / "Chrome" / "User Data",
        "chromium": local / "Chromium" / "User Data",
        "edge": local / "Microsoft" / "Edge" / "User Data",
        "brave": local / "BraveSoftware" / "Brave-Browser" / "User Data",
        "firefox": roaming / "Mozilla" / "Firefox" / "Profiles",
    }
    base = candidates.get(browser)
    if base is None:
        return "WARN", f"chua ho tro kiem tra profile cho browser '{browser}'"
    if not base.is_dir():
        return "FAIL", f"khong thay user data cua {browser}: {base}"
    if profile:
        profile_path = base / profile
        if not profile_path.is_dir():
            return "WARN", f"khong thay profile '{profile}' trong {base}"
    return "OK", f"{browser} profile san sang: {base}"


def _version_line(command: list[str]) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    first = (result.stdout or "").strip().splitlines()
    return result.returncode == 0, first[0] if first else ""


def run_doctor(config: Config) -> int:
    checks: list[Check] = []

    ok = sys.version_info >= (3, 10)
    checks.append(Check("Python >= 3.10", "OK" if ok else "FAIL", sys.version.split()[0]))

    checks.append(
        Check(
            "PyYAML",
            "OK" if _module_available("yaml") else "FAIL",
            "da cai" if _module_available("yaml") else "pip install PyYAML",
        )
    )
    checks.append(
        Check(
            "requests",
            "OK" if _module_available("requests") else "FAIL",
            "da cai" if _module_available("requests") else "pip install requests",
        )
    )

    try:
        ytdlp_cmd = find_ytdlp(config.downloader.ytdlp_path)
        result = run_ytdlp([*ytdlp_cmd, "--version"], timeout=60)
        version = (result.stdout or "").strip().splitlines()
        checks.append(Check("yt-dlp", "OK" if result.returncode == 0 else "FAIL", version[0] if version else ""))
    except YtDlpError as exc:
        checks.append(Check("yt-dlp", "FAIL", str(exc)))

    ff_ok, ff_detail = _version_line([config.editor.ffmpeg_path, "-version"])
    checks.append(Check("ffmpeg", "OK" if ff_ok else "FAIL", ff_detail))
    fp_ok, fp_detail = _version_line([config.editor.ffprobe_path, "-version"])
    checks.append(Check("ffprobe", "OK" if fp_ok else "FAIL", fp_detail))

    checks.append(
        Check(
            "deep-translator",
            "OK" if _module_available("deep_translator") else "WARN",
            "da cai" if _module_available("deep_translator") else "Thieu; dich se can OpenAI hoac tat.",
        )
    )
    checks.append(
        Check(
            "google-api-python-client",
            "OK" if _module_available("googleapiclient") else "FAIL",
            "da cai" if _module_available("googleapiclient") else "pip install google-api-python-client",
        )
    )
    checks.append(
        Check(
            "croniter",
            "OK" if _module_available("croniter") else "WARN",
            "da cai" if _module_available("croniter") else "Thieu; scheduler dung interval.",
        )
    )

    try:
        config.ensure_directories()
        probe = config.app.workdir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append(Check("Thu muc ghi duoc", "OK", str(config.app.workdir)))
    except OSError as exc:
        checks.append(Check("Thu muc ghi duoc", "FAIL", str(exc)))

    try:
        with StateDB(config.state.db_path) as state:
            checks.append(Check("SQLite state", "OK", f"{state.total()} video trong DB"))
    except Exception as exc:
        checks.append(Check("SQLite state", "FAIL", str(exc)))

    secret = config.youtube.client_secret_file
    if secret and secret.is_file():
        checks.append(Check("client_secret.json", "OK", str(secret)))
    else:
        checks.append(Check("client_secret.json", "WARN", "Chua co; can cho upload that."))

    token = config.youtube.token_file
    if token and token.is_file():
        checks.append(Check("token.json", "OK", "Da xac thuc OAuth"))
    else:
        checks.append(Check("token.json", "WARN", "Chua co; chay: python -m cn2yt auth"))

    openai_key = config.localizer.openai.api_key
    checks.append(
        Check(
            "OPENAI_API_KEY",
            "OK" if openai_key else "WARN",
            "da dat" if openai_key else "Khong co; dung Google Translate (neu cai deep-translator).",
        )
    )

    tokenrouter = config.localizer.tokenrouter
    fallback_chain = " -> ".join(config.localizer.fallback_providers)
    checks.append(
        Check(
            "Localize provider",
            "OK" if config.localizer.translator != "none" else "WARN",
            f"{config.localizer.translator}; fallback={fallback_chain}; model={tokenrouter.model}",
        )
    )
    if tokenrouter.effective_api_key:
        checks.append(Check("TOKENROUTER_API_KEY", "OK", "da dat (khong in key)"))
        try:
            client = TokenRouterClient(tokenrouter, logging.getLogger("cn2yt.doctor"))
            response = client.ping()
            checks.append(
                Check(
                    "TokenRouter ping",
                    "OK",
                    f"model={tokenrouter.model}; response={response[:80]}",
                )
            )
        except Exception as exc:
            redacted = TokenRouterClient(
                tokenrouter, logging.getLogger("cn2yt.doctor")
            ).redact(exc)
            checks.append(Check("TokenRouter ping", "FAIL", redacted))
    else:
        checks.append(
            Check(
                "TOKENROUTER_API_KEY",
                "WARN",
                "chua dat; se fallback google/none (khong crash).",
            )
        )

    if config.youtube.dry_run:
        checks.append(Check("YouTube dry_run", "WARN", "dry_run=true: chua dang that."))
    else:
        checks.append(Check("YouTube dry_run", "OK", "dry_run=false: se dang that."))

    missing_cookies = []
    for platform, path in config.discovery.cookies.items():
        if path and not path.is_file():
            missing_cookies.append(f"{platform}={path}")
    checks.append(
        Check(
            "Cookie files",
            "WARN" if missing_cookies else "OK",
            ", ".join(missing_cookies) if missing_cookies else "Khong co cookie nao duoc cau hinh",
        )
    )

    yt_cookie = config.youtube.cookies_file
    if yt_cookie is None:
        checks.append(
            Check(
                "YouTube cookies",
                "WARN",
                "Chua cau hinh youtube.cookies_file (can neu gap BOT_CHECK/login).",
            )
        )
    elif not yt_cookie.is_file():
        checks.append(Check("YouTube cookies", "FAIL", f"Khong tim thay: {yt_cookie}"))
    else:
        try:
            with yt_cookie.open("rb") as handle:
                handle.read(1)
            checks.append(
                Check("YouTube cookies", "OK", f"Doc duoc: {yt_cookie} (khong in noi dung)")
            )
        except OSError as exc:
            checks.append(Check("YouTube cookies", "FAIL", f"Khong doc duoc {yt_cookie}: {exc}"))

    provider = config.youtube.po_token_provider
    if not provider:
        checks.append(
            Check("PO token provider", "WARN", "Chua cau hinh (chi can khi YouTube BOT_CHECK).")
        )
    else:
        level, detail = po_token_provider_status(
            provider,
            config.downloader.ytdlp_path,
            logging.getLogger("cn2yt.doctor"),
        )
        checks.append(Check("PO token provider", level, detail))

    checks.append(
        Check(
            "YouTube source",
            "OK" if config.youtube.enabled else "WARN",
            "enabled" if config.youtube.enabled else "youtube.enabled=false",
        )
    )

    checks.append(
        Check(
            "Douyin strategy",
            "OK" if config.douyin.enabled else "WARN",
            "yt-dlp(cookies) -> DouyinSolver -> avd",
        )
    )
    dy_browser = config.browser_for("douyin")
    if dy_browser:
        level, detail = _browser_profile_check(dy_browser)
        checks.append(Check("Douyin browser cookies", level, detail))
    else:
        checks.append(
            Check(
                "Douyin browser cookies",
                "WARN",
                "chua set douyin.cookies_from_browser/downloader.cookies_from_browser",
            )
        )
    if config.douyin.cookies_file is not None:
        if not config.douyin.cookies_file.is_file():
            checks.append(
                Check("Douyin cookies file", "FAIL", f"khong thay: {config.douyin.cookies_file}")
            )
        else:
            try:
                with config.douyin.cookies_file.open("rb") as handle:
                    handle.read(1)
                checks.append(
                    Check(
                        "Douyin cookies file",
                        "OK",
                        f"doc duoc: {config.douyin.cookies_file} (khong in noi dung)",
                    )
                )
            except OSError as exc:
                checks.append(Check("Douyin cookies file", "FAIL", str(exc)))

    if config.subtitles.enabled:
        missing = [
            name
            for name, module in (
                ("opencv-python", "cv2"),
                ("rapidocr-onnxruntime", "rapidocr_onnxruntime"),
                ("numpy", "numpy"),
            )
            if importlib.util.find_spec(module) is None
        ]
        checks.append(
            Check(
                "Subtitles OCR",
                "FAIL" if missing else "OK",
                (
                    f"mode={config.subtitles.mode}, {config.subtitles.ocr_engine}, "
                    f"-> {config.subtitles.target_language}, mask={config.subtitles.mask_mode}"
                    + (f"; thieu: {', '.join(missing)}" if missing else "")
                ),
            )
        )
    else:
        checks.append(Check("Subtitles OCR", "WARN", "subtitles.enabled=false"))

    if config.dubbing.enabled:
        dub_missing = []
        if config.dubbing.provider == "edge" and importlib.util.find_spec("edge_tts") is None:
            dub_missing.append("edge-tts")
        if (
            "openai_compatible" in [config.dubbing.provider, *config.dubbing.fallback_providers]
            and not config.dubbing.openai_compatible.effective_api_key
        ):
            dub_missing.append("TTS API key")
        voice_label = config.dubbing.voice or (
            "auto(" + config.dubbing.voice_map.get("male", "") + "|"
            + config.dubbing.voice_map.get("female", "") + ")"
        )
        level = "FAIL" if dub_missing else "OK"
        detail = (
            f"{config.dubbing.provider} -> {voice_label}, "
            f"mode={config.dubbing.audio_mode}"
            + (f"; thieu: {', '.join(dub_missing)}" if dub_missing else "")
        )
        if config.dubbing.audio_mode == "demucs" and importlib.util.find_spec("demucs") is None:
            level = "WARN" if not dub_missing else level
            detail += "; demucs chua cai -> fallback duck"
        checks.append(Check("Dubbing", level, detail))
    else:
        checks.append(Check("Dubbing", "WARN", "dubbing.enabled=false"))

    if not config.cleanup.enabled:
        checks.append(Check("Cleanup", "WARN", "cleanup.enabled=false (khong auto don dep)"))
    else:
        try:
            config.cleanup.keep_final_in.mkdir(parents=True, exist_ok=True)
            probe = config.cleanup.keep_final_in / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            level = "OK"
            detail = f"mode={config.cleanup.mode}, final={config.cleanup.keep_final_in}"
        except OSError as exc:
            level = "FAIL"
            detail = f"final dir khong ghi duoc: {exc}"
        checks.append(Check("Cleanup", level, detail))

    keywords = len(config.discovery.keywords)
    channels = len(config.discovery.channels)
    feed = config.discovery.feed_file
    checks.append(
        Check(
            "Nguon discovery",
            "OK" if (keywords or channels or feed) else "FAIL",
            f"keywords={keywords}, channels={channels}, feed={feed or 'khong'}",
        )
    )
    enabled_sources = len(config.discovery.enabled_sources())
    checks.append(
        Check(
            "Search sources",
            "OK" if (not keywords or enabled_sources) else "WARN",
            f"{enabled_sources} source dang bat",
        )
    )

    if config.legal.require_license:
        checks.append(Check("Giay phep", "OK", "require_license=true (kien nghi giu nguyen)"))
    else:
        checks.append(Check("Giay phep", "WARN", "require_license=false: rui ro ban quyen."))

    print("")
    print(f"{'Muc':<28} {'Ket qua':<8} Chi tiet")
    print("-" * 100)
    for check in checks:
        print(f"{check.name:<28} {LEVELS.get(check.level, check.level):<8} {check.detail}")
    print("")

    failures = [check for check in checks if check.level == "FAIL"]
    if failures:
        print(f"Co {len(failures)} muc FAIL can xu ly.")
        return 1
    print("Khong co loi nghiem trong.")
    return 0
