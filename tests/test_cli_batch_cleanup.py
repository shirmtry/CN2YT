from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from cn2yt import cli
from cn2yt.batch import BatchReport
from cn2yt.config import Config
from cn2yt.crawl import CrawlResult
from cn2yt.models import Candidate
from cn2yt.state import StateDB


@pytest.fixture(autouse=True)
def quiet_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "setup_logging", lambda *a, **k: logging.getLogger("test"))


def write_config(tmp_path: Path, *, dry_run: bool = True) -> Path:
    raw = {
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "discovery": {"keywords": ["x"]},
        "youtube": {
            "enabled": True,
            "dry_run": dry_run,
            "client_secret_file": str(tmp_path / "client.json"),
            "token_file": str(tmp_path / "token.json"),
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "cleanup": {
            "enabled": True,
            "mode": "after_success",
            "keep_final_in": str(tmp_path / "final"),
        },
    }
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


class FakeBatchPipeline:
    instances: list["FakeBatchPipeline"] = []

    def __init__(self, config: Config, logger: logging.Logger, dry_run: bool | None = None) -> None:
        self.config = config
        self.dry_run = dry_run
        self.closed = False
        self.kwargs = None
        FakeBatchPipeline.instances.append(self)

    def run_batch(self, urls_file, source, **kwargs) -> BatchReport:
        self.kwargs = (urls_file, source, kwargs)
        report = BatchReport(
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:01:00Z",
            source=source or "auto",
            urls_file=str(urls_file),
            total=3,
            processed=3,
            uploaded=1,
            blocked_license=1,
            blocked_other=0,
            failed=1,
            skipped=0,
            cleanup_freed_bytes=2048,
            cleanup_videos=2,
        )
        report.report_path = str(Path(urls_file).parent / "report.json")
        return report

    def close(self) -> None:
        self.closed = True


def test_cli_batch_summary(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = write_config(tmp_path)
    urls = tmp_path / "urls.txt"
    urls.write_text("https://www.douyin.com/video/123\n", encoding="utf-8")
    FakeBatchPipeline.instances.clear()
    monkeypatch.setattr(cli, "Pipeline", FakeBatchPipeline)

    rc = cli.main(
        [
            "--config",
            str(config_path),
            "batch",
            "--source",
            "douyin",
            "--urls-file",
            str(urls),
            "--dry-run",
        ]
    )

    output = capsys.readouterr().out
    assert rc == 1  # report.failed == 1
    assert "processed:       3" in output
    assert "uploaded:        1" in output
    assert "blocked_license: 1" in output
    assert "failed:          1" in output
    assert "report:" in output
    pipeline = FakeBatchPipeline.instances[0]
    assert pipeline.dry_run is True
    assert pipeline.closed is True
    assert pipeline.kwargs[1] == "douyin"


def test_cli_batch_live_requires_config_false(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = write_config(tmp_path, dry_run=True)
    urls = tmp_path / "urls.txt"
    urls.write_text("https://www.douyin.com/video/123\n", encoding="utf-8")
    FakeBatchPipeline.instances.clear()
    monkeypatch.setattr(cli, "Pipeline", FakeBatchPipeline)

    rc = cli.main(
        [
            "--config",
            str(config_path),
            "batch",
            "--source",
            "douyin",
            "--urls-file",
            str(urls),
            "--live",
        ]
    )
    assert rc == 2
    assert "youtube.dry_run=false" in capsys.readouterr().out
    assert FakeBatchPipeline.instances == []


def test_cli_batch_approve_with_yes(tmp_path: Path, capsys) -> None:
    config_path = write_config(tmp_path)
    config = Config.load(config_path)
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(platform="douyin", video_id="123", url="https://www.douyin.com/video/123")
        )
    rc = cli.main(
        [
            "--config",
            str(config_path),
            "batch-approve",
            "--source",
            "douyin",
            "--video-ids",
            "123,missing",
            "--yes",
        ]
    )
    assert rc == 0
    with StateDB(config.state.db_path) as state:
        row = state.get("douyin:123")
        assert row is not None
        assert row["license_override"] is True
    output = capsys.readouterr().out
    assert "approved: 1" in output
    assert "khong tim thay: 1" in output


def test_cli_cleanup_dry_run_does_not_delete(tmp_path: Path, capsys) -> None:
    config_path = write_config(tmp_path)
    config = Config.load(config_path)
    work = config.app.workdir / "douyin" / "123"
    work.mkdir(parents=True)
    (work / "edited.mp4").write_bytes(b"edited")
    (work / "raw.mp4").write_bytes(b"raw")
    (work / "raw.info.json").write_text("{}", encoding="utf-8")
    with StateDB(config.state.db_path) as state:
        state.add_candidate(
            Candidate(platform="douyin", video_id="123", url="https://www.douyin.com/video/123")
        )
        state.update(
            "douyin:123",
            edited_path=str(work / "edited.mp4"),
            meta={"localization": {"title": "T", "description": "D", "tags": [], "hashtags": []}},
        )

    rc = cli.main(["--config", str(config_path), "cleanup", "--dry-run"])
    assert rc == 0
    assert work.is_dir()
    assert (work / "raw.mp4").is_file()
    assert not (tmp_path / "final").exists()
    output = capsys.readouterr().out
    assert "Cleanup (dry-run)" in output
    assert "se xoa" in output


def test_cli_crawl_warning_when_provider_missing(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = write_config(tmp_path)
    monkeypatch.setattr(
        cli,
        "crawl_douyin",
        lambda kind, url: CrawlResult(
            source="douyin",
            kind=kind,
            input_url=url,
            warning="Khong tim thay DouyinSolver/avd",
        ),
    )
    rc = cli.main(
        [
            "--config",
            str(config_path),
            "crawl",
            "--source",
            "douyin",
            "--user",
            "https://www.douyin.com/user/abc",
        ]
    )
    assert rc == 1
    output = capsys.readouterr().out
    assert "CANH BAO" in output
    assert "Khong tu dong chay pipeline" in output
    reports = list((tmp_path / "crawl").glob("*.json"))
    assert len(reports) == 1



def test_cli_batch_approve_all_waiting_requires_confirm_rights(tmp_path: Path, capsys) -> None:
    config_path = write_config(tmp_path)
    config = Config.load(config_path)
    with StateDB(config.state.db_path) as state:
        for vid in ("7000000000000000001", "7000000000000000002"):
            state.add_candidate(Candidate(platform="douyin", video_id=vid, url=f"https://www.douyin.com/video/{vid}"))
            state.block(f"douyin:{vid}", "blocked_license", "no license", category="license")
        state.add_candidate(Candidate(platform="youtube", video_id="abc", url="https://www.youtube.com/watch?v=abc"))
        state.block("youtube:abc", "blocked_license", "no license", category="license")
    rc = cli.main(["--config", str(config_path), "batch-approve", "--source", "douyin", "--all-waiting", "--yes"])
    assert rc == 2
    out = capsys.readouterr().out
    assert "confirm-rights" in out
    with StateDB(config.state.db_path) as state:
        assert state.get("douyin:7000000000000000001")["status"] == "blocked_license"
    rc = cli.main(["--config", str(config_path), "batch-approve", "--source", "douyin", "--all-waiting", "--confirm-rights", "--yes"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "CANH BAO PHAP LY" in out
    with StateDB(config.state.db_path) as state:
        for vid in ("7000000000000000001", "7000000000000000002"):
            row = state.get(f"douyin:{vid}")
            assert row["status"] == "discovered"
            assert row["license_override"] == 1
        assert state.get("youtube:abc")["status"] == "blocked_license"
        audit = state._conn.execute(
            "SELECT detail FROM audit WHERE video_key=? AND action='license_approved' ORDER BY id DESC LIMIT 1",
            ("douyin:7000000000000000001",),
        ).fetchone()
        assert "user requested completion; rights confirmed by user" in audit[0]


def test_cli_batch_approve_ids_mode(tmp_path: Path, capsys) -> None:
    config_path = write_config(tmp_path)
    config = Config.load(config_path)
    with StateDB(config.state.db_path) as state:
        state.add_candidate(Candidate(platform="douyin", video_id="7000000000000000003", url="https://www.douyin.com/video/7000000000000000003"))
        state.block("douyin:7000000000000000003", "blocked_license", "no license", category="license")
    rc = cli.main(["--config", str(config_path), "batch-approve", "--source", "douyin", "--ids", "7000000000000000003", "--confirm-rights", "--yes"])
    assert rc == 0
    with StateDB(config.state.db_path) as state:
        assert state.get("douyin:7000000000000000003")["license_override"] == 1
