from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import cv2

from .config import Config, SubtitlesConfig
from .downloader import Downloader
from .dubbing import dub_video
from .editor import Editor
from .localizer import Localizer
from .models import Candidate
from .state import StateDB, iso
from .subtitles import (
    SubtitleError,
    build_ass_file,
    build_srt_file,
    compute_mask_boxes,
    detect_content_rect,
    extract_hardsub_segments,
    load_segments_file,
    mask_original_subtitle_and_burn,
    resolve_subtitle_margin_v,
    translate_segments_with_memory,
    verify_burned_subtitles,
    write_segments_json,
)
from .utils import safe_name

EXPECTED_SUBTITLE_TEXTS: dict[str, str] = {
    "7716634663485757689": "还有烧烤呢我们买了",
}

_CJK_ONLY_RE = re.compile(r"[^\u4e00-\u9fff]+")


class RerunError(RuntimeError):
    pass


def _normalize_cjk(text: str) -> str:
    return _CJK_ONLY_RE.sub("", text or "")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".rerun.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def find_final_dir(config: Config, video_id: str, stt: str | None = None) -> Path | None:
    root = config.cleanup.keep_final_in
    if not root.is_dir():
        return None
    safe_id = safe_name(video_id, 60)
    matches: list[Path] = []
    for directory in root.glob("*/*"):
        if not directory.is_dir():
            continue
        name = directory.name
        if name == safe_id or name.endswith(f"__{safe_id}") or name.endswith(f"__{video_id}"):
            matches.append(directory)
            continue
        info = _read_json(directory / "source_info.json")
        if str(info.get("video_id") or "") == video_id:
            matches.append(directory)
    if stt:
        for directory in matches:
            if directory.name.startswith(f"{stt}__"):
                return directory
    return matches[0] if matches else None


def _probe_timeline(path: Path) -> dict[str, Any]:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        return {
            "ok": False,
            "width": 0,
            "height": 0,
            "fps": 0.0,
            "frames": 0,
            "duration": 0.0,
        }
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
    frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    capture.release()
    duration = frames / fps if fps > 0 and frames > 0 else 0.0
    return {
        "ok": width > 0 and height > 0 and frames > 0,
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "frames": frames,
        "duration": round(duration, 3),
    }


def _timelines_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if not left.get("ok") or not right.get("ok"):
        return False
    if int(left.get("width") or 0) != int(right.get("width") or 0):
        return False
    if int(left.get("height") or 0) != int(right.get("height") or 0):
        return False
    if abs(float(left.get("fps") or 0.0) - float(right.get("fps") or 0.0)) > 0.02:
        return False
    if int(left.get("frames") or 0) != int(right.get("frames") or 0):
        return False
    return abs(float(left.get("duration") or 0.0) - float(right.get("duration") or 0.0)) <= 0.12


def _has_audio(path: Path, ffprobe_path: str) -> bool:
    try:
        result = subprocess.run(
            [
                ffprobe_path,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_name",
                "-of",
                "csv=p=0",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and bool((result.stdout or "").strip())


def _mux_audio(
    video_path: Path, audio_source: Path, output_path: Path, ffmpeg_path: str
) -> bool:
    try:
        result = subprocess.run(
            [
                ffmpeg_path,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(video_path),
                "-i",
                str(audio_source),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0?",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(output_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and output_path.is_file() and output_path.stat().st_size > 0


def _license_cleared(config: Config, platform: str, video_id: str) -> tuple[bool, str]:
    try:
        with StateDB(config.state.db_path) as state:
            row = state.get(f"{platform}:{video_id}") or state.get(
                f"douyin:{video_id}"
            )
    except Exception as exc:
        return False, f"loi doc state DB: {exc}"
    if row is None:
        return False, "khong co ban ghi trong state DB"
    status = str(row.get("status") or "")
    if status.startswith("blocked"):
        return False, f"video dang bi chan ({status})"
    if bool(row.get("license_override")):
        return True, "license_override"
    if status in ("ready", "uploaded"):
        return True, f"da qua license gate truoc do (status={status})"
    return False, f"chua co xac nhan license (status={status or 'unknown'})"


def _confirm_clean_zh(
    path: Path, cfg: SubtitlesConfig, logger: logging.Logger
) -> bool:
    timeline = _probe_timeline(path)
    if not timeline.get("ok"):
        return False
    try:
        probe_cfg = replace(cfg, ocr_debug=False)
        segments = extract_hardsub_segments(
            path, config=probe_cfg, logger=logger
        )
    except Exception as exc:
        logger.warning("Khong xac nhan duoc edited_zh sach: %s", exc)
        return False
    return bool(segments)


def _acquire_clean_base(
    config: Config,
    logger: logging.Logger,
    *,
    final_dir: Path,
    platform: str,
    video_id: str,
    work_root: Path,
    source_info: dict[str, Any],
    metadata: dict[str, Any],
) -> tuple[Path, str]:
    url = (
        str(source_info.get("url") or "").strip()
        or (
            f"https://www.douyin.com/video/{video_id}"
            if platform == "douyin"
            else ""
        )
    )
    if not url:
        raise RerunError("Khong xac dinh duoc URL video goc.")
    candidate = Candidate(
        platform=platform,
        video_id=video_id,
        url=url,
        title=str(source_info.get("title") or metadata.get("title") or ""),
    )
    download_config = copy.copy(config)
    download_config.app = replace(config.app, workdir=work_root / "src")
    raw_path: Path | None = None
    try:
        media = Downloader(download_config, logger).download(candidate)
        raw_path = Path(media.path)
    except Exception as exc:
        logger.warning("Khong tai duoc video goc %s: %s", video_id, exc)
        existing_zh = final_dir / "edited_zh.mp4"
        if existing_zh.is_file() and _confirm_clean_zh(
            existing_zh, config.subtitles, logger
        ):
            logger.info("Dung edited_zh.mp4 da xac nhan sach: %s", video_id)
            return existing_zh, "edited_zh"
        raise RerunError(
            "Khong co nguon sach: tai video goc that bai va khong co edited_zh.mp4 "
            f"hop le ({type(exc).__name__})."
        ) from exc
    if not raw_path.is_file() or raw_path.stat().st_size <= 0:
        raise RerunError("File video goc sau khi tai khong hop le.")
    edit_dir = work_root / "edit" / safe_name(video_id, 60)
    if edit_dir.exists():
        shutil.rmtree(edit_dir, ignore_errors=True)
    edit_dir.mkdir(parents=True, exist_ok=True)
    editor = Editor(config, logger)
    proxy_probe = editor.probe(raw_path)
    result = editor.edit(raw_path, edit_dir, proxy_probe)
    clean_edit = Path(result.path)
    if not clean_edit.is_file():
        raise RerunError("Editor khong tao duoc video sach.")
    timeline = _probe_timeline(clean_edit)
    if not timeline.get("ok"):
        raise RerunError("Video sau Editor khong hop le.")
    target = final_dir / "edited_zh.mp4"
    _atomic_copy(clean_edit, target)
    logger.info(
        "Da tao edited_zh.mp4 cho %s (%s frame, %s fps)",
        video_id,
        timeline.get("frames"),
        timeline.get("fps"),
    )
    return target, "raw+editor"


def _verify_expected_text(segments: list[Any], expected_text: str) -> bool:
    target = _normalize_cjk(expected_text)
    if not target:
        return True
    for segment in segments:
        if target in _normalize_cjk(str(segment.text_src or "")):
            return True
    return False


def _ocr_debug_summary(path: Path) -> dict[str, Any]:
    payload = _read_json(path)
    return {
        "ocr_mode": payload.get("ocr_mode"),
        "subtitle_band": payload.get("subtitle_band"),
        "rejected_reasons": payload.get("rejected_reasons") or {},
        "frames_sampled": len(payload.get("frames") or []),
    }


def rerun_video_subtitles(
    config: Config,
    logger: logging.Logger,
    video_id: str,
    *,
    stt: str | None = None,
    work_root: Path | None = None,
    expected_text: str | None = None,
    min_memory_similarity: float = 0.95,
) -> dict[str, Any]:
    final_dir = find_final_dir(config, video_id, stt=stt)
    if final_dir is None:
        raise RerunError(f"Khong tim thay thu muc final cho video {video_id}.")
    source_info = _read_json(final_dir / "source_info.json")
    platform = str(source_info.get("platform") or "douyin").lower()
    if stt is None and "__" in final_dir.name:
        stt = final_dir.name.split("__", 1)[0]
    log = logger.getChild("rerun")
    allowed, license_reason = _license_cleared(config, platform, video_id)
    if not allowed:
        raise RerunError(f"License gate tu choi rerun: {license_reason}")
    metadata = _read_json(final_dir / "youtube_metadata.json")
    old_edited = final_dir / "edited.mp4"
    backup_path = final_dir / "edited_old_mask.mp4"
    if old_edited.is_file() and not backup_path.is_file():
        shutil.copy2(old_edited, backup_path)
    old_timeline = _probe_timeline(backup_path) if backup_path.is_file() else {}
    old_segments = []
    segments_path = final_dir / "segments.json"
    if segments_path.is_file():
        try:
            old_segments = load_segments_file(segments_path)
        except Exception as exc:
            log.warning("Khong doc duoc segments.json cu: %s", exc)
            old_segments = []
    work_root = Path(work_root) if work_root else (config.app.workdir / "rerun")
    work_root.mkdir(parents=True, exist_ok=True)
    out_dir = work_root / "out" / safe_name(video_id, 60)
    if out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    clean_base, source_kind = _acquire_clean_base(
        config,
        logger,
        final_dir=final_dir,
        platform=platform,
        video_id=video_id,
        work_root=work_root,
        source_info=source_info,
        metadata=metadata,
    )
    clean_timeline = _probe_timeline(clean_base)
    if not clean_timeline.get("ok"):
        raise RerunError("Video sach khong hop le de OCR/rerun.")
    cfg = config.subtitles
    log.info("OCR lai %s tu %s", video_id, clean_base.name)
    debug_path = out_dir / "ocr_debug.json"
    segments = extract_hardsub_segments(
        clean_base, config=cfg, logger=log, debug_path=debug_path
    )
    if not segments:
        raise RerunError("OCR khong tim thay phu de trong video sach.")
    expected = (
        expected_text
        if expected_text is not None
        else EXPECTED_SUBTITLE_TEXTS.get(video_id, "")
    )
    expected_found = _verify_expected_text(segments, expected)
    if expected and not expected_found:
        texts = " | ".join(segment.text_src for segment in segments)[:400]
        raise RerunError(
            f"OCR khong tim thay phu de bat buoc '{expected}'. Ket qua: {texts}"
        )
    localizer = Localizer(config, logger)
    translation = translate_segments_with_memory(
        segments,
        localizer,
        cfg.target_language,
        memory_segments=old_segments,
        min_similarity=min_memory_similarity,
        logger=log,
    )
    if translation.status != "ok" and not any(
        segment.text_translated and segment.text_translated != segment.text_src
        for segment in segments
    ):
        raise RerunError("Dich phu de that bai; giu nguyen output cu.")
    subs_zh = out_dir / "subs.zh.srt"
    subs_vi = out_dir / f"subs.{cfg.target_language}.srt"
    ass_path = out_dir / f"subs.{cfg.target_language}.ass"
    segments_out = out_dir / "segments.json"
    build_srt_file(segments, subs_zh, use_translation=False)
    build_srt_file(segments, subs_vi)
    write_segments_json(segments, segments_out)
    width = int(clean_timeline["width"])
    height = int(clean_timeline["height"])
    try:
        content_rect: tuple[int, int, int, int] | None = detect_content_rect(clean_base)
    except SubtitleError:
        content_rect = None
    margin_v, placement = resolve_subtitle_margin_v(
        cfg,
        width,
        height,
        content_rect,
        has_mask=cfg.mask_original and cfg.mask_mode != "none",
    )
    build_ass_file(
        segments,
        ass_path,
        cfg,
        play_res=(width, height),
        margin_v=margin_v,
    )
    burned = out_dir / "edited_burned.mp4"
    mask_original_subtitle_and_burn(
        clean_base,
        burned,
        ass_path,
        cfg,
        ffmpeg_path=config.editor.ffmpeg_path,
        crf=config.editor.crf,
        preset=config.editor.preset,
        segments=segments,
        content_rect=content_rect,
        logger=log,
    )
    verify_samples = max(
        4, int(cfg.verify_sample_frames or 4), min(len(segments), 12)
    )
    verification = verify_burned_subtitles(
        burned,
        segments,
        cfg,
        content_rect=content_rect,
        logger=log,
        max_samples=verify_samples,
    )
    if not verification.get("ok", False):
        raise RerunError(
            "Post-burn OCR van phat hien chu Trung trong vung phu de; "
            "giu nguyen output cu. Chi tiet: "
            + json.dumps(verification.get("remaining_cjk") or [], ensure_ascii=False)[:300]
        )
    timeline_match = _timelines_match(old_timeline, clean_timeline)
    audio_action = "kept_clean_base_audio"
    dubbing_info: dict[str, Any] | None = None
    final_video = burned
    if (
        timeline_match
        and backup_path.is_file()
        and _has_audio(backup_path, config.editor.ffprobe_path)
    ):
        muxed = out_dir / "edited_final.mp4"
        if _mux_audio(
            burned, backup_path, muxed, config.editor.ffmpeg_path
        ):
            final_video = muxed
            audio_action = "reused_old_dub"
        else:
            log.warning("Mux audio cu that bai cho %s.", video_id)
    if audio_action != "reused_old_dub":
        if not timeline_match:
            log.info(
                "Timeline thay doi (%s -> %s frame); can long tieng lai.",
                old_timeline.get("frames"),
                clean_timeline.get("frames"),
            )
        if not config.dubbing.enabled:
            raise RerunError(
                "Khong giu duoc audio cu do timeline khac va dubbing dang tat."
            )
        report = dub_video(
            burned,
            segments,
            config,
            output_path=out_dir / "edited_dubbed.mp4",
            workdir=out_dir / "dubbing",
            logger=log,
        )
        dubbing_info = report.as_dict()
        if report.status not in ("ok", "partial") or not report.output:
            raise RerunError(
                f"Long tieng lai that bai (status={report.status}); giu nguyen output cu."
            )
        final_video = Path(report.output)
        audio_action = f"redubbed_{report.status}"
    final_timeline = _probe_timeline(final_video)
    if not final_timeline.get("ok"):
        raise RerunError("Video final sau rerun khong hop le.")
    if not _has_audio(final_video, config.editor.ffprobe_path):
        raise RerunError("Video final sau rerun thieu audio; giu nguyen output cu.")
    info: dict[str, Any] = {
        "mode": "hardsub_ocr",
        "source_language": "zh",
        "target_language": cfg.target_language,
        "segments_count": len(segments),
        "translation_provider": translation.provider_used,
        "translation_status": translation.status,
        "translation_memory_reused": translation.memory_reused,
        "warnings": translation.warnings,
        "mask_mode": cfg.mask_mode if cfg.mask_original else "none",
        "mask_feather_px": cfg.mask_feather_px,
        "mask_blur_sigma": cfg.mask_blur_sigma,
        "ocr_mode": cfg.ocr_mode,
        "subtitle_band_ratio": cfg.subtitle_band_ratio,
        "ocr_min_confidence": cfg.ocr_min_confidence,
        "ocr_temporal_min_frames": cfg.ocr_temporal_min_frames,
        "source": "ocr",
        "source_srt": "subs.zh.srt",
        "srt": f"subs.{cfg.target_language}.srt",
        "ass": f"subs.{cfg.target_language}.ass",
        "segments_json": "segments.json",
        "ocr_debug": "ocr_debug.json",
        "burned_path": "edited.mp4",
        "content_rect": list(content_rect) if content_rect else None,
        "subtitle_placement": placement,
        "subtitle_margin_v": margin_v,
        "segments_with_bbox": sum(1 for seg in segments if seg.bbox),
        "mask_boxes_count": len(
            compute_mask_boxes(segments, width, height, cfg, content_rect=content_rect)
        ),
        "post_burn_check": verification,
        "audio_source": audio_action,
    }
    merged_info = dict(metadata.get("subtitles") or {})
    merged_info.update(info)
    mask_fix = {
        "fixed": True,
        "fixed_at": iso(),
        "note": f"OCR+soft mask rerun mode={cfg.mask_mode}",
        "backup": backup_path.name,
        "content_rect": list(content_rect) if content_rect else None,
        "subtitle_placement": placement,
        "subtitle_margin_v": margin_v,
        "post_burn_check_ok": bool(verification.get("ok", True)),
        "source_video": clean_base.name,
        "source_kind": source_kind,
        "ocr_engine": cfg.ocr_engine,
        "ocr_segments": len(segments),
        "expected_text": expected,
        "expected_text_found": expected_found,
        "translation_memory_reused": translation.memory_reused,
        "audio_source": audio_action,
    }
    metadata = dict(metadata)
    metadata["subtitles"] = merged_info
    metadata["mask_fix"] = mask_fix
    if dubbing_info is not None:
        metadata["dubbing"] = dubbing_info
    _atomic_copy(final_video, final_dir / "edited.mp4")
    for src, name in (
        (subs_zh, "subs.zh.srt"),
        (subs_vi, f"subs.{cfg.target_language}.srt"),
        (ass_path, f"subs.{cfg.target_language}.ass"),
        (segments_out, "segments.json"),
        (debug_path, "ocr_debug.json"),
    ):
        if src.is_file():
            _atomic_copy(src, final_dir / name)
    _write_json(final_dir / "youtube_metadata.json", metadata)
    state_updated = False
    try:
        with StateDB(config.state.db_path) as state:
            row = state.get(f"{platform}:{video_id}") or state.get(
                f"douyin:{video_id}"
            )
            if row is not None:
                state_meta = dict(row.get("meta") or {})
                state_meta["subtitles"] = merged_info
                state_meta["subtitle_segments"] = [seg.as_dict() for seg in segments]
                state_meta["mask_fix"] = mask_fix
                if dubbing_info is not None:
                    state_meta["dubbing"] = dubbing_info
                state.update(row["video_key"], meta=state_meta)
                state_updated = True
    except Exception as exc:
        log.warning("Khong cap nhat duoc state DB cho %s: %s", video_id, exc)
    thumb_path = None
    try:
        old_thumb = final_dir / "thumbnail.jpg"
        if old_thumb.is_file():
            old_thumb.unlink()
        from .dashboard import ensure_thumbnail

        thumb_path = ensure_thumbnail(
            final_dir, final_dir / "edited.mp4", config.editor.ffmpeg_path
        )
    except Exception as exc:
        log.warning("Khong tao lai duoc thumbnail cho %s: %s", video_id, exc)
    debug_summary = _ocr_debug_summary(final_dir / "ocr_debug.json")
    return {
        "ok": True,
        "video_id": video_id,
        "stt": stt or "",
        "clean_source": clean_base.name,
        "source_kind": source_kind,
        "license": license_reason,
        "ocr_segments": len(segments),
        "segment_texts": [segment.text_src for segment in segments],
        "expected_text": expected,
        "expected_text_found": expected_found,
        "translation_provider": translation.provider_used,
        "translation_status": translation.status,
        "memory_reused": translation.memory_reused,
        "mask_mode": cfg.mask_mode,
        "verify": {
            "ok": verification.get("ok"),
            "checked_frames": verification.get("checked_frames"),
            "remaining_cjk": verification.get("remaining_cjk"),
            "aesthetic_warnings": verification.get("aesthetic_warnings"),
        },
        "audio_action": audio_action,
        "timeline_match": timeline_match,
        "backup": backup_path.name if backup_path.is_file() else "",
        "thumbnail": bool(thumb_path and Path(thumb_path).is_file()),
        "state_updated": state_updated,
        "files": {
            "video": "edited.mp4",
            "srt_zh": "subs.zh.srt",
            "srt_vi": f"subs.{cfg.target_language}.srt",
            "ass": f"subs.{cfg.target_language}.ass",
            "segments": "segments.json",
            "ocr_debug": "ocr_debug.json",
            "clean_base": "edited_zh.mp4",
        },
        "ocr_debug": debug_summary,
        "final_timeline": final_timeline,
    }


def _resolve_stt_targets(config: Config, specs: list[str]) -> list[tuple[str, str]]:
    root = config.cleanup.keep_final_in
    wanted: list[str] = []
    for spec in specs:
        for part in str(spec).split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                start_text, _, end_text = part.partition("-")
                if start_text.isdigit() and end_text.isdigit():
                    start, end = int(start_text), int(end_text)
                    if start > end:
                        start, end = end, start
                    wanted.extend(str(number) for number in range(start, end + 1))
                    continue
            wanted.append(part)
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    if root.is_dir():
        for directory in sorted(root.glob("*/*")):
            if not directory.is_dir() or "__" not in directory.name:
                continue
            stt, video_id = directory.name.split("__", 1)
            if stt in wanted and video_id not in seen:
                seen.add(video_id)
                found.append((stt, video_id))
    order = {stt: index for index, stt in enumerate(wanted)}
    found.sort(key=lambda pair: (order.get(pair[0], 10_000), pair[0], pair[1]))
    return found


def rerun_many(
    config: Config,
    logger: logging.Logger,
    specs: list[str],
    *,
    work_root: Path | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for stt, video_id in _resolve_stt_targets(config, specs):
        log = logger.getChild(f"stt{stt}")
        try:
            report = rerun_video_subtitles(
                config, log, video_id, stt=stt, work_root=work_root
            )
        except Exception as exc:
            log.error("Rerun STT %s (%s) that bai: %s", stt, video_id, exc)
            results.append(
                {
                    "ok": False,
                    "stt": stt,
                    "video_id": video_id,
                    "error": str(exc)[:500],
                }
            )
        else:
            results.append(report)
    return results
