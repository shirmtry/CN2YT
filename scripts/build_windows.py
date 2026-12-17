from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
BUILD = ROOT / "build" / "pyinstaller"
EXE = DIST / "CN2YT.exe"
PORTABLE_ZIP = DIST / "CN2YT-Windows-x64-Portable.zip"
CHECKSUMS = DIST / "SHA256SUMS.txt"
SMOKE_REPORT = DIST / "CN2YT-smoke-report.json"
RELEASE_DOCS = (
    ROOT / "CN2YT-Quick-Start-Windows.md",
    ROOT / "THIRD_PARTY_NOTICES.md",
)
PORTABLE_FILES = (
    (ROOT / "CN2YT-Quick-Start-Windows.md", "CN2YT-Quick-Start-Windows.md"),
    (ROOT / "THIRD_PARTY_NOTICES.md", "THIRD_PARTY_NOTICES.md"),
    (ROOT / "README.md", "README.md"),
    (ROOT / "config" / "config.example.yaml", "config/config.example.yaml"),
    (ROOT / "assets" / "watermark.png", "assets/watermark.png"),
    (ROOT / ".env.example", ".env.example"),
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(command: list[str], *, cwd: Path | None = None, timeout: int | None = None) -> None:
    print("+ " + " ".join(command), flush=True)
    subprocess.run(command, cwd=str(cwd or ROOT), timeout=timeout, check=True)


def build() -> None:
    if os.name != "nt":
        raise SystemExit("Windows PyInstaller build must run on Windows.")
    spec = ROOT / "CN2YT.spec"
    if not spec.is_file():
        raise SystemExit(f"Missing spec file: {spec}")
    DIST.mkdir(parents=True, exist_ok=True)
    for target in (EXE, PORTABLE_ZIP, CHECKSUMS, SMOKE_REPORT):
        if target.exists():
            target.unlink()
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(DIST),
            "--workpath",
            str(BUILD),
            str(spec),
        ],
        timeout=1800,
    )
    if not EXE.is_file() or EXE.stat().st_size <= 0:
        raise SystemExit("PyInstaller did not produce dist/CN2YT.exe")
    print(f"Built: {EXE} ({EXE.stat().st_size} bytes)", flush=True)


def smoke_test() -> dict:
    if not EXE.is_file():
        raise SystemExit("CN2YT.exe is missing before smoke test.")
    smoke_dir = Path(tempfile.mkdtemp(prefix="cn2yt_packaged_smoke_"))
    report_path = DIST / "CN2YT-smoke-report.json"
    try:
        print("Running packaged smoke test...", flush=True)
        proc = subprocess.run(
            [
                str(EXE),
                "--smoke-test",
                "--data-dir",
                str(smoke_dir),
                "--smoke-report",
                str(report_path),
            ],
            cwd=str(ROOT),
            timeout=300,
            check=False,
        )
        if proc.returncode != 0:
            if report_path.is_file():
                print(report_path.read_text(encoding="utf-8", errors="replace"), flush=True)
            raise SystemExit(f"Packaged smoke test failed with exit code {proc.returncode}")
        if not report_path.is_file():
            raise SystemExit("Packaged smoke test did not write a report.")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if not report.get("ok"):
            print(report_path.read_text(encoding="utf-8", errors="replace"), flush=True)
            raise SystemExit("Packaged smoke test report is not OK.")
        if not report.get("frozen"):
            raise SystemExit("Packaged smoke test did not run in frozen mode.")
        print(
            "Packaged smoke OK: "
            + ", ".join(sorted(report.get("checks", {}).keys())),
            flush=True,
        )
        return report
    finally:
        shutil.rmtree(smoke_dir, ignore_errors=True)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(url: str, *, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def launch_test() -> None:
    if not EXE.is_file():
        raise SystemExit("CN2YT.exe is missing before normal-launch test.")
    data_dir = Path(tempfile.mkdtemp(prefix="cn2yt_packaged_launch_"))
    log_dir = Path(tempfile.mkdtemp(prefix="cn2yt_packaged_launch_log_"))
    log_path = log_dir / "launch.log"
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    handle = log_path.open("w", encoding="utf-8")
    proc: subprocess.Popen | None = None
    try:
        print("Running packaged normal-launch test...", flush=True)
        proc = subprocess.Popen(
            [str(EXE), "--no-browser", "--port", str(port), "--data-dir", str(data_dir)],
            cwd=str(ROOT),
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 90
        info: dict | None = None
        while time.time() < deadline:
            if proc.poll() is not None:
                raise SystemExit(f"CN2YT.exe exited early with code {proc.returncode}")
            try:
                info = _http_json(url + "/api/app/info")
                break
            except Exception:
                time.sleep(0.25)
        if info is None:
            raise SystemExit("CN2YT.exe dashboard did not become ready within 90s.")
        with urllib.request.urlopen(url + "/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
        for token in ('id="watermarkBtn"', 'id="shutdownBtn"', 'id="dataFolderBtn"'):
            if token not in html:
                raise SystemExit(f"Normal launch dashboard missing token: {token}")
        with urllib.request.urlopen(url + "/api/watermark/asset/watermark.png", timeout=5) as resp:
            asset = resp.read()
        if not asset.startswith(b"\x89PNG\r\n\x1a\n"):
            raise SystemExit("Normal launch asset check failed.")
        wm_state = _http_json(url + "/api/watermark")
        if not wm_state.get("enabled"):
            raise SystemExit("Normal launch watermark is not enabled.")
        shutdown = _http_json(url + "/api/app/shutdown", method="POST", payload={})
        if not shutdown.get("ok"):
            raise SystemExit("Normal launch shutdown request failed.")
        rc = proc.wait(timeout=30)
        if rc != 0:
            raise SystemExit(f"CN2YT.exe normal shutdown returned {rc}")
        print(
            f"Normal launch OK: version={info.get('version')} frozen={info.get('frozen')} "
            f"position={wm_state.get('position')} exit={rc}",
            flush=True,
        )
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        handle.close()
        shutil.rmtree(data_dir, ignore_errors=True)
        shutil.rmtree(log_dir, ignore_errors=True)


def package_portable() -> None:
    sources = [(EXE, "CN2YT.exe"), *PORTABLE_FILES]
    for source, _ in sources:
        if not source.is_file():
            raise SystemExit(f"Missing portable input: {source}")
    with zipfile.ZipFile(PORTABLE_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for source, arcname in sources:
            zf.write(source, arcname)
    if not PORTABLE_ZIP.is_file() or PORTABLE_ZIP.stat().st_size <= 0:
        raise SystemExit("Portable ZIP was not created.")
    print(f"Portable ZIP: {PORTABLE_ZIP} ({PORTABLE_ZIP.stat().st_size} bytes)", flush=True)


def write_checksums() -> None:
    entries = [
        ("CN2YT.exe", EXE),
        ("CN2YT-Windows-x64-Portable.zip", PORTABLE_ZIP),
        ("CN2YT-Quick-Start-Windows.md", ROOT / "CN2YT-Quick-Start-Windows.md"),
        ("THIRD_PARTY_NOTICES.md", ROOT / "THIRD_PARTY_NOTICES.md"),
    ]
    lines = []
    for name, path in entries:
        if not path.is_file():
            raise SystemExit(f"Missing checksum input: {path}")
        lines.append(f"{sha256(path)}  {name}")
    CHECKSUMS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    verify_checksums()
    print(CHECKSUMS.read_text(encoding="utf-8"), end="", flush=True)


def verify_checksums() -> None:
    expected = {}
    for line in CHECKSUMS.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, name = line.split("  ", 1)
        expected[name] = digest
    required = {
        "CN2YT.exe": EXE,
        "CN2YT-Windows-x64-Portable.zip": PORTABLE_ZIP,
        "CN2YT-Quick-Start-Windows.md": ROOT / "CN2YT-Quick-Start-Windows.md",
        "THIRD_PARTY_NOTICES.md": ROOT / "THIRD_PARTY_NOTICES.md",
    }
    for name, path in required.items():
        actual = sha256(path)
        if expected.get(name) != actual:
            raise SystemExit(f"Checksum mismatch for {name}")
        print(f"Checksum OK: {name} {actual}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build CN2YT Windows exe, smoke test, and portable release archive.")
    parser.add_argument("--skip-build", action="store_true", help="Reuse existing dist/CN2YT.exe.")
    parser.add_argument("--skip-smoke", action="store_true", help="Skip packaged smoke test (not for releases).")
    args = parser.parse_args()
    if not args.skip_build:
        build()
    if not args.skip_smoke:
        smoke_test()
        launch_test()
    package_portable()
    write_checksums()
    print("WINDOWS_BUILD_OK", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
