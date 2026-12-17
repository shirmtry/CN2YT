from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from . import __version__
from .batch import SOURCE_CHOICES, BatchFileError, parse_urls_file
from .cleanup import cleanup_batch, cleanup_video, work_dir_for
from .config import (
    DEFAULT_CONFIG_PATH,
    EXAMPLE_CONFIG_PATH,
    PROJECT_ROOT,
    Config,
    ConfigError,
)
from .crawl import crawl_douyin, write_crawl_report
from .discovery import discover_all
from .dubbing import dub_video, make_provider, probe_duration_ms, synthesize_segment
from .dashboard import run_dashboard
from .gender_detection import detect_gender
from .discovery.youtube import probe_url
from .doctor import run_doctor
from .editor import Editor
from .link_parser import parse_video_ids
from .localizer import Localizer
from .logging_setup import setup_logging
from .orchestrator import Pipeline
from .runtime_paths import resource_path
from .scheduler import Scheduler
from .state import StateDB, iso
from .subtitles import (
    SubtitleSegment,
    SubtitleTranslation,
    _video_size,
    build_ass_file,
    build_srt_file,
    extract_hardsub_segments,
    find_source_srt,
    mask_original_subtitle_and_burn,
    load_segments_file,
    parse_srt_file,
    translate_segments,
    write_segments_json,
)
from .utils import detect_platform, truncate


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS, help="Duong dan config YAML.")
    common.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS, help="Log DEBUG.")

    parser = argparse.ArgumentParser(
        prog="cn2yt",
        description="Pipeline tu dong thu thap video Trung Quoc -> xu ly FFmpeg -> dang YouTube.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"cn2yt {__version__}")
    sub = parser.add_subparsers(dest="command")

    init = sub.add_parser("init", parents=[common], help="Tao config/config.yaml tu file mau.")
    init.add_argument("--force", action="store_true", help="Ghi de config da ton tai.")

    parse_input = sub.add_parser(
        "parse-input",
        parents=[common],
        help="Parse text/URL/ID bang khoan dung thanh JSON danh sach video.",
    )
    parse_source = parse_input.add_mutually_exclusive_group(required=True)
    parse_source.add_argument("--text", default=None, help="Text tho can parse.")
    parse_source.add_argument("--file", default=None, help="File text can doc va parse.")
    parse_input.add_argument("--platform", default="douyin", help="Platform mac dinh (douyin).")

    rerun_subtitles = sub.add_parser(
        "rerun-subtitles",
        parents=[common],
        help="OCR + soft mask + audio rerun cho video trong data/final.",
    )
    rerun_target = rerun_subtitles.add_mutually_exclusive_group(required=True)
    rerun_target.add_argument(
        "--video-id",
        action="append",
        default=None,
        help="Video ID (co the lap lai nhieu lan).",
    )
    rerun_target.add_argument(
        "--stt",
        action="append",
        default=None,
        help="STT hoac khoang STT, vd: 8 hoac 5-11 hoac 5,6,7.",
    )
    rerun_subtitles.add_argument(
        "--work-root",
        default=None,
        help="Thu muc work rieng cho raw/edit cua rerun (mac dinh data/work/rerun).",
    )
    rerun_subtitles.add_argument(
        "--expected-text",
        default=None,
        help="Chuoi phu de bat buoc phai co trong OCR (dung voi --video-id).",
    )

    run = sub.add_parser("run", parents=[common], help="Chay pipeline mot lan hoac daemon.")
    run.add_argument("--once", action="store_true", help="Chay mot lan (mac dinh).")
    run.add_argument("--daemon", action="store_true", help="Chay lien tuc theo scheduler.")
    run.add_argument("--limit", type=int, default=None, help="So video xu ly toi da.")
    run.add_argument("--no-discover", action="store_true", help="Khong tim video moi, chi xu ly hang doi.")
    run.add_argument(
        "--source",
        choices=list(SOURCE_CHOICES),
        default=None,
        help="Nguon cho --url.",
    )
    run.add_argument("--url", default=None, help="Chay pipeline cho mot URL cu the (mac dinh dry-run).")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Ep che do thu nghiem (khong goi YouTube API).")
    mode.add_argument("--live", action="store_true", help="Dang that; chi dung duoc khi youtube.dry_run=false.")

    batch = sub.add_parser("batch", parents=[common], help="Chay pipeline cho danh sach URL.")
    batch.add_argument("--source", choices=list(SOURCE_CHOICES), default=None, help="Nguon (mac dinh: tu nhan dien).")
    batch.add_argument("--urls-file", required=True, help="File .txt (moi dong 1 URL) hoac .json.")
    batch.add_argument("--skip-failed", action="store_true", help="Khong thu lai video failed.")
    batch.add_argument("--concurrency", type=int, default=1, help="So worker (mac dinh 1; hien chay tuan tu).")
    error_mode = batch.add_mutually_exclusive_group()
    error_mode.add_argument(
        "--continue-on-error",
        dest="continue_on_error",
        action="store_true",
        default=True,
        help="Tiep tuc khi mot video loi (mac dinh).",
    )
    error_mode.add_argument(
        "--stop-on-error",
        dest="continue_on_error",
        action="store_false",
        help="Dung batch ngay khi gap loi.",
    )
    batch_mode = batch.add_mutually_exclusive_group()
    batch_mode.add_argument("--dry-run", action="store_true", help="Ep dry-run.")
    batch_mode.add_argument("--live", action="store_true", help="Dang that; can youtube.dry_run=false.")

    batch_approve = sub.add_parser(
        "batch-approve",
        parents=[common],
        help="Phe duyet giay phep hang loat (chi sau khi tu xac minh quyen).",
    )
    batch_approve.add_argument("--source", choices=list(SOURCE_CHOICES), default=None)
    batch_approve.add_argument("--urls-file", default=None)
    batch_approve.add_argument("--video-ids", default=None, help="Danh sach id, cach nhau boi dau phay.")
    batch_approve.add_argument("--ids", default=None, help="Danh sach video ID (tach boi dau phay), yeu cau --confirm-rights.")
    batch_approve.add_argument("--all-waiting", action="store_true", help="Approve tat ca video blocked_license cua --source.")
    batch_approve.add_argument("--confirm-rights", action="store_true", help="Xac nhan ban da tu xac minh quyen su dung/tai ban.")
    batch_approve.add_argument("--yes", action="store_true", help="Bo qua prompt xac nhan.")

    cleanup = sub.add_parser("cleanup", parents=[common], help="Don dep file trung gian theo cleanup policy.")
    cleanup.add_argument("--source", choices=list(SOURCE_CHOICES), default=None)
    cleanup.add_argument("--video-id", default=None)
    cleanup.add_argument("--dry-run", action="store_true", help="Chi liet ke, khong xoa.")
    cleanup.add_argument("--retention-days", type=int, default=None)
    cleanup.add_argument("--batch-report", default=None, help="Cleanup theo file batch report JSON.")

    crawl = sub.add_parser("crawl", parents=[common], help="Liet ke video Douyin user/collection (khong chay pipeline).")
    crawl.add_argument("--source", choices=["douyin"], default="douyin")
    target = crawl.add_mutually_exclusive_group(required=True)
    target.add_argument("--user", default=None)
    target.add_argument("--collection", default=None)
    crawl.add_argument("--json", action="store_true")

    localize_test = sub.add_parser(
        "localize-test",
        parents=[common],
        help="Dich thu mot doan text qua provider localize.",
    )
    localize_test.add_argument("--text", required=True)
    localize_test.add_argument("--target", default=None)
    localize_test.add_argument("--json", action="store_true")

    subtitle_extract = sub.add_parser(
        "subtitle-extract",
        parents=[common],
        help="OCR hardsub trong video va in segment.",
    )
    subtitle_extract.add_argument("--video", required=True)
    subtitle_extract.add_argument("--json", action="store_true")

    subtitle_translate = sub.add_parser(
        "subtitle-translate",
        parents=[common],
        help="OCR/parse phu de va dich, luu subs.zh.srt/subs.<lang>.srt.",
    )
    subtitle_translate.add_argument("--video", required=True)
    subtitle_translate.add_argument("--target", default=None)

    subtitle_burn = sub.add_parser(
        "subtitle-burn",
        parents=[common],
        help="OCR + dich + che phu de goc + burn phu de dich.",
    )
    subtitle_burn.add_argument("--video-in", required=True)
    subtitle_burn.add_argument("--video-out", required=True)
    subtitle_burn.add_argument("--target", default=None)
    subtitle_burn.add_argument("--srt", default=None, help="Dung SRT nguon co san thay vi OCR.")
    subtitle_burn.add_argument(
        "--translated-srt", default=None, help="Dung SRT da dich san, bo qua goi dich."
    )

    dub_test = sub.add_parser(
        "dub-test", parents=[common], help="Sinh thu TTS cho mot cau tieng Viet."
    )
    dub_test.add_argument("--text", required=True)
    dub_test.add_argument("--out", required=True)
    dub_test.add_argument("--voice", default=None)
    dub_test.add_argument("--auto-gender", action="store_true")
    dub_test.add_argument("--audio", default=None, help="Audio de detect gender khi --auto-gender.")

    gender_test = sub.add_parser(
        "gender-test", parents=[common], help="Detect gioi tinh giong tu audio/video."
    )
    gender_test.add_argument("--audio", required=True)

    dashboard = sub.add_parser(
        "dashboard", parents=[common], help="Chay dashboard localhost."
    )
    dashboard.add_argument("--port", type=int, default=None)
    dashboard.add_argument("--no-browser", action="store_true")

    dub_video_parser = sub.add_parser(
        "dub-video", parents=[common], help="Long tieng video tu segments.json/SRT."
    )
    dub_video_parser.add_argument("--video-in", required=True)
    dub_video_parser.add_argument("--segments", required=True)
    dub_video_parser.add_argument("--out", required=True)
    dub_video_parser.add_argument("--voice", default=None)
    dub_video_parser.add_argument(
        "--audio-mode", choices=["duck", "replace", "demucs"], default=None
    )

    discover = sub.add_parser("discover", parents=[common], help="Chi tim video, khong tai.")
    discover.add_argument("--json", action="store_true")
    discover.add_argument("--store", action="store_true", help="Luu ket qua vao State DB.")
    discover.add_argument("--limit", type=int, default=None, help="Gioi han so ket qua in ra.")

    retry = sub.add_parser("retry", parents=[common], help="Dua video failed ve hang doi va chay lai.")
    retry.add_argument("--limit", type=int, default=20)

    status = sub.add_parser("status", parents=[common], help="Thong ke trang thai State DB.")
    status.add_argument("--json", action="store_true")
    status.add_argument("--recent", type=int, default=10)

    listing = sub.add_parser("list", parents=[common], help="Liet ke video theo trang thai.")
    listing.add_argument("--status", default=None)
    listing.add_argument("--limit", type=int, default=30)
    listing.add_argument("--json", action="store_true")

    approve = sub.add_parser("approve", parents=[common], help="Phe duyet thu cong giay phep cho 1 video.")
    approve.add_argument("key")

    reset = sub.add_parser("reset", parents=[common], help="Reset trang thai 1 video.")
    reset.add_argument("key")
    reset.add_argument("--status", default="discovered")

    probe = sub.add_parser(
        "probe",
        parents=[common],
        help="Probe URL YouTube/Bilibili hoac xem thong tin media bang ffprobe.",
    )
    probe.add_argument("path", help="URL http(s) hoac duong dan file media.")
    probe.add_argument("--json", action="store_true", help="In ket qua probe URL duoi dang JSON.")

    sub.add_parser("auth", parents=[common], help="Xac thuc OAuth YouTube (mo trinh duyet).")
    sub.add_parser("doctor", parents=[common], help="Kiem tra moi truong va cau hinh.")

    sub.add_parser("version", parents=[common], help="In phien ban.")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "help"
    if command in ("help", None):
        parser.print_help()
        return 0
    if command == "version":
        print(f"cn2yt {__version__}")
        return 0
    if command == "init":
        return _cmd_init(args)
    if command == "parse-input":
        return _cmd_parse_input(args)

    config_path = getattr(args, "config", None)
    try:
        config = Config.load(config_path)
    except ConfigError as exc:
        print(f"Loi cau hinh: {exc}")
        return 2

    verbose = bool(getattr(args, "verbose", False))
    logger = setup_logging("DEBUG" if verbose else config.app.log_level, config.app.log_dir)

    try:
        if command == "doctor":
            return run_doctor(config)
        if command == "discover":
            return _cmd_discover(config, logger, args)
        if command == "run":
            return _cmd_run(config, logger, args)
        if command == "batch":
            return _cmd_batch(config, logger, args)
        if command == "batch-approve":
            return _cmd_batch_approve(config, args)
        if command == "cleanup":
            return _cmd_cleanup(config, logger, args)
        if command == "crawl":
            return _cmd_crawl(config, logger, args)
        if command == "localize-test":
            return _cmd_localize_test(config, logger, args)
        if command == "subtitle-extract":
            return _cmd_subtitle_extract(config, logger, args)
        if command == "subtitle-translate":
            return _cmd_subtitle_translate(config, logger, args)
        if command == "subtitle-burn":
            return _cmd_subtitle_burn(config, logger, args)
        if command == "rerun-subtitles":
            return _cmd_rerun_subtitles(config, logger, args)
        if command == "dub-test":
            return _cmd_dub_test(config, logger, args)
        if command == "dub-video":
            return _cmd_dub_video(config, logger, args)
        if command == "gender-test":
            return _cmd_gender_test(config, logger, args)
        if command == "dashboard":
            run_dashboard(
                config,
                logger,
                port=args.port,
                open_browser=not args.no_browser,
            )
            return 0
        if command == "retry":
            return _cmd_retry(config, logger, args)
        if command == "status":
            return _cmd_status(config, args)
        if command == "list":
            return _cmd_list(config, args)
        if command == "approve":
            return _cmd_approve(config, args.key)
        if command == "reset":
            return _cmd_reset(config, args.key, args.status)
        if command == "probe":
            return _cmd_probe(config, logger, args.path, args.json)
        if command == "auth":
            return _cmd_auth(config, logger)
    except KeyboardInterrupt:
        print("\nDa dung.")
        return 130
    except Exception as exc:
        logger.error("Loi khong mong doi: %s", exc, exc_info=verbose)
        print(f"Loi: {exc}")
        return 1
    parser.print_help()
    return 0


def _cmd_parse_input(args: argparse.Namespace) -> int:
    from .utils import read_text_file

    if args.file:
        path = Path(args.file)
        if not path.is_file():
            print(f"Loi: khong tim thay file: {path}")
            return 2
        text = read_text_file(path)
    else:
        text = str(args.text or "")
    result = parse_video_ids(text, default_platform=str(args.platform or "douyin"))
    print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
    return 0 if result.entries else 1


def _cmd_rerun_subtitles(config: Config, logger: Any, args: argparse.Namespace) -> int:
    from .rerun import rerun_many, rerun_video_subtitles

    work_root = Path(args.work_root) if getattr(args, "work_root", None) else None
    results: list[dict[str, Any]] = []
    if getattr(args, "stt", None):
        results = rerun_many(config, logger, list(args.stt), work_root=work_root)
    else:
        for video_id in getattr(args, "video_id", None) or []:
            try:
                results.append(
                    rerun_video_subtitles(
                        config,
                        logger,
                        video_id,
                        work_root=work_root,
                        expected_text=getattr(args, "expected_text", None),
                    )
                )
            except Exception as exc:
                logger.error("Rerun video %s that bai: %s", video_id, exc)
                results.append(
                    {"ok": False, "video_id": video_id, "error": str(exc)[:500]}
                )
    print(
        json.dumps(
            {"ok": bool(results) and all(r.get("ok") for r in results), "results": results},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if results and all(r.get("ok") for r in results) else 1


def _cmd_init(args: argparse.Namespace) -> int:
    destination = DEFAULT_CONFIG_PATH
    if destination.exists() and not args.force:
        print(f"Config da ton tai: {destination} (dung --force de ghi de).")
    else:
        if not EXAMPLE_CONFIG_PATH.is_file():
            print(f"Khong tim thay file mau: {EXAMPLE_CONFIG_PATH}")
            return 1
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(EXAMPLE_CONFIG_PATH, destination)
        print(f"Da tao config: {destination}")

    env_example = resource_path(".env.example")
    env_file = PROJECT_ROOT / ".env"
    if env_example.is_file() and not env_file.exists():
        shutil.copyfile(env_example, env_file)
        print(f"Da tao {env_file} (dien API key vao day).")

    for directory in (
        PROJECT_ROOT / "data" / "work",
        PROJECT_ROOT / "data" / "library",
        PROJECT_ROOT / "data" / "logs",
        PROJECT_ROOT / "secrets",
    ):
        directory.mkdir(parents=True, exist_ok=True)

    print("")
    print("Buoc tiep theo:")
    print("  1. Sua config/config.yaml (tu khoa, kenh, privacy, dry_run).")
    print("  2. Dat client_secret.json vao secrets/ va chay: python -m cn2yt auth")
    print("  3. Kiem tra moi truong: python -m cn2yt doctor")
    print("  4. Chay thu: python -m cn2yt run --once")
    return 0


def _force_dry_run(args: argparse.Namespace) -> bool | None:
    if getattr(args, "dry_run", False):
        return True
    if getattr(args, "live", False):
        return False
    return None


def _cmd_run(config: Config, logger: Any, args: argparse.Namespace) -> int:
    url = getattr(args, "url", None)
    source = getattr(args, "source", None)

    if source and not url:
        print(f"Loi: --source {source} can di kem --url <url>.")
        return 2
    if url and args.daemon:
        print("Loi: --url chi chay mot lan, khong dung voi --daemon.")
        return 2
    if args.live and config.youtube.dry_run:
        print("Loi: --live yeu cau youtube.dry_run=false trong config/config.yaml.")
        return 2

    if url:
        detected = detect_platform(url)
        inferred = source or detected
        if source and detected not in (source, "unknown"):
            print(f"Loi: URL nay duoc nhan dien la '{detected}', khong khop --source {source}.")
            return 2
        if inferred not in SOURCE_CHOICES:
            print("Loi: --url chi ho tro " + ", ".join(SOURCE_CHOICES) + ".")
            return 2
        if inferred == "youtube" and not config.youtube.enabled:
            print("Loi: youtube.enabled=false trong config.")
            return 2
        dry_run = True
        if args.live:
            dry_run = False
        elif args.dry_run:
            dry_run = True
        pipeline = Pipeline(config, logger, dry_run=dry_run)
        try:
            stats = pipeline.run_url(url, inferred)
            print(json.dumps(stats.as_dict(), ensure_ascii=False, indent=2))
            return 0 if stats.failed == 0 else 1
        finally:
            pipeline.close()

    pipeline = Pipeline(config, logger, dry_run=_force_dry_run(args))
    try:
        if args.daemon:
            scheduler = Scheduler(config, logger)
            scheduler.run_forever(lambda: pipeline.run_once(limit=args.limit, discover=not args.no_discover))
            return 0
        stats = pipeline.run_once(limit=args.limit, discover=not args.no_discover)
        print(json.dumps(stats.as_dict(), ensure_ascii=False, indent=2))
        return 0
    finally:
        pipeline.close()


def _cmd_batch(config: Config, logger: Any, args: argparse.Namespace) -> int:
    if args.live and config.youtube.dry_run:
        print("Loi: --live yeu cau youtube.dry_run=false trong config/config.yaml.")
        return 2
    if not Path(args.urls_file).is_file():
        print(f"Loi: khong tim thay urls file: {args.urls_file}")
        return 2
    pipeline = Pipeline(config, logger, dry_run=_force_dry_run(args))
    try:
        report = pipeline.run_batch(
            args.urls_file,
            args.source,
            continue_on_error=args.continue_on_error,
            stop_on_error=not args.continue_on_error,
            skip_failed=args.skip_failed,
            concurrency=args.concurrency,
        )
    except BatchFileError as exc:
        print(f"Loi file URL: {exc}")
        return 2
    finally:
        pipeline.close()

    print(f"processed:       {report.processed}")
    print(f"uploaded:        {report.uploaded}")
    if report.ready:
        print(f"ready (dry-run): {report.ready}")
    print(f"blocked_license: {report.blocked_license}")
    print(f"blocked_other:   {report.blocked_other}")
    print(f"failed:          {report.failed}")
    print(f"skipped:         {report.skipped}")
    if report.duplicates:
        print(f"duplicates:      {report.duplicates}")
    print(f"cleanup:         {report.cleanup_videos} video, {report.cleanup_freed_bytes / 1024 / 1024:.1f} MB")
    print(f"report:          {report.report_path}")
    return 0 if report.failed == 0 else 1


def _cmd_batch_approve(config: Config, args: argparse.Namespace) -> int:
    ids_arg = getattr(args, "ids", None)
    all_waiting = bool(getattr(args, "all_waiting", False))
    confirm_rights = bool(getattr(args, "confirm_rights", False))
    modes = [bool(args.urls_file), bool(args.video_ids), bool(ids_arg), all_waiting]
    if sum(modes) != 1:
        print("Loi: can dung mot trong --urls-file, --video-ids, --ids hoac --all-waiting.")
        return 2
    if (ids_arg or all_waiting) and not confirm_rights:
        print("Loi: che do --ids/--all-waiting bat buoc co --confirm-rights.")
        print("CANH BAO PHAP LY: chi approve khi ban so huu hoac co quyen tai ban hop phap cho tung video.")
        return 2
    keys: list[str] = []
    if args.urls_file:
        if not Path(args.urls_file).is_file():
            print(f"Loi: khong tim thay urls file: {args.urls_file}")
            return 2
        try:
            items, _ = parse_urls_file(Path(args.urls_file), args.source)
        except BatchFileError as exc:
            print(f"Loi file URL: {exc}")
            return 2
        keys = [f"{item.source}:{item.video_id}" for item in items]
    elif args.video_ids or ids_arg:
        if not args.source:
            print("Loi: --video-ids/--ids can di kem --source.")
            return 2
        raw_ids = ids_arg or args.video_ids
        ids = [value.strip() for value in str(raw_ids).split(",") if value.strip()]
        keys = [f"{args.source}:{video_id}" for video_id in ids]
    else:
        if not args.source:
            print("Loi: --all-waiting can di kem --source.")
            return 2
        with StateDB(config.state.db_path) as state:
            rows = state.all_videos()
        keys = [
            str(row["video_key"])
            for row in rows
            if row.get("platform") == args.source
            and row.get("status") == "blocked_license"
        ]
    if not keys:
        print("Khong co video nao de approve.")
        return 1

    legal_warning = (
        "CANH BAO PHAP LY: chi approve khi ban so huu hoac co quyen tai ban hop phap "
        "cho tung video; YouTube Reused Content co the tu choi kiem tien/go video. "
        "Approve nay chi bo qua license gate cua cn2yt, khong thay doi quyen cua ban."
    )
    print(legal_warning)
    logging.getLogger("cn2yt.license").warning(legal_warning)
    print(f"Se approve {len(keys)} video (license_override=1), note='user requested completion; rights confirmed by user', khong tai/khong upload.")
    if not args.yes:
        if not sys.stdin.isatty():
            print("Loi: che do khong tuong tac can them --yes.")
            return 2
        answer = input("Go 'YES' de tiep tuc: ").strip()
        if answer != "YES":
            print("Da huy.")
            return 1

    approved = 0
    missing = 0
    note = "user requested completion; rights confirmed by user"
    with StateDB(config.state.db_path) as state:
        for key in keys:
            if state.approve(key, note=note):
                approved += 1
            else:
                missing += 1
    print(f"approved: {approved}, khong tim thay: {missing}")
    print("Chay lai batch de xu ly cac video da approve.")
    return 0 if approved else 1

def _cmd_cleanup(config: Config, logger: Any, args: argparse.Namespace) -> int:
    retention = args.retention_days
    cleanup_config = (
        replace(config.cleanup, retention_days=max(0, retention))
        if retention is not None
        else config.cleanup
    )
    if not config.cleanup.enabled:
        print("Luu y: cleanup.enabled=false; van chay cleanup thu cong theo yeu cau.")
    if args.batch_report:
        report = cleanup_batch(
            Path(args.batch_report),
            cleanup_config,
            dry_run=args.dry_run,
            retention_days=retention,
        )
        _print_cleanup_report([report], args.dry_run)
        return 0 if not report.errors else 1

    with StateDB(config.state.db_path) as state:
        rows = state.all_videos()
        selected = []
        for row in rows:
            if args.source and row["platform"] != args.source:
                continue
            if args.video_id:
                needle = args.video_id
                if ":" in needle:
                    if row["video_key"] != needle:
                        continue
                elif row["video_id"] != needle:
                    continue
            selected.append(row)
        if not selected:
            print("Khong co video phu hop de cleanup.")
            return 0

        reports = []
        for row in selected:
            source = row["platform"]
            video_id = row["video_id"]
            workdir = work_dir_for(source, video_id, cleanup_config)
            meta = row.get("meta") or {}
            source_info = {
                "platform": source,
                "video_id": video_id,
                "url": row.get("source_url") or "",
                "title": row.get("title") or "",
                "author": row.get("author") or "",
                "license": row.get("license") or "",
            }
            upload_result = None
            if row.get("youtube_video_id"):
                upload_result = {
                    "video_id": row["youtube_video_id"],
                    "url": row.get("youtube_url") or "",
                    "uploaded_at": row.get("updated_at") or "",
                    "dry_run": False,
                }
            report = cleanup_video(
                source,
                video_id,
                cleanup_config,
                workdir=workdir,
                edited_path=row.get("edited_path"),
                metadata=meta.get("localization"),
                source_info=source_info,
                upload_result=upload_result,
                subtitles=meta.get("subtitles"),
                dubbing=meta.get("dubbing"),
                dry_run=args.dry_run,
                retention_days=retention,
            )
            reports.append(report)
            if not args.dry_run and (report.final_video or report.deleted_files):
                fields: dict[str, Any] = {
                    "local_path": None,
                    "cleaned_at": iso(),
                }
                if report.final_video:
                    fields["edited_path"] = report.final_video
                if report.thumbnail_path:
                    fields["thumbnail_path"] = report.thumbnail_path
                state.update(row["video_key"], **fields)
    _print_cleanup_report(reports, args.dry_run)
    return 0 if not any(report.errors for report in reports) else 1


def _print_cleanup_report(reports: list[Any], dry_run: bool) -> None:
    freed = sum(report.freed_bytes for report in reports)
    deleted = sum(len(report.deleted_files) for report in reports)
    cleaned = sum(report.videos_cleaned for report in reports)
    print(
        f"Cleanup{' (dry-run)' if dry_run else ''}: {cleaned} video, "
        f"{deleted} file, {freed / 1024 / 1024:.1f} MB"
    )
    for report in reports:
        label = f"{report.source}:{report.video_id}" if report.video_id else report.source
        print(f"- {label}: freed={report.freed_bytes / 1024 / 1024:.1f} MB, final={report.final_video or '-'}")
        if dry_run:
            for path in report.deleted_files:
                print(f"    se xoa: {path}")
        for error in report.errors:
            print(f"    loi: {error}")


def _subtitle_config(config: Config, target: str | None, mode: str | None = None):
    cfg = replace(config.subtitles, enabled=True)
    if target:
        cfg = replace(cfg, target_language=target)
    if mode:
        cfg = replace(cfg, mode=mode)
    return cfg


def _subtitle_segments(video: Path, cfg: Any, logger: Any, source_srt: Path | None = None):
    srt = source_srt or find_source_srt(video.parent)
    if srt:
        logger.info("Dung SRT co san: %s", srt)
        return parse_srt_file(srt), "srt", srt
    return extract_hardsub_segments(video, config=cfg, logger=logger), "ocr", None


def _print_segments(segments: list[SubtitleSegment]) -> None:
    for segment in segments:
        print(
            f"[{segment.start_ms / 1000:7.2f} - {segment.end_ms / 1000:7.2f}] "
            f"conf={segment.confidence:.3f} | {segment.text_src}"
            + (f"  =>  {segment.text_translated}" if segment.text_translated else "")
        )


def _cmd_subtitle_extract(config: Config, logger: Any, args: argparse.Namespace) -> int:
    video = Path(args.video)
    if not video.is_file():
        print(f"Loi: khong thay video: {video}")
        return 2
    cfg = _subtitle_config(config, None)
    segments, source_kind, source_srt = _subtitle_segments(video, cfg, logger)
    if args.json:
        print(
            json.dumps(
                {
                    "video": str(video),
                    "source": source_kind,
                    "source_srt": str(source_srt) if source_srt else None,
                    "segments": [segment.as_dict() for segment in segments],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"Video: {video}")
        print(f"Source: {source_kind}")
        _print_segments(segments)
    return 0


def _cmd_subtitle_translate(config: Config, logger: Any, args: argparse.Namespace) -> int:
    video = Path(args.video)
    if not video.is_file():
        print(f"Loi: khong thay video: {video}")
        return 2
    cfg = _subtitle_config(config, args.target)
    localizer = Localizer(config, logger)
    segments, source_kind, _ = _subtitle_segments(video, cfg, logger)
    if not segments:
        print("Khong OCR/parse duoc phu de.")
        return 1
    translation = translate_segments(segments, localizer, cfg.target_language, logger=logger)
    zh_path = build_srt_file(
        segments, video.parent / "subs.zh.srt", use_translation=False
    )
    target_path = build_srt_file(
        segments, video.parent / f"subs.{cfg.target_language}.srt"
    )
    segments_path = write_segments_json(segments, video.parent / "segments.json")
    _print_segments(segments)
    print(f"Source: {source_kind}")
    print(f"provider_used={translation.provider_used}")
    print(f"status={translation.status}")
    print(f"zh_srt={zh_path}")
    print(f"target_srt={target_path}")
    print(f"segments_json={segments_path}")
    for warning in translation.warnings:
        print(f"warning={warning}")
    return 0 if translation.status == "ok" else 1


def _cmd_subtitle_burn(config: Config, logger: Any, args: argparse.Namespace) -> int:
    video_in = Path(args.video_in)
    video_out = Path(args.video_out)
    if not video_in.is_file():
        print(f"Loi: khong thay video: {video_in}")
        return 2
    cfg = _subtitle_config(config, args.target, mode="hardsub")
    localizer = Localizer(config, logger)
    source_srt = Path(args.srt) if args.srt else None
    segments, source_kind, _ = _subtitle_segments(video_in, cfg, logger, source_srt)
    if not segments:
        print("Khong OCR/parse duoc phu de; khong burn.")
        return 1
    if args.translated_srt:
        translated_segments = parse_srt_file(Path(args.translated_srt))
        if len(translated_segments) != len(segments):
            print("Loi: so segment SRT nguon va SRT dich khong khop.")
            return 1
        for source_segment, translated_segment in zip(segments, translated_segments):
            source_segment.text_translated = translated_segment.text_src
        translation = SubtitleTranslation(
            provider_used=config.localizer.translator,
            status="ok",
            target_language=cfg.target_language,
            warnings=[],
        )
    else:
        translation = translate_segments(
            segments, localizer, cfg.target_language, logger=logger
        )
    if translation.status != "ok" and not any(
        segment.text_translated and segment.text_translated != segment.text_src
        for segment in segments
    ):
        print(f"Dich phu de that bai (status={translation.status}); khong burn.")
        return 1
    video_out.parent.mkdir(parents=True, exist_ok=True)
    zh_path = build_srt_file(
        segments, video_out.parent / "subs.zh.srt", use_translation=False
    )
    target_path = build_srt_file(
        segments, video_out.parent / f"subs.{cfg.target_language}.srt"
    )
    segments_path = write_segments_json(segments, video_out.parent / "segments.json")
    width, height = _video_size(video_in)
    ass_path = build_ass_file(
        segments,
        video_out.parent / f"subs.{cfg.target_language}.ass",
        cfg,
        play_res=(width, height),
        margin_v=cfg.ass_margin_v,
    )
    output = mask_original_subtitle_and_burn(
        video_in,
        video_out,
        ass_path,
        cfg,
        ffmpeg_path=config.editor.ffmpeg_path,
        crf=config.editor.crf,
        preset=config.editor.preset,
        logger=logger,
    )
    info = {
        "mode": "hardsub_ocr" if source_kind == "ocr" else "hardsub_srt",
        "source_language": "zh",
        "target_language": cfg.target_language,
        "segments_count": len(segments),
        "translation_provider": translation.provider_used,
        "translation_status": translation.status,
        "mask_mode": cfg.mask_mode if cfg.mask_original else "none",
        "source": source_kind,
        "ass": str(ass_path),
        "srt": str(target_path),
        "warnings": translation.warnings,
    }
    metadata_path = output.parent / "youtube_metadata.json"
    if metadata_path.is_file():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if isinstance(metadata, dict):
                metadata["subtitles"] = info
                metadata_path.write_text(
                    json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except (OSError, ValueError) as exc:
            logger.warning("Khong cap nhat youtube_metadata.json: %s", exc)
    _print_segments(segments)
    print(f"Source: {source_kind}")
    print(f"provider_used={translation.provider_used}")
    print(f"status={translation.status}")
    print(f"zh_srt={zh_path}")
    print(f"target_srt={target_path}")
    print(f"segments_json={segments_path}")
    print(f"ass={ass_path}")
    print(f"output={output}")
    return 0


def _cmd_dub_test(config: Config, logger: Any, args: argparse.Namespace) -> int:
    out = Path(args.out)
    voice = args.voice or config.dubbing.voice
    if args.auto_gender and not voice:
        audio = Path(args.audio) if args.audio else None
        gender = detect_gender(audio, logger) if audio else "unknown"
        voice = config.dubbing.voice_map.get(gender, config.dubbing.voice_map.get("unknown", ""))
        print(f"source_gender={gender}")
    if not voice:
        voice = config.dubbing.voice_map.get("unknown", "vi-VN-NamMinhNeural")
    providers: list[str] = []
    for name in [config.dubbing.provider, *config.dubbing.fallback_providers]:
        name = name.lower().strip()
        if name and name not in providers:
            providers.append(name)
    last_error = ""
    for name in providers:
        try:
            provider = make_provider(name, config.dubbing, logger)
            use_voice = (
                config.dubbing.openai_compatible.voice
                if name == "openai_compatible"
                else voice
            )
            synthesize_segment(
                args.text,
                use_voice,
                out,
                provider=provider,
                config=config.dubbing,
                logger=logger,
            )
            duration = probe_duration_ms(out, config.editor.ffprobe_path)
            print(f"provider_used={name}")
            print(f"voice={use_voice}")
            print(f"duration_ms={duration}")
            print(f"output={out}")
            return 0
        except Exception as exc:
            last_error = str(exc)
            logger.warning("TTS provider %s loi: %s", name, last_error)
    print(f"Loi: khong TTS duoc bang provider nao: {last_error}")
    return 1


def _cmd_gender_test(config: Config, logger: Any, args: argparse.Namespace) -> int:
    audio = Path(args.audio)
    if not audio.is_file():
        print(f"Loi: khong thay audio: {audio}")
        return 2
    gender = detect_gender(audio, logger)
    voice = config.dubbing.voice_map.get(gender, config.dubbing.voice_map.get("unknown", ""))
    print(f"source_gender={gender}")
    print(f"voice={voice}")
    return 0 if gender != "unknown" else 1


def _cmd_dub_video(config: Config, logger: Any, args: argparse.Namespace) -> int:
    video = Path(args.video_in)
    segments_path = Path(args.segments)
    if not video.is_file():
        print(f"Loi: khong thay video: {video}")
        return 2
    if not segments_path.is_file():
        print(f"Loi: khong thay segments: {segments_path}")
        return 2
    try:
        segments = load_segments_file(segments_path)
    except Exception as exc:
        print(f"Loi doc segments: {exc}")
        return 2
    if args.voice:
        config.dubbing.voice = args.voice
    config.dubbing.enabled = True
    if args.audio_mode:
        config.dubbing.audio_mode = args.audio_mode
    output = Path(args.out)
    try:
        report = dub_video(
            video,
            segments,
            config,
            output_path=output,
            workdir=config.app.workdir / "dubbing" / video.stem,
            logger=logger,
        )
    except Exception as exc:
        print(f"Loi dubbing: {exc}")
        return 1
    metadata_path = output.parent / "youtube_metadata.json"
    if metadata_path.is_file():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if isinstance(metadata, dict):
                metadata["dubbing"] = report.as_dict()
                metadata_path.write_text(
                    json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except (OSError, ValueError) as exc:
            logger.warning("Khong cap nhat youtube_metadata.json: %s", exc)
    for item in report.segments:
        print(
            f"[{item.start_ms / 1000:6.2f}-{item.end_ms / 1000:6.2f}] "
            f"{item.provider:16s} tts={item.tts_duration_ms / 1000:5.2f}s "
            f"target={item.target_ms / 1000:5.2f}s speed={item.speed:.2f} | {item.text}"
        )
    print(f"provider_used={report.provider_used}")
    print(f"status={report.status}")
    print(f"audio_mode={report.audio_mode}")
    print(f"segments_count={report.segments_count}")
    print(f"output={report.output}")
    for warning in report.warnings:
        print(f"warning={warning}")
    return 0 if report.status in ("ok", "partial") else 1


def _cmd_localize_test(config: Config, logger: Any, args: argparse.Namespace) -> int:
    localizer = Localizer(config, logger)
    result = localizer.localize_text(args.text, args.target)
    if args.json:
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    else:
        print(f"provider_used={result.provider_used}")
        print(f"status={result.status}")
        print(f"target_language={result.target_language}")
        print(f"text={result.text}")
        for warning in result.warnings:
            print(f"warning={warning}")
    return 0 if result.status == "ok" else 1


def _cmd_crawl(config: Config, logger: Any, args: argparse.Namespace) -> int:
    kind = "user" if args.user else "collection"
    url = args.user or args.collection or ""
    result = crawl_douyin(kind, url)
    path = write_crawl_report(result, config)
    if args.json:
        print(
            json.dumps(
                {
                    "source": result.source,
                    "kind": result.kind,
                    "input_url": result.input_url,
                    "provider": result.provider,
                    "warning": result.warning,
                    "count": len(result.items),
                    "urls": result.items,
                    "report": str(path),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if result.items else 1
    if result.warning:
        print(f"CANH BAO: {result.warning}")
    print(f"Provider: {result.provider or '-'}")
    print(f"Tim thay: {len(result.items)} video")
    for item in result.items:
        print(f"  {item}")
    print(f"Report: {path}")
    print("Khong tu dong chay pipeline. Review danh sach roi dung: batch --urls-file <file>")
    return 0 if result.items else 1


def _cmd_discover(config: Config, logger: Any, args: argparse.Namespace) -> int:
    candidates = discover_all(config, logger)
    if args.store:
        with StateDB(config.state.db_path) as state:
            new_count = sum(1 for candidate in candidates if state.add_candidate(candidate))
        print(f"Da luu {new_count} video moi vao State DB (tong {len(candidates)} ket qua).")
    shown = candidates[: args.limit] if args.limit else candidates
    if args.json:
        payload = [
            {
                "key": candidate.key,
                "platform": candidate.platform,
                "video_id": candidate.video_id,
                "url": candidate.url,
                "title": candidate.title,
                "author": candidate.author,
                "views": candidate.views,
                "duration": candidate.duration,
                "published_at": candidate.published_at,
            }
            for candidate in shown
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if not shown:
        print("Khong tim thay video moi.")
        return 0
    print(f"{'Key':<28} {'Views':>10}  Title")
    print("-" * 100)
    for candidate in shown:
        print(f"{candidate.key:<28} {candidate.views:>10}  {truncate(candidate.title, 55)}")
        print(f"{'':<28} {candidate.url}")
    return 0


def _cmd_retry(config: Config, logger: Any, args: argparse.Namespace) -> int:
    pipeline = Pipeline(config, logger, dry_run=None)
    try:
        requeued = pipeline.state.retry_failed(args.limit)
        print(f"Da dua {requeued} video failed ve hang doi.")
        stats = pipeline.run_once(discover=False, limit=args.limit)
        print(json.dumps(stats.as_dict(), ensure_ascii=False, indent=2))
        return 0
    finally:
        pipeline.close()


def _cmd_status(config: Config, args: argparse.Namespace) -> int:
    with StateDB(config.state.db_path) as state:
        counts = state.counts()
        total = state.total()
        uploads_today = state.uploads_today()
        recent = state.recent(args.recent)
        payload = {
            "total": total,
            "counts": counts,
            "uploads_today": uploads_today,
            "daily_upload_limit": config.youtube.daily_upload_limit,
            "dry_run": config.youtube.dry_run,
            "recent": recent,
        }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    print(f"Tong video: {total}")
    for status_name, count in sorted(counts.items()):
        print(f"  {status_name:<18} {count}")
    print(f"Upload hom nay: {uploads_today}/{config.youtube.daily_upload_limit} (dry_run={config.youtube.dry_run})")
    if recent:
        print("")
        print(f"{'Updated':<20} {'Status':<16} {'Key':<28} Title")
        print("-" * 110)
        for row in recent:
            print(
                f"{row['updated_at']:<20} {row['status']:<16} {row['video_key']:<28} "
                f"{truncate(row['title'] or row['source_url'], 45)}"
            )
    return 0


def _cmd_list(config: Config, args: argparse.Namespace) -> int:
    with StateDB(config.state.db_path) as state:
        rows = state.list_by_status(args.status, args.limit) if args.status else state.recent(args.limit)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
        return 0
    if not rows:
        print("Khong co video phu hop.")
        return 0
    for row in rows:
        print(f"{row['video_key']}  [{row['status']}]")
        print(f"  title: {truncate(row['title'] or row['source_url'], 90)}")
        if row.get("youtube_url"):
            print(f"  youtube: {row['youtube_url']}")
        if row.get("error"):
            print(f"  error: {truncate(str(row['error']), 160)}")
    return 0


def _cmd_approve(config: Config, key: str) -> int:
    with StateDB(config.state.db_path) as state:
        if not state.approve(key):
            print(f"Khong tim thay video: {key}")
            return 1
    print(f"Da phe duyet giay phep thu cong cho {key}. Video se duoc xu ly lai o lan chay sau.")
    return 0


def _cmd_reset(config: Config, key: str, status: str) -> int:
    with StateDB(config.state.db_path) as state:
        if not state.reset(key, status):
            print(f"Khong tim thay video: {key}")
            return 1
    print(f"Da reset {key} -> {status}.")
    return 0


def _cmd_probe(config: Config, logger: Any, target: str, as_json: bool = False) -> int:
    if target.startswith(("http://", "https://")):
        result = probe_url(target, config, logger)
        if as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            _print_url_probe(result)
        return 0 if result.get("ok") else 1

    editor = Editor(config, logger)
    probe = editor.probe(Path(target))
    print(json.dumps(asdict(probe), ensure_ascii=False, indent=2))
    return 0


def _print_url_probe(result: dict[str, Any]) -> None:
    print(f"Platform:        {result.get('platform')}")
    print(f"URL:             {result.get('webpage_url')}")
    print(f"ID:              {result.get('id') or '-'}")
    print(f"Title:           {result.get('title') or '-'}")
    print(f"Uploader:        {result.get('uploader') or '-'}")
    print(f"Duration:        {result.get('duration') if result.get('duration') is not None else '-'}")
    print(f"Availability:    {result.get('availability')}")
    print(f"Live:            {result.get('is_live')}")
    print(f"Requires login:  {result.get('requires_login')}")
    print(f"Private:         {result.get('is_private')}")
    print(f"Age restricted:  {result.get('is_age_restricted')}")
    print(f"Error category:  {result.get('error_category')}")
    print(f"Blocked status:  {result.get('blocked_status') or '-'}")
    if result.get("play_url"):
        play = str(result.get("play_url"))
        if play.startswith(("http://", "https://")):
            from urllib.parse import urlparse

            parsed = urlparse(play)
            print(f"Play URL domain: {parsed.scheme}://{parsed.netloc}/...")
        else:
            print(f"Play URL/path:   {play}")
    if result.get("license"):
        print(f"License:         {result.get('license')}")
    if result.get("extractor_error"):
        print(f"Extractor error: {result.get('extractor_error')}")
    if result.get("error_hint"):
        print(f"Hint:            {result.get('error_hint')}")
    print(f"Status:          {'OK' if result.get('ok') else 'BLOCKED/ERROR'}")


def _cmd_auth(config: Config, logger: Any) -> int:
    from .uploader import YouTubeUploader

    uploader = YouTubeUploader(config, logger, dry_run=True)
    uploader.authenticate()
    print("Da xac thuc YouTube OAuth thanh cong.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
