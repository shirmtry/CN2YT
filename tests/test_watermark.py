from __future__ import annotations

import hashlib
import importlib.util
import logging
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

from cn2yt.config import ConfigError, WatermarkConfig
from cn2yt.errors import WatermarkError
from cn2yt.watermark import (
    apply_watermark,
    build_watermark_filter,
    compute_watermark_box,
)


def make_video(path: Path, width: int, height: int, seconds: float = 2.4) -> Path:
    raw = path.with_suffix(".raw.mp4")
    writer = cv2.VideoWriter(str(raw), cv2.VideoWriter_fourcc(*"mp4v"), 30, (width, height))
    for index in range(int(30 * seconds)):
        frame = np.full((height, width, 3), (45, 60, 90), dtype=np.uint8)
        # bottom-left red block represents an important subtitle/graphics area
        cv2.rectangle(frame, (int(width * 0.06), int(height * 0.82)), (int(width * 0.42), int(height * 0.93)), (0, 0, 255), -1)
        cv2.putText(frame, f"frame {index}", (20, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        writer.write(frame)
    writer.release()
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw),
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest", str(path),
        ],
        check=True,
    )
    raw.unlink()
    return path


def make_logo(path: Path) -> Path:
    img = Image.new("RGBA", (480, 160), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 12, 472, 148), radius=28, fill=(99, 102, 241, 220), outline=(255, 255, 255, 180), width=4)
    draw.rectangle((60, 52, 240, 108), fill=(255, 255, 255, 255))
    img.save(path, "PNG")
    return path


def audio_md5(path: Path) -> str:
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "md5", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
    return proc.stdout.strip()


def test_compute_box_respects_safe_frame_portrait_and_landscape() -> None:
    cfg = WatermarkConfig(enabled=True, position="bottom_right", scale=0.12, margin_percent=3.0)
    landscape = compute_watermark_box(cfg, 1920, 1080, (640, 200))
    portrait = compute_watermark_box(cfg, 720, 1280, (640, 200))
    for box, w, h in ((landscape, 1920, 1080), (portrait, 720, 1280)):
        assert box["x"] >= box["margin"] and box["y"] >= box["margin"]
        assert box["x"] + box["w"] <= w - box["margin"]
        assert box["y"] + box["h"] <= h - box["margin"]
        assert abs((box["w"] / box["h"]) - (640 / 200)) < 0.05
    assert landscape["w"] > portrait["w"]  # scale relative to frame width


def test_watermark_text_and_filter_window() -> None:
    cfg = WatermarkConfig(enabled=True, opacity=0.5, start_seconds=2.0, end_seconds=5.0, position="top_right")
    box = compute_watermark_box(cfg, 1280, 720, (320, 80))
    graph = build_watermark_filter(cfg, box)
    assert "colorchannelmixer=aa=0.5000" in graph
    assert "overlay=x=" in graph and "y=" in graph
    assert "enable='between(t,2.000,5.000)'" in graph
    assert "scale=" in graph and "format=rgba" in graph


@pytest.mark.parametrize("kind,width,height", [("landscape", 1280, 720), ("portrait", 720, 1280)])
def test_watermark_image_transparent_png_full_duration_and_audio(
    tmp_path: Path, kind: str, width: int, height: int
) -> None:
    video_in = make_video(tmp_path / f"{kind}_in.mp4", width, height)
    logo = make_logo(tmp_path / "logo.png")
    wm = WatermarkConfig(
        enabled=True, type="image", image_path=logo, position="bottom_right",
        opacity=0.75, scale=0.15, margin_percent=3.0, start_seconds=0.0, end_seconds=None,
    )
    output = tmp_path / f"{kind}_out.mp4"
    result = apply_watermark(video_in, output, wm, workdir=tmp_path, logger=logging.getLogger("test"))
    assert output.is_file()
    assert result["enabled"] is True and result["applied"] is True
    assert result["source_kind"] == "image"
    assert result["width"] == width and result["height"] == height
    assert abs(result["duration"] - 2.4) < 0.4
    box = result["box"]
    assert box["x"] >= 0 and box["y"] >= 0
    assert box["x"] + box["w"] <= width and box["y"] + box["h"] <= height
    assert box["margin"] >= 1
    # QA must validate actual overlay at beginning, middle and end.
    qa = result["qa"]
    assert qa["ok"] is True
    assert len(qa["samples"]) == 3
    assert all(sample["inside_mean_diff"] > 0.25 for sample in qa["samples"])
    assert all(sample["changed_fraction"] > 0.002 for sample in qa["samples"])
    # Audio stream is copied bit-for-bit.
    assert audio_md5(video_in) == audio_md5(output)
    # Existing red subtitle/graphics block remains intact outside watermark box.
    cap = cv2.VideoCapture(str(output))
    cap.set(cv2.CAP_PROP_POS_MSEC, 1200)
    ok, frame = cap.read()
    cap.release()
    assert ok and frame is not None
    pixel = frame[int(height * 0.87), int(width * 0.24)]
    assert int(pixel[2]) > 200 and int(pixel[1]) < 60 and int(pixel[0]) < 60


def test_watermark_text_fallback_when_logo_missing(tmp_path: Path) -> None:
    video_in = make_video(tmp_path / "in.mp4", 960, 540)
    wm = WatermarkConfig(
        enabled=True, type="image", image_path=tmp_path / "missing.png", text="cn2yt",
        position="bottom_right", opacity=0.8, scale=0.18,
    )
    output = tmp_path / "out.mp4"
    result = apply_watermark(video_in, output, wm, workdir=tmp_path, logger=logging.getLogger("test"))
    assert result["source_kind"] == "text_fallback"
    assert result["qa"]["ok"] is True
    assert output.is_file()


def test_watermark_text_type(tmp_path: Path) -> None:
    video_in = make_video(tmp_path / "in.mp4", 640, 360)
    wm = WatermarkConfig(enabled=True, type="text", text="cn2yt brand", position="top_left", opacity=0.9, scale=0.25)
    output = tmp_path / "out.mp4"
    result = apply_watermark(video_in, output, wm, workdir=tmp_path, logger=logging.getLogger("test"))
    assert result["source_kind"] == "text"
    assert result["qa"]["ok"] is True
    assert result["box"]["x"] <= 640 * 0.05 and result["box"]["y"] <= 360 * 0.05


def test_watermark_svg_falls_back_safely_or_uses_svg(tmp_path: Path) -> None:
    video_in = make_video(tmp_path / "in.mp4", 640, 360)
    svg = tmp_path / "logo.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="80"><rect width="200" height="80" fill="#fff"/></svg>', encoding="utf-8")
    wm = WatermarkConfig(enabled=True, type="svg", image_path=svg, text="cn2yt", opacity=0.8, scale=0.2)
    result = apply_watermark(video_in, tmp_path / "out.mp4", wm, workdir=tmp_path, logger=logging.getLogger("test"))
    assert result["source_kind"] in ("svg", "text_fallback")
    assert result["qa"]["ok"] is True
    wm_no_fallback = WatermarkConfig(enabled=True, type="svg", image_path=svg, text="", opacity=0.8)
    has_svg = importlib.util.find_spec("cairosvg") is not None
    if not has_svg:
        with pytest.raises(WatermarkError):
            apply_watermark(video_in, tmp_path / "out2.mp4", wm_no_fallback, workdir=tmp_path)


def test_watermark_disabled_is_noop(tmp_path: Path) -> None:
    video_in = make_video(tmp_path / "in.mp4", 640, 360)
    output = tmp_path / "out.mp4"
    wm = WatermarkConfig(enabled=False)
    result = apply_watermark(video_in, output, wm, workdir=tmp_path, logger=logging.getLogger("test"))
    assert result["enabled"] is False and result["applied"] is False
    assert output.is_file()
    assert hashlib.sha256(video_in.read_bytes()).hexdigest() == hashlib.sha256(output.read_bytes()).hexdigest()


def test_watermark_invalid_config_rejected() -> None:
    with pytest.raises(ConfigError):
        WatermarkConfig(position="middle_left").validate()
    with pytest.raises(ConfigError):
        WatermarkConfig(opacity=1.5).validate()
    with pytest.raises(ConfigError):
        WatermarkConfig(scale=0).validate()
    with pytest.raises(ConfigError):
        WatermarkConfig(start_seconds=5, end_seconds=2).validate()


def test_watermark_qa_fails_for_invisible_overlay(tmp_path: Path) -> None:
    video_in = make_video(tmp_path / "in.mp4", 640, 360)
    # fully transparent logo on transparent background => QA must fail, not just exit 0
    transparent = tmp_path / "transparent.png"
    Image.new("RGBA", (320, 100), (0, 0, 0, 0)).save(transparent)
    wm = WatermarkConfig(enabled=True, type="image", image_path=transparent, opacity=0.75, scale=0.2)
    with pytest.raises(WatermarkError):
        apply_watermark(video_in, tmp_path / "out.mp4", wm, workdir=tmp_path, logger=logging.getLogger("test"))
    assert not (tmp_path / "out.mp4").exists()
