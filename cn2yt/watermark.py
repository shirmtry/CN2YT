from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .errors import WatermarkError
from .media_validation import validate_media_file
from .runtime_paths import project_root

WATERMARK_POSITIONS = (
    "top_left",
    "top_center",
    "top_right",
    "center",
    "bottom_left",
    "bottom_center",
    "bottom_right",
)


def _resolve_path(value: Any) -> Path | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    p = Path(os.path.expandvars(text)).expanduser()
    if not p.is_absolute():
        p = project_root() / p
    return p


def _probe_video(path: Path, ffprobe_path: str) -> dict[str, Any]:
    proc = subprocess.run(
        [
            ffprobe_path, "-v", "error", "-show_format",
            "-show_entries", "stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,sample_rate,channels",
            "-of", "json", str(path),
        ],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", timeout=120, check=False,
    )
    if proc.returncode != 0:
        raise WatermarkError(f"ffprobe loi: {(proc.stderr or '').strip()[:300]}")
    try:
        payload = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise WatermarkError("ffprobe tra ve JSON khong hop le.") from exc
    streams = payload.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video:
        raise WatermarkError("Input khong co video stream.")
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    fps = 0.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(video.get(key) or "")
        if "/" in raw:
            a, _, b = raw.partition("/")
            try:
                if float(b) > 0:
                    fps = float(a) / float(b)
                    break
            except ValueError:
                pass
        elif raw:
            try:
                fps = float(raw)
                break
            except ValueError:
                pass
    fmt = payload.get("format") or {}
    try:
        duration = float(fmt.get("duration") or video.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    audio = audio_streams[0] if audio_streams else {}
    return {
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": fps,
        "duration": duration,
        "video_codec": str(video.get("codec_name") or ""),
        "has_video": True,
        "has_audio": bool(audio_streams),
        "audio_codec": str(audio.get("codec_name") or ""),
        "audio_sample_rate": str(audio.get("sample_rate") or ""),
        "audio_channels": int(audio.get("channels") or 0),
        "audio_streams": len(audio_streams),
    }


def _default_font() -> str | None:
    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def _render_text_logo(text: str, font_path: Path | None, color: str, output: Path) -> None:
    text = str(text or "cn2yt").strip() or "cn2yt"
    font_file = str(font_path) if font_path and Path(font_path).is_file() else _default_font()
    try:
        font = ImageFont.truetype(font_file, 150) if font_file else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()
    probe_img = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    draw = ImageDraw.Draw(probe_img)
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=4)
    width = max(2, bbox[2] - bbox[0] + 48)
    height = max(2, bbox[3] - bbox[1] + 48)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    fill = _parse_color(color)
    draw.text(
        (24 - bbox[0], 24 - bbox[1]),
        text,
        font=font,
        fill=fill,
        stroke_width=4,
        stroke_fill=(0, 0, 0, 180),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output, "PNG")


def _parse_color(value: str) -> tuple[int, int, int, int]:
    text = str(value or "#FFFFFF").strip()
    named = {"white": (255, 255, 255, 255), "black": (0, 0, 0, 255)}
    if text.lower() in named:
        return named[text.lower()]
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})([0-9a-fA-F]{2})?", text)
    if not match:
        return (255, 255, 255, 255)
    rgb = match.group(1)
    alpha = match.group(2)
    return (
        int(rgb[0:2], 16),
        int(rgb[2:4], 16),
        int(rgb[4:6], 16),
        int(alpha, 16) if alpha else 255,
    )


def _rasterize_svg(svg_path: Path, output: Path) -> None:
    try:
        import cairosvg  # type: ignore
    except Exception as exc:
        raise WatermarkError(
            "SVG watermark chua duoc ho tro boi FFmpeg/cairosvg trong moi truong nay."
        ) from exc
    try:
        cairosvg.svg2png(url=str(svg_path), write_to=str(output))
        img = Image.open(output)
        if img.width <= 0 or img.height <= 0:
            raise WatermarkError("SVG rasterize tao anh rong.")
        if img.mode != "RGBA":
            img.convert("RGBA").save(output, "PNG")
    except WatermarkError:
        raise
    except Exception as exc:
        raise WatermarkError(f"Khong rasterize duoc SVG: {exc}") from exc


def _prepare_asset(
    cfg: Any,
    workdir: Path,
    logger: logging.Logger,
    temp_files: list[Path],
) -> tuple[Path, str, Image.Image]:
    wtype = str(getattr(cfg, "type", "image") or "image").lower().strip()
    image_path = _resolve_path(getattr(cfg, "image_path", None))
    fallback_text = str(getattr(cfg, "text", "cn2yt") or "").strip()
    if wtype == "text":
        out = workdir / "_watermark_text.png"
        _render_text_logo(fallback_text or "cn2yt", _resolve_path(getattr(cfg, "font_path", None)), str(getattr(cfg, "text_color", "#FFFFFF")), out)
        temp_files.append(out)
        return out, "text", Image.open(out).convert("RGBA")
    if image_path is None or not image_path.is_file():
        if fallback_text:
            logger.warning("Khong thay logo watermark (%s); dung text fallback.", image_path)
            out = workdir / "_watermark_text_fallback.png"
            _render_text_logo(fallback_text, None, str(getattr(cfg, "text_color", "#FFFFFF")), out)
            temp_files.append(out)
            return out, "text_fallback", Image.open(out).convert("RGBA")
        raise WatermarkError(f"Khong tim thay file watermark: {image_path}")
    suffix = image_path.suffix.lower()
    if wtype == "svg" or suffix == ".svg":
        try:
            out = workdir / "_watermark_svg.png"
            _rasterize_svg(image_path, out)
            temp_files.append(out)
            return out, "svg", Image.open(out).convert("RGBA")
        except WatermarkError as exc:
            if fallback_text:
                logger.warning("%s Dung text fallback.", exc)
                out = workdir / "_watermark_text_fallback.png"
                _render_text_logo(fallback_text, None, str(getattr(cfg, "text_color", "#FFFFFF")), out)
                temp_files.append(out)
                return out, "text_fallback", Image.open(out).convert("RGBA")
            raise
    try:
        img = Image.open(image_path)
        img.load()
        if img.mode not in ("RGBA", "LA", "PA"):
            img = img.convert("RGBA")
        else:
            img = img.convert("RGBA")
    except Exception as exc:
        if fallback_text:
            logger.warning("Logo watermark khong hop le (%s); dung text fallback.", exc)
            out = workdir / "_watermark_text_fallback.png"
            _render_text_logo(fallback_text, None, str(getattr(cfg, "text_color", "#FFFFFF")), out)
            temp_files.append(out)
            return out, "text_fallback", Image.open(out).convert("RGBA")
        raise WatermarkError(f"Khong doc duoc logo watermark: {exc}") from exc
    if img.width <= 0 or img.height <= 0:
        raise WatermarkError("Logo watermark co kich thuoc khong hop le.")
    return image_path, wtype or "image", img


def compute_watermark_box(cfg: Any, frame_width: int, frame_height: int, image_size: tuple[int, int]) -> dict[str, int]:
    if frame_width <= 0 or frame_height <= 0:
        raise WatermarkError("Kich thuoc video khong hop le.")
    iw, ih = image_size
    if iw <= 0 or ih <= 0:
        raise WatermarkError("Kich thuoc watermark khong hop le.")
    scale = float(getattr(cfg, "scale", 0.12) or 0.12)
    margin_percent = float(getattr(cfg, "margin_percent", 3.0) or 0.0)
    margin = int(round(min(frame_width, frame_height) * margin_percent / 100.0))
    margin = max(0, min(margin, frame_width // 4, frame_height // 4))
    max_w = max(1, frame_width - 2 * margin)
    max_h = max(1, frame_height - 2 * margin)
    target_w = max(1, int(round(frame_width * max(0.01, min(scale, 1.0)))))
    target_h = max(1, int(round(target_w * ih / iw)))
    if target_w > max_w or target_h > max_h:
        ratio = min(max_w / target_w, max_h / target_h)
        target_w = max(1, int(round(target_w * ratio)))
        target_h = max(1, int(round(target_h * ratio)))
    target_w = min(target_w, max_w)
    target_h = min(target_h, max_h)
    position = str(getattr(cfg, "position", "bottom_right") or "bottom_right").lower().strip()
    if position not in WATERMARK_POSITIONS:
        raise WatermarkError(f"watermark.position khong hop le: {position}")
    if "left" in position:
        x = margin
    elif "right" in position:
        x = frame_width - target_w - margin
    else:
        x = (frame_width - target_w) // 2
    if "top" in position:
        y = margin
    elif "bottom" in position:
        y = frame_height - target_h - margin
    else:
        y = (frame_height - target_h) // 2
    x = max(0, min(int(x), frame_width - target_w))
    y = max(0, min(int(y), frame_height - target_h))
    return {
        "x": int(x),
        "y": int(y),
        "w": int(target_w),
        "h": int(target_h),
        "margin": int(margin),
        "frame_width": int(frame_width),
        "frame_height": int(frame_height),
    }


def build_watermark_filter(cfg: Any, box: dict[str, int]) -> str:
    opacity = max(0.0, min(1.0, float(getattr(cfg, "opacity", 0.75) or 0.0)))
    start = max(0.0, float(getattr(cfg, "start_seconds", 0.0) or 0.0))
    end_raw = getattr(cfg, "end_seconds", None)
    end = float(end_raw) if end_raw is not None else None
    if start > 0 and end is not None:
        enable = f":enable='between(t,{start:.3f},{end:.3f})'"
    elif start > 0:
        enable = f":enable='gte(t,{start:.3f})'"
    elif end is not None:
        enable = f":enable='lte(t,{end:.3f})'"
    else:
        enable = ""
    opacity_s = f"{opacity:.4f}"
    return (
        f"[1:v]format=rgba,scale={box['w']}:{box['h']}:flags=lanczos,"
        f"colorchannelmixer=aa={opacity_s}[wm];"
        f"[0:v][wm]overlay=x={box['x']}:y={box['y']}:shortest=1:eof_action=repeat{enable},format=yuv420p[v]"
    )


def _frame_diff_qa(
    input_video: Path,
    output_video: Path,
    box: dict[str, int],
    cfg: Any,
    duration: float,
    logger: logging.Logger,
) -> dict[str, Any]:
    opacity = max(0.01, min(1.0, float(getattr(cfg, "opacity", 0.75) or 0.75)))
    start = max(0.0, float(getattr(cfg, "start_seconds", 0.0) or 0.0))
    end_raw = getattr(cfg, "end_seconds", None)
    end = float(end_raw) if end_raw is not None else duration
    active_end = min(duration, end)
    if active_end <= start:
        raise WatermarkError("Khoang thoi gian watermark rong so voi duration video.")
    if getattr(cfg, "end_seconds", None) is None and start == 0:
        times = [min(0.5, max(0.0, duration * 0.02)), duration * 0.5, max(0.0, duration - 0.5)]
    else:
        span = max(0.05, active_end - start)
        times = [start + span * 0.2, start + span * 0.5, min(active_end - 0.05, start + span * 0.8)]
    cap_in = cv2.VideoCapture(str(input_video))
    cap_out = cv2.VideoCapture(str(output_video))
    samples = []
    try:
        for t in times:
            cap_in.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            cap_out.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok1, src = cap_in.read()
            ok2, dst = cap_out.read()
            if not ok1 or not ok2 or src is None or dst is None:
                continue
            if src.shape != dst.shape:
                raise WatermarkError("Kich thuoc frame output khac input khi QA watermark.")
            x, y, w, h = box["x"], box["y"], box["w"], box["h"]
            diff_full = np.abs(dst.astype(np.int16) - src.astype(np.int16))
            diff_box = diff_full[y : y + h, x : x + w]
            mask = np.ones(diff_full.shape[:2], dtype=bool)
            mask[y : y + h, x : x + w] = False
            outside_mean = float(diff_full[mask].mean()) if mask.any() else 0.0
            inside_mean = float(diff_box.mean()) if diff_box.size else 0.0
            changed_fraction = float(np.mean(diff_box.max(axis=2) > 8)) if diff_box.size else 0.0
            samples.append(
                {
                    "t": round(t, 3),
                    "inside_mean_diff": round(inside_mean, 3),
                    "changed_fraction": round(changed_fraction, 4),
                    "outside_mean_diff": round(outside_mean, 3),
                }
            )
    finally:
        cap_in.release()
        cap_out.release()
    if not samples:
        raise WatermarkError("Khong doc duoc frame de QA watermark.")
    min_inside = max(0.25, 0.8 * opacity)
    min_changed = 0.002
    qa_ok = all(
        s["inside_mean_diff"] >= min_inside
        and s["changed_fraction"] >= min_changed
        and s["outside_mean_diff"] < 20.0
        for s in samples
    )
    return {
        "ok": qa_ok,
        "samples": samples,
        "thresholds": {"min_inside_mean_diff": round(min_inside, 3), "min_changed_fraction": min_changed, "max_outside_mean_diff": 20.0},
    }


def apply_watermark(
    input_video: str | Path,
    output_video: str | Path,
    cfg: Any,
    *,
    workdir: str | Path,
    logger: logging.Logger | None = None,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
    keep_workdir_clean: bool = True,
) -> dict[str, Any]:
    log = logger or logging.getLogger("cn2yt.watermark")
    input_path = Path(input_video).resolve()
    output_path = Path(output_video).resolve()
    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    if not input_path.is_file():
        raise WatermarkError(f"Khong tim thay video input: {input_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not bool(getattr(cfg, "enabled", False)):
        if input_path.resolve() != output_path.resolve():
            shutil.copy2(input_path, output_path)
        return {
            "enabled": False,
            "applied": False,
            "output_path": str(output_path),
            "qa": {"ok": True, "samples": [], "skipped": "watermark disabled"},
        }
    temp_files: list[Path] = []
    tmp_output = output_path.with_name("." + output_path.name + ".watermark.tmp.mp4")
    try:
        asset_path, source_kind, image = _prepare_asset(cfg, work, log, temp_files)
        in_probe = _probe_video(input_path, ffprobe_path)
        box = compute_watermark_box(cfg, in_probe["width"], in_probe["height"], image.size)
        graph = build_watermark_filter(cfg, box)
        command = [
            ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(input_path),
            "-loop", "1", "-framerate", f"{in_probe['fps'] or 30.0:.3f}", "-i", str(asset_path),
            "-filter_complex", graph,
            "-map", "[v]",
        ]
        if in_probe["has_audio"]:
            command.extend(["-map", "0:a:0", "-c:a", "copy"])
        command.extend(
            [
                "-c:v", "libx264", "-preset", str(getattr(cfg, "preset", "veryfast") or "veryfast"),
                "-crf", str(int(getattr(cfg, "crf", 18) or 18)),
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp_output),
            ]
        )
        log.info(
            "Render watermark: source=%s type=%s position=%s opacity=%.2f box=%sx%s+%s+%s",
            source_kind, getattr(cfg, "type", "image"), getattr(cfg, "position", "bottom_right"),
            float(getattr(cfg, "opacity", 0.75) or 0), box["w"], box["h"], box["x"], box["y"],
        )
        timeout = max(1800, int((in_probe["duration"] or 0.0) * 10) + 600)
        proc = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
        if proc.returncode != 0 or not tmp_output.is_file():
            tail = (proc.stderr or "").strip().splitlines()[-12:]
            raise WatermarkError(f"FFmpeg watermark loi (exit={proc.returncode}): {' | '.join(tail)}")
        out_probe = _probe_video(tmp_output, ffprobe_path)
        if (out_probe["width"], out_probe["height"]) != (in_probe["width"], in_probe["height"]):
            raise WatermarkError("Watermark lam thay doi do phan giai video.")
        if in_probe["duration"] > 0 and abs(out_probe["duration"] - in_probe["duration"]) > 0.5:
            raise WatermarkError(
                f"Watermark lam thay doi duration ({in_probe['duration']} -> {out_probe['duration']})."
            )
        if in_probe["has_audio"]:
            if not out_probe["has_audio"]:
                raise WatermarkError("Watermark lam mat audio stream.")
            for key in ("audio_codec", "audio_sample_rate", "audio_channels"):
                if in_probe.get(key) != out_probe.get(key):
                    raise WatermarkError(f"Watermark lam thay doi audio ({key}).")
        validation = validate_media_file(
            tmp_output, ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path,
            require_audio=bool(in_probe["has_audio"]), full_decode=True,
            timeout=max(300, int((in_probe["duration"] or 0.0) * 3) + 180), include_sha256=True,
        )
        if not validation.get("valid"):
            raise WatermarkError(f"Output watermark khong hop le: {validation.get('reason')}")
        qa = _frame_diff_qa(input_path, tmp_output, box, cfg, in_probe["duration"], log)
        if not qa.get("ok"):
            raise WatermarkError(f"Watermark visual QA that bai: {qa}")
        os.replace(tmp_output, output_path)
        result = {
            "enabled": True,
            "applied": True,
            "type": str(getattr(cfg, "type", "image")),
            "source_kind": source_kind,
            "asset_path": str(asset_path),
            "position": str(getattr(cfg, "position", "bottom_right")),
            "opacity": float(getattr(cfg, "opacity", 0.75) or 0.0),
            "scale": float(getattr(cfg, "scale", 0.12) or 0.0),
            "margin_percent": float(getattr(cfg, "margin_percent", 3.0) or 0.0),
            "start_seconds": float(getattr(cfg, "start_seconds", 0.0) or 0.0),
            "end_seconds": getattr(cfg, "end_seconds", None),
            "box": box,
            "filter": graph,
            "duration": out_probe["duration"],
            "width": out_probe["width"],
            "height": out_probe["height"],
            "fps": out_probe["fps"],
            "audio_preserved": bool(in_probe["has_audio"]),
            "output_sha256": validation.get("sha256", ""),
            "output_size_bytes": output_path.stat().st_size,
            "qa": qa,
        }
        log.info("Watermark QA OK: %s (inside_diff=%s)", output_path, [s["inside_mean_diff"] for s in qa["samples"]])
        return result
    finally:
        if tmp_output.exists():
            try:
                tmp_output.unlink()
            except OSError:
                pass
        if keep_workdir_clean:
            for path in temp_files:
                try:
                    if path.exists():
                        path.unlink()
                except OSError:
                    pass
