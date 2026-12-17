# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve()


def _collect_safe(package: str):
    datas = []
    binaries = []
    hiddenimports = []
    try:
        d, b, h = collect_all(package)
        datas.extend(d)
        binaries.extend(b)
        hiddenimports.extend(h)
    except Exception:
        try:
            datas.extend(collect_data_files(package))
        except Exception:
            pass
        try:
            hiddenimports.extend(collect_submodules(package))
        except Exception:
            pass
    return datas, binaries, hiddenimports


datas = [
    (str(ROOT / "cn2yt" / "dashboard_assets"), "cn2yt/dashboard_assets"),
    (str(ROOT / "config" / "config.example.yaml"), "config"),
    (str(ROOT / "assets" / "watermark.png"), "assets"),
    (str(ROOT / ".env.example"), "."),
    (str(ROOT / "README.md"), "."),
    (str(ROOT / "THIRD_PARTY_NOTICES.md"), "."),
    (str(ROOT / "CN2YT-Quick-Start-Windows.md"), "."),
]
binaries = []
hiddenimports = [
    "cn2yt.launcher",
    "cn2yt.dashboard",
    "cn2yt.dashboard_ui",
    "cn2yt.watermark",
    "cn2yt.runtime_paths",
    "cn2yt.cli",
    "cn2yt.ytdlp",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]

for package in (
    "cn2yt",
    "yt_dlp",
    "rapidocr_onnxruntime",
    "edge_tts",
    "deep_translator",
    "googleapiclient",
    "google_auth_oauthlib",
    "fastapi",
    "starlette",
    "uvicorn",
    "pydantic",
):
    pkg_datas, pkg_binaries, pkg_hidden = _collect_safe(package)
    datas.extend(pkg_datas)
    binaries.extend(pkg_binaries)
    hiddenimports.extend(pkg_hidden)

# Avoid duplicate data destinations that PyInstaller rejects.
_unique_data = []
_seen_data = set()
for source, destination in datas:
    key = (str(source), str(destination))
    if key not in _seen_data:
        _seen_data.add(key)
        _unique_data.append((source, destination))
datas = _unique_data

a = Analysis(
    [str(ROOT / "cn2yt_launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "pyflakes",
        "_pytest",
        "tkinter",
        "matplotlib",
        "IPython",
        "jupyter",
        "fastmcp",
        "mcp",
        "textual",
        "playwright",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CN2YT",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
