from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from cn2yt.config import PROJECT_ROOT, Config
from cn2yt.dashboard import create_app
from cn2yt.runtime_paths import app_data_root, initialize_runtime_data, project_root, resource_path


def test_initialize_runtime_data_copies_defaults_without_overwriting(tmp_path: Path) -> None:
    target = tmp_path / "CN2YT"
    summary = initialize_runtime_data(target)
    assert Path(summary["root"]) == target.resolve()
    for rel in (
        "config/config.yaml",
        "assets/watermark.png",
        ".env",
        ".env.example",
        "data/work",
        "data/library",
        "data/logs",
        "data/final",
        "secrets",
    ):
        assert (target / rel).exists(), rel
    assert (target / "config/config.yaml").read_bytes() == resource_path(
        "config", "config.example.yaml"
    ).read_bytes()
    assert (target / "assets/watermark.png").read_bytes() == resource_path(
        "assets", "watermark.png"
    ).read_bytes()

    (target / "config/config.yaml").write_text("custom: true\n", encoding="utf-8")
    (target / "assets/watermark.png").write_bytes(b"custom-logo")
    second = initialize_runtime_data(target)
    assert (target / "config/config.yaml").read_text(encoding="utf-8") == "custom: true\n"
    assert (target / "assets/watermark.png").read_bytes() == b"custom-logo"
    assert second["copied"] == []
    assert second["created_dirs"] == []


def test_runtime_paths_env_override(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "data-home"
    monkeypatch.setenv("CN2YT_HOME", str(target))
    assert app_data_root() == target.resolve()
    assert project_root() == target.resolve()
    assert resource_path("cn2yt", "dashboard_assets").is_dir()


def test_launcher_check_in_isolated_data_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "appdata"
    report_path = tmp_path / "check.json"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env.pop("CN2YT_HOME", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "cn2yt.launcher",
            "--check",
            "--data-dir",
            str(data_dir),
            "--smoke-report",
            str(report_path),
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert report["frozen"] is False
    assert report["tools"]["ok"] is True
    assert report["modules"]["ocr"]["ok"] is True
    assert report["modules"]["tts"]["ok"] is True
    assert report["modules"]["yt_dlp"]["ok"] is True
    assert report["watermark"]["exists"] is True
    assert Path(report["config_path"]) == data_dir.resolve() / "config" / "config.yaml"
    assert (data_dir / "assets" / "watermark.png").is_file()


def test_dashboard_app_info_shutdown_and_data_folder_callbacks(tmp_path: Path) -> None:
    raw = {
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "discovery": {"keywords": ["x"]},
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
    }
    config = Config.from_dict(raw)
    shutdown_calls: list[str] = []
    folder_calls: list[Path] = []
    app = create_app(
        config,
        logging.getLogger("test"),
        on_shutdown=lambda: shutdown_calls.append("shutdown"),
        on_open_data_folder=lambda path: folder_calls.append(path),
    )
    client = TestClient(app)
    info = client.get("/api/app/info")
    assert info.status_code == 200
    info_payload = info.json()
    assert info_payload["frozen"] is False
    assert Path(info_payload["config_path"]) == config.path
    assert Path(info_payload["workdir"]) == config.app.workdir

    opened = client.post("/api/app/open-data-folder")
    assert opened.status_code == 200
    assert opened.json()["ok"] is True
    assert folder_calls == [Path(PROJECT_ROOT)]

    stopped = client.post("/api/app/shutdown")
    assert stopped.status_code == 200
    assert stopped.json()["ok"] is True
    assert shutdown_calls == ["shutdown"]

    page = client.get("/").text
    for token in (
        'id="dataFolderBtn"',
        'id="shutdownBtn"',
        "openDataFolder",
        "shutdownApp",
        "/api/app/open-data-folder",
        "/api/app/shutdown",
    ):
        assert token in page, token

    plain = TestClient(create_app(config, logging.getLogger("test")))
    assert plain.post("/api/app/shutdown").status_code == 400


def test_windows_release_packaging_files_and_workflow() -> None:
    for rel in (
        "CN2YT.spec",
        "cn2yt_launcher.py",
        "scripts/build_windows.py",
        "requirements-build.txt",
        ".github/workflows/windows-release.yml",
        ".github/release-notes-template.md",
        "CN2YT-Quick-Start-Windows.md",
        "THIRD_PARTY_NOTICES.md",
    ):
        assert (PROJECT_ROOT / rel).is_file(), rel
    spec = (PROJECT_ROOT / "CN2YT.spec").read_text(encoding="utf-8")
    assert "cn2yt/dashboard_assets" in spec
    assert "assets" in spec and "watermark.png" in spec
    assert 'name="CN2YT"' in spec
    workflow = (PROJECT_ROOT / ".github/workflows/windows-release.yml").read_text(encoding="utf-8")
    assert "windows-latest" in workflow
    assert "requirements-build.txt" in workflow
    assert "scripts/build_windows.py" in workflow
    assert "pytest" in workflow
    assert "pyflakes" in workflow
    assert "CN2YT-Windows-x64-Portable.zip" in workflow
    assert "SHA256SUMS.txt" in workflow
    assert "contents: write" in workflow
    quick_start = (PROJECT_ROOT / "CN2YT-Quick-Start-Windows.md").read_text(encoding="utf-8")
    assert "FFmpeg" in quick_start and "Watermark" in quick_start
    notes = (PROJECT_ROOT / ".github/release-notes-template.md").read_text(encoding="utf-8")
    assert "FFmpeg" in notes and "Watermark" in notes and "SHA256SUMS.txt" in notes
