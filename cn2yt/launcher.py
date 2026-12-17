from __future__ import annotations

import argparse
import base64
import copy
import importlib
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from io import BytesIO
from pathlib import Path
from typing import Any

from . import __version__

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="CN2YT",
        description="CN2YT Windows launcher: khoi dong dashboard localhost, kiem tra moi truong va render watermark.",
    )
    parser.add_argument("--version", action="version", version=f"CN2YT {__version__}")
    parser.add_argument("--host", default=None, help="Host dashboard (mac dinh loopback 127.0.0.1).")
    parser.add_argument("--port", type=int, default=None, help="Port dashboard (mac dinh 8765).")
    parser.add_argument("--no-browser", action="store_true", help="Khong tu mo trinh duyet.")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Thu muc du lieu ghi duoc (mac dinh %%LOCALAPPDATA%%\\CN2YT).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Kiem tra config, FFmpeg/ffprobe, OCR, TTS, yt-dlp va watermark mac dinh roi thoat.",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Chay smoke test khong tuong tac tren du lieu tam roi thoat.",
    )
    parser.add_argument(
        "--smoke-report",
        default=None,
        help="Ghi ket qua --smoke-test / --check ra file JSON.",
    )
    return parser


def _print_json(payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        if sys.stdout is not None:
            print(text)
    except Exception:
        pass


def _write_report(path: str | None, payload: dict[str, Any]) -> None:
    if not path:
        return
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _tool_version(tool: str) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [tool, "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    if proc.returncode == 0:
        return True, lines[0] if lines else "ok"
    return False, lines[0] if lines else f"exit={proc.returncode}"


def _tool_search_dirs() -> list[Path]:
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        dirs.extend([exe_dir, exe_dir / "bin", exe_dir / "ffmpeg", exe_dir / "ffmpeg" / "bin"])
    from .runtime_paths import project_root, source_project_root

    for base in (project_root(), source_project_root()):
        for sub in (base, base / "bin", base / "ffmpeg", base / "ffmpeg" / "bin"):
            if sub not in dirs:
                dirs.append(sub)
    return dirs


def _resolve_tool(explicit: str, names: tuple[str, ...]) -> tuple[str | None, str]:
    candidates: list[str] = []
    value = (explicit or "").strip()
    if value:
        candidate_path = Path(value).expanduser()
        if candidate_path.is_file():
            candidates.append(str(candidate_path.resolve()))
        found = shutil.which(value)
        if found:
            candidates.append(found)
    for name in names:
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for directory in _tool_search_dirs():
        for name in names:
            path = directory / name
            if path.is_file():
                candidates.append(str(path))
    seen: set[str] = set()
    last_error = ""
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(candidate))
        if key in seen:
            continue
        seen.add(key)
        ok, detail = _tool_version(candidate)
        if ok:
            return candidate, detail
        last_error = detail
    return None, last_error or f"Khong tim thay {names[0]}"


def _configure_tools(config: Any, logger: logging.Logger) -> dict[str, Any]:
    names = ("ffmpeg.exe", "ffmpeg") if os.name == "nt" else ("ffmpeg",)
    probe_names = ("ffprobe.exe", "ffprobe") if os.name == "nt" else ("ffprobe",)
    ffmpeg, ffmpeg_detail = _resolve_tool(config.editor.ffmpeg_path, names)
    ffprobe, ffprobe_detail = _resolve_tool(config.editor.ffprobe_path, probe_names)
    report: dict[str, Any] = {
        "ffmpeg": {"ok": bool(ffmpeg), "path": ffmpeg or "", "version": ffmpeg_detail},
        "ffprobe": {"ok": bool(ffprobe), "path": ffprobe or "", "version": ffprobe_detail},
        "ok": bool(ffmpeg and ffprobe),
    }
    if ffmpeg:
        config.editor.ffmpeg_path = ffmpeg
    if ffprobe:
        config.editor.ffprobe_path = ffprobe
    if report["ok"]:
        logger.info("FFmpeg: %s | %s", ffmpeg, ffmpeg_detail)
        logger.info("ffprobe: %s | %s", ffprobe, ffprobe_detail)
    else:
        logger.error("Thieu FFmpeg/ffprobe: ffmpeg=%s (%s) | ffprobe=%s (%s)", ffmpeg, ffmpeg_detail, ffprobe, ffprobe_detail)
    return report


def _missing_tools_message() -> str:
    return (
        "Khong tim thay FFmpeg/ffprobe. CN2YT can ca ffmpeg.exe va ffprobe.exe de xu ly video.\n"
        "Cach cai dat tren Windows:\n"
        "  1. Mo PowerShell va chay: winget install Gyan.FFmpeg\n"
        "  2. Hoac tai FFmpeg tai https://ffmpeg.org/download.html, giai nen va them thu muc bin vao PATH.\n"
        "  3. Hoac dat ffmpeg.exe + ffprobe.exe canh CN2YT.exe (hoac trong thu muc bin/).\n"
        "Sau do khoi dong lai CN2YT.exe."
    )


def _module_status(name: str) -> dict[str, Any]:
    try:
        module = importlib.import_module(name)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    version = getattr(module, "__version__", "")
    return {"ok": True, "version": str(version or "")}


def _runtime_module_statuses() -> dict[str, Any]:
    names = {
        "ocr": "rapidocr_onnxruntime",
        "tts": "edge_tts",
        "yt_dlp": "yt_dlp",
        "translation": "deep_translator",
        "youtube": "googleapiclient",
    }
    return {key: _module_status(module) for key, module in names.items()}


def _pause_if_interactive(args: argparse.Namespace) -> None:
    if not getattr(sys, "frozen", False):
        return
    if args.check or args.smoke_test or os.environ.get("CI"):
        return
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            input("Nhan Enter de dong...")
    except Exception:
        pass


def _port_available(host: str, port: int) -> bool:
    try:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
        return True
    except OSError:
        return False


def _free_port(host: str = "127.0.0.1") -> int:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _run_check(args: argparse.Namespace) -> int:
    from .runtime_paths import initialize_runtime_data, is_frozen, project_root

    root = project_root()
    init_summary = initialize_runtime_data(root)
    from .config import Config

    config = Config.load()
    config.ensure_directories()
    logger = logging.getLogger("cn2yt.launcher")
    tools = _configure_tools(config, logger)
    modules = _runtime_module_statuses()
    watermark_path = config.watermark.image_path
    watermark_ok = bool(watermark_path and Path(watermark_path).is_file() and config.watermark.enabled)
    report = {
        "mode": "check",
        "version": __version__,
        "frozen": is_frozen(),
        "root": str(root),
        "config_path": str(config.path),
        "init": init_summary,
        "tools": tools,
        "modules": modules,
        "watermark": {
            "enabled": bool(config.watermark.enabled),
            "type": config.watermark.type,
            "image_path": str(watermark_path or ""),
            "exists": bool(watermark_path and Path(watermark_path).is_file()),
            "ok": watermark_ok,
        },
    }
    report["ok"] = bool(
        tools["ok"]
        and modules["ocr"]["ok"]
        and modules["tts"]["ok"]
        and modules["yt_dlp"]["ok"]
        and watermark_ok
    )
    _write_report(args.smoke_report, report)
    _print_json(report)
    return 0 if report["ok"] else 1


def _run_gui(args: argparse.Namespace) -> int:
    from .runtime_paths import initialize_runtime_data, is_frozen, project_root

    root = project_root()
    init_summary = initialize_runtime_data(root)
    from .config import Config, ConfigError
    from .logging_setup import setup_logging

    try:
        config = Config.load()
    except ConfigError as exc:
        print(f"Loi cau hinh CN2YT: {exc}")
        print(f"Thu muc du lieu: {root}")
        _pause_if_interactive(args)
        return 2
    config.ensure_directories()
    logger = setup_logging(config.app.log_level, config.app.log_dir)
    logger.info("CN2YT %s (%s)", __version__, "frozen" if is_frozen() else "source")
    logger.info("Thu muc du lieu: %s", root)
    logger.info("Config: %s", config.path)
    if init_summary.get("copied"):
        logger.info("Da khoi tao runtime data: %s", ", ".join(init_summary["copied"]))
    tools = _configure_tools(config, logger)
    if not tools["ok"]:
        print(_missing_tools_message())
        logger.error("Khong the khoi dong dashboard vi thieu FFmpeg/ffprobe.")
        _pause_if_interactive(args)
        return 2

    modules = _runtime_module_statuses()
    for key, value in modules.items():
        if value["ok"]:
            logger.info("Module %s: san sang%s", key, f" ({value['version']})" if value.get("version") else "")
        else:
            level = logger.warning if key in ("translation", "youtube") else logger.error
            level("Module %s: khong san sang (%s)", key, value.get("error", "missing"))
    if not (modules["ocr"]["ok"] and modules["tts"]["ok"] and modules["yt_dlp"]["ok"]):
        print("Thieu dependency bat buoc (OCR/TTS/yt-dlp). Hay cai lai ban phat hanh CN2YT.")
        _pause_if_interactive(args)
        return 2

    host = (args.host or config.dashboard.host or "127.0.0.1").strip()
    if not args.host and host not in _LOOPBACK_HOSTS:
        logger.warning("Host '%s' khong phai loopback; chuyen ve 127.0.0.1 de an toan.", host)
        host = "127.0.0.1"
    requested_port = args.port or config.dashboard.port
    port = requested_port
    if not _port_available(host, port):
        port = _free_port(host)
        logger.warning("Port %s dang bi chiem; dung port trong %s.", requested_port, port)
    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{browser_host}:{port}"
    logger.info("Dashboard: %s", url)
    logger.info("Logs: %s", config.app.log_dir / "pipeline.log")
    logger.info("Outputs: %s", config.cleanup.keep_final_in)
    logger.info("Nhan nut 'Tat' tren dashboard hoac dong cua so nay de dung ung dung.")
    from .dashboard import run_dashboard

    try:
        run_dashboard(
            config,
            logger,
            port=port,
            host=host,
            open_browser=not args.no_browser,
        )
    except KeyboardInterrupt:
        logger.info("Da nhan Ctrl+C; dang tat CN2YT.")
    except OSError as exc:
        logger.error("Khong khoi dong duoc dashboard: %s", exc)
        print(_missing_tools_message() if "ffmpeg" in str(exc).lower() else f"Khong khoi dong duoc dashboard: {exc}")
        _pause_if_interactive(args)
        return 1
    logger.info("CN2YT da tat an toan.")
    return 0


def _http_request(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, str], bytes]:
    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return int(response.status), {k.lower(): v for k, v in response.headers.items()}, response.read()


def _http_json_value(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> Any:
    status, _, body = _http_request(url, method=method, payload=payload, timeout=timeout)
    if status < 200 or status >= 300:
        raise RuntimeError(f"HTTP {status} cho {url}")
    return json.loads(body.decode("utf-8"))


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    data = _http_json_value(url, method=method, payload=payload, timeout=timeout)
    if not isinstance(data, dict):
        raise RuntimeError(f"JSON khong phai object cho {url}")
    return data


def _start_test_server(
    config: Any,
    logger: logging.Logger,
    *,
    on_open_data_folder: Any = None,
) -> tuple[str, Any, threading.Thread]:
    import uvicorn
    from .dashboard import create_app

    port = _free_port("127.0.0.1")
    holder: dict[str, Any] = {}

    def request_shutdown() -> None:
        server = holder.get("server")
        if server is not None:
            server.should_exit = True

    app = create_app(
        config,
        logger,
        on_shutdown=request_shutdown,
        on_open_data_folder=on_open_data_folder or (lambda _path: None),
    )
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
    )
    holder["server"] = server
    thread = threading.Thread(target=server.run, name="cn2yt-smoke-server", daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 25.0
    last_error = ""
    while time.time() < deadline:
        if not thread.is_alive():
            raise RuntimeError("Dashboard server thoat truoc khi san sang.")
        try:
            _http_json(url + "/api/app/info", timeout=1.0)
            return url, server, thread
        except Exception as exc:
            last_error = str(exc)
            time.sleep(0.15)
    server.should_exit = True
    thread.join(timeout=5.0)
    raise RuntimeError(f"Dashboard server khong san sang: {last_error}")


def _stop_test_server(url: str, server: Any, thread: threading.Thread) -> None:
    try:
        _http_json(url + "/api/app/shutdown", method="POST", payload={}, timeout=10.0)
    except Exception:
        server.should_exit = True
    thread.join(timeout=15.0)
    if thread.is_alive():
        server.should_exit = True
        thread.join(timeout=8.0)
    if thread.is_alive():
        raise RuntimeError("Dashboard server khong tat sau khi nhan shutdown.")


def _custom_logo_png() -> bytes:
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (320, 120), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((6, 10, 314, 110), radius=24, fill=(220, 38, 38, 220), outline=(255, 255, 255, 220), width=4)
    draw.rectangle((40, 36, 190, 84), fill=(255, 255, 255, 255))
    draw.rectangle((210, 36, 280, 84), fill=(254, 240, 138, 255))
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _run_smoke_test(args: argparse.Namespace) -> int:
    from .runtime_paths import initialize_runtime_data, is_frozen, project_root

    root = project_root()
    init_summary = initialize_runtime_data(root)
    from .config import Config
    from .logging_setup import setup_logging

    config = Config.load()
    config.ensure_directories()
    logger = setup_logging(config.app.log_level, config.app.log_dir)
    report: dict[str, Any] = {
        "mode": "smoke-test",
        "ok": False,
        "version": __version__,
        "frozen": is_frozen(),
        "root": str(root),
        "init": init_summary,
        "checks": {},
        "errors": [],
    }
    workdir: Path | None = None
    active_server: tuple[str, Any, threading.Thread] | None = None

    def require(condition: Any, message: str) -> None:
        if not condition:
            raise RuntimeError(message)

    def record(name: str, detail: Any) -> None:
        report["checks"][name] = detail
        logger.info("Smoke %s: OK", name)

    try:
        config_path = Path(config.path)
        default_watermark = config.watermark.image_path
        require(config_path.is_file(), f"Khong thay config: {config_path}")
        require(config.watermark.enabled, "Watermark mac dinh phai bat.")
        require(default_watermark is not None and default_watermark.is_file(), f"Khong thay watermark mac dinh: {default_watermark}")
        record(
            "config_and_default_watermark",
            {
                "config_path": str(config_path),
                "watermark_enabled": True,
                "watermark_path": str(default_watermark),
                "watermark_bytes": default_watermark.stat().st_size,
                "workdir": str(config.app.workdir),
            },
        )

        tools = _configure_tools(config, logger)
        require(tools["ok"], _missing_tools_message())
        record("ffmpeg_ffprobe", tools)

        from .subtitles import RapidOCREngine
        import cv2
        import numpy as np

        ocr_engine = RapidOCREngine()
        sample_image = np.full((128, 480, 3), 255, dtype=np.uint8)
        cv2.putText(sample_image, "CN2YT OCR", (16, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 0, 0), 3)
        ocr_result = ocr_engine(sample_image)
        record("ocr_init", {"engine": "rapidocr", "initialized": True, "sample_result_count": len(ocr_result or [])})

        import edge_tts

        require(hasattr(edge_tts, "Communicate"), "edge_tts.Communicate khong kha dung.")
        record(
            "tts_dependency",
            {
                "module": "edge_tts",
                "imported": True,
                "network_called": False,
                "note": "Online TTS requires internet; pipeline handles retry/failure as failed_dubbing/partial.",
            },
        )

        from .ytdlp import find_ytdlp, run_ytdlp

        ytdlp_cmd = find_ytdlp(config.downloader.ytdlp_path)
        ytdlp_res = run_ytdlp([*ytdlp_cmd, "--version"], timeout=60)
        require(ytdlp_res.returncode == 0 and (ytdlp_res.stdout or "").strip(), "yt-dlp --version that bai.")
        if is_frozen():
            direct = subprocess.run(
                [sys.executable, "-m", "yt_dlp", "--version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
            require(direct.returncode == 0 and (direct.stdout or "").strip(), "Frozen runner -m yt_dlp that bai.")
            ytdlp_version = (direct.stdout or "").strip().splitlines()[0]
            runner = "frozen-entrypoint"
        else:
            ytdlp_version = (ytdlp_res.stdout or "").strip().splitlines()[0]
            runner = "source-module"
        record("ytdlp", {"version": ytdlp_version, "runner": runner, "command": ytdlp_cmd[:2]})

        workdir = Path(tempfile.mkdtemp(prefix="smoke_", dir=config.app.workdir))
        input_video = workdir / "input.mp4"
        ffmpeg = config.editor.ffmpeg_path
        gen_proc = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=640x360:rate=24:duration=3",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=3",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                "-movflags",
                "+faststart",
                str(input_video),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        require(gen_proc.returncode == 0 and input_video.is_file(), f"Khong tao duoc video synthetic: {gen_proc.stderr[:300]}")

        from .editor import Editor
        from .media_validation import validate_media_file, file_sha256
        from .watermark import apply_watermark

        config.editor.enabled = True
        config.editor.width = 640
        config.editor.height = 360
        config.editor.fps = 24.0
        config.editor.audio_normalize = False
        config.editor.max_duration_seconds = 0.0
        config.editor.trim_start = 0.0
        config.editor.delogo = []
        config.editor.extra_filters = []
        config.editor.extra_args = []
        config.editor.subtitles = ""
        edit_result = Editor(config, logger).edit(input_video, workdir)
        edited_video = Path(edit_result.path)
        require(edited_video.is_file(), "Editor khong tao duoc output.")
        edit_validation = validate_media_file(
            edited_video,
            ffprobe_path=config.editor.ffprobe_path,
            ffmpeg_path=config.editor.ffmpeg_path,
            require_audio=True,
            full_decode=True,
        )
        require(edit_validation.get("valid"), f"Video edit khong hop le: {edit_validation.get('reason')}")
        record(
            "editor_export",
            {
                "output": str(edited_video),
                "width": edit_validation.get("width"),
                "height": edit_validation.get("height"),
                "duration_s": edit_validation.get("duration_s"),
                "has_audio": edit_validation.get("has_audio"),
                "full_decode": edit_validation.get("decode_ok"),
                "sha256": file_sha256(edited_video),
            },
        )

        default_wm = copy.deepcopy(config.watermark)
        default_wm_out = workdir / "edited_default_wm.mp4"
        default_wm_result = apply_watermark(
            edited_video,
            default_wm_out,
            default_wm,
            workdir=workdir,
            logger=logger,
            ffmpeg_path=config.editor.ffmpeg_path,
            ffprobe_path=config.editor.ffprobe_path,
        )
        require(default_wm_result.get("applied") and default_wm_result.get("qa", {}).get("ok"), "Watermark mac dinh QA that bai.")
        default_decode = validate_media_file(
            default_wm_out,
            ffprobe_path=config.editor.ffprobe_path,
            ffmpeg_path=config.editor.ffmpeg_path,
            require_audio=True,
            full_decode=True,
        )
        require(default_decode.get("valid"), f"Output watermark mac dinh khong hop le: {default_decode.get('reason')}")
        default_samples = default_wm_result["qa"].get("samples", [])
        require(
            default_samples and all(float(s.get("inside_mean_diff", 0)) > 0.25 for s in default_samples),
            "Watermark mac dinh khong thay ro trong frame QA.",
        )
        record(
            "default_watermark_render",
            {
                "output": str(default_wm_out),
                "width": default_wm_result.get("width"),
                "height": default_wm_result.get("height"),
                "duration": default_wm_result.get("duration"),
                "box": default_wm_result.get("box"),
                "source_kind": default_wm_result.get("source_kind"),
                "qa_ok": True,
                "min_inside_mean_diff": min(float(s.get("inside_mean_diff", 0)) for s in default_samples),
                "full_decode": True,
                "audio_preserved": default_wm_result.get("audio_preserved"),
                "output_sha256": default_wm_result.get("output_sha256"),
            },
        )

        url, server, thread = _start_test_server(config, logger)
        active_server = (url, server, thread)
        status, _, body = _http_request(url + "/")
        html = body.decode("utf-8", errors="replace")
        require(status == 200, "Dashboard / khong tra 200.")
        for token in (
            'id="watermarkBtn"',
            'id="watermarkModal"',
            'id="wmPreviewOverlay"',
            'id="dataFolderBtn"',
            'id="shutdownBtn"',
        ):
            require(token in html, f"Dashboard thieu UI token: {token}")
        app_info = _http_json(url + "/api/app/info")
        require(app_info.get("version") == __version__, "API app info sai version.")
        require(Path(app_info.get("config_path", "")) == config_path, "API app info sai config path.")
        wm_state = _http_json(url + "/api/watermark")
        require(wm_state.get("enabled") is True and wm_state.get("type") == "image", "API watermark khong dung mac dinh.")
        require(any(a.get("path") == "assets/watermark.png" for a in wm_state.get("assets", [])), "Thieu default watermark trong asset list.")
        asset_status, asset_headers, asset_bytes = _http_request(url + "/api/watermark/asset/watermark.png")
        require(asset_status == 200 and asset_bytes.startswith(b"\x89PNG\r\n\x1a\n"), "Asset watermark mac dinh khong hop le.")
        require("image/png" in asset_headers.get("content-type", ""), "Asset watermark sai content-type.")
        stats = _http_json(url + "/api/stats")
        videos = _http_json_value(url + "/api/videos")
        require(isinstance(stats, dict), "API stats khong hop le.")
        require(isinstance(videos, list), "API videos khong hop le.")

        enqueue = _http_json(
            url + "/api/enqueue",
            method="POST",
            payload={"video_ids": ["7000000000000000099"], "run": False},
        )
        require(enqueue.get("added") == 1, f"Enqueue smoke that bai: {enqueue}")
        record(
            "dashboard_http",
            {
                "url": url,
                "html_ok": True,
                "assets_ok": True,
                "watermark_api_ok": True,
                "default_asset_bytes": len(asset_bytes),
                "stats_keys": sorted(stats.keys()),
                "queued_video_id": "7000000000000000099",
            },
        )

        custom_png = _custom_logo_png()
        upload = _http_json(
            url + "/api/watermark/upload",
            method="POST",
            payload={
                "filename": "smoke_logo.png",
                "content_base64": base64.b64encode(custom_png).decode("ascii"),
            },
        )
        require(upload.get("ok") and str(upload.get("path", "")).startswith("assets/"), f"Upload logo that bai: {upload}")
        uploaded_path = root / str(upload["path"])
        require(uploaded_path.is_file(), "File logo upload khong duoc ghi vao assets.")
        require(uploaded_path.read_bytes() == custom_png, "File logo upload bi thay doi.")
        settings_payload = {
            "enabled": True,
            "type": "image",
            "image_path": upload["path"],
            "position": "top_right",
            "opacity": 0.8,
            "scale": 0.18,
            "margin_percent": 4,
            "start_seconds": 0,
            "end_seconds": None,
            "text": config.watermark.text,
            "text_color": config.watermark.text_color,
            "crf": config.watermark.crf,
            "preset": config.watermark.preset,
        }
        saved = _http_json(url + "/api/watermark/settings", method="POST", payload=settings_payload)
        require(saved.get("ok") and saved.get("watermark", {}).get("image_path") == upload["path"], "Luu watermark settings that bai.")
        reloaded = Config.load()
        require(reloaded.watermark.enabled, "Config reload mat watermark enabled.")
        require(reloaded.watermark.position == "top_right", "Config reload sai watermark position.")
        require(
            reloaded.watermark.image_path is not None
            and Path(reloaded.watermark.image_path).resolve() == uploaded_path.resolve(),
            "Config reload sai watermark image_path.",
        )
        record(
            "watermark_upload_and_settings",
            {
                "uploaded_path": str(uploaded_path),
                "uploaded_bytes": len(custom_png),
                "settings_saved": True,
                "config_persisted": True,
                "position": reloaded.watermark.position,
            },
        )

        custom_wm_out = workdir / "edited_custom_wm.mp4"
        custom_wm_result = apply_watermark(
            edited_video,
            custom_wm_out,
            reloaded.watermark,
            workdir=workdir,
            logger=logger,
            ffmpeg_path=config.editor.ffmpeg_path,
            ffprobe_path=config.editor.ffprobe_path,
        )
        require(custom_wm_result.get("applied") and custom_wm_result.get("qa", {}).get("ok"), "Watermark custom QA that bai.")
        require(
            Path(str(custom_wm_result.get("asset_path", ""))).resolve() == uploaded_path.resolve(),
            "Watermark custom khong dung logo vua upload.",
        )
        custom_decode = validate_media_file(
            custom_wm_out,
            ffprobe_path=config.editor.ffprobe_path,
            ffmpeg_path=config.editor.ffmpeg_path,
            require_audio=True,
            full_decode=True,
        )
        require(custom_decode.get("valid"), f"Output watermark custom khong hop le: {custom_decode.get('reason')}")
        custom_samples = custom_wm_result["qa"].get("samples", [])
        require(
            custom_samples and all(float(s.get("inside_mean_diff", 0)) > 0.25 for s in custom_samples),
            "Watermark custom khong thay ro trong frame QA.",
        )
        record(
            "custom_watermark_render",
            {
                "output": str(custom_wm_out),
                "width": custom_wm_result.get("width"),
                "height": custom_wm_result.get("height"),
                "duration": custom_wm_result.get("duration"),
                "box": custom_wm_result.get("box"),
                "source_kind": custom_wm_result.get("source_kind"),
                "asset_path": custom_wm_result.get("asset_path"),
                "qa_ok": True,
                "min_inside_mean_diff": min(float(s.get("inside_mean_diff", 0)) for s in custom_samples),
                "full_decode": True,
                "audio_preserved": custom_wm_result.get("audio_preserved"),
                "output_sha256": custom_wm_result.get("output_sha256"),
            },
        )

        _stop_test_server(*active_server)
        active_server = None
        record("dashboard_shutdown", {"ok": True, "graceful": True})

        url2, server2, thread2 = _start_test_server(reloaded, logger)
        active_server = (url2, server2, thread2)
        items = _http_json_value(url2 + "/api/videos")
        require(isinstance(items, list), "API videos sau restart khong hop le.")
        require(
            any(str(item.get("video_id")) == "7000000000000000099" for item in items if isinstance(item, dict)),
            "Job state khong con sau khi restart dashboard.",
        )
        wm_after = _http_json(url2 + "/api/watermark")
        require(wm_after.get("position") == "top_right", "Watermark config khong con sau restart.")
        require(wm_after.get("image_path") == upload["path"], "Watermark asset path khong con sau restart.")
        _stop_test_server(url2, server2, thread2)
        active_server = None
        log_file = config.app.log_dir / "pipeline.log"
        require(log_file.is_file() and log_file.stat().st_size > 0, "Log file khong duoc ghi.")
        record(
            "restart_state_persistence",
            {
                "ok": True,
                "video_present": True,
                "watermark_config_persisted": True,
                "log_file": str(log_file),
                "log_bytes": log_file.stat().st_size,
            },
        )
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        report["errors"].append(message)
        logger.error("Smoke test that bai: %s", message)
        recommendation = _missing_tools_message() if "FFmpeg/ffprobe" in message else ""
        if recommendation:
            report["hint"] = recommendation
        if active_server is not None:
            try:
                _stop_test_server(*active_server)
            except Exception:
                pass
    finally:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
        report["ok"] = not report["errors"]
        _write_report(args.smoke_report, report)
        _print_json(report)

    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    auto_temp: Path | None = None
    if args.data_dir:
        os.environ["CN2YT_HOME"] = str(Path(os.path.expandvars(args.data_dir)).expanduser().resolve())
    elif args.smoke_test:
        auto_temp = Path(tempfile.mkdtemp(prefix="cn2yt_smoke_"))
        os.environ["CN2YT_HOME"] = str(auto_temp)
    try:
        if args.smoke_test:
            return _run_smoke_test(args)
        if args.check:
            return _run_check(args)
        return _run_gui(args)
    except KeyboardInterrupt:
        if sys.stdout is not None:
            print("\nDa dung CN2YT.")
        return 130
    except Exception as exc:
        if sys.stdout is not None:
            print(f"Loi khong mong doi: {exc}")
        _pause_if_interactive(args)
        return 1
    finally:
        if auto_temp is not None:
            try:
                logging.shutdown()
                root_logger = logging.getLogger()
                for handler in list(root_logger.handlers):
                    root_logger.removeHandler(handler)
            except Exception:
                pass
            shutil.rmtree(auto_temp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
