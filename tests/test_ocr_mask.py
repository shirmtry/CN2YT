from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from cn2yt.config import Config
from cn2yt.subtitles import (
    SubtitleSegment,
    _parse_ocr_entries,
    attach_bilingual_latin_boxes,
    build_ass_file,
    build_mask_filter_graph,
    compute_mask_boxes,
    extract_hardsub_segments,
    mask_aesthetic_warnings,
    mask_original_subtitle_and_burn,
    resolve_mask_box_modes,
    verify_burned_subtitles,
)


def make_config(tmp_path: Path, **subtitles_overrides) -> Config:
    subtitles = {
        "enabled": True,
        "mode": "hardsub",
        "ocr_sample_fps": 3,
        "target_language": "vi",
        "verify_after_burn": False,
    }
    subtitles.update(subtitles_overrides)
    raw = {
        "discovery": {"keywords": ["x"]},
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "subtitles": subtitles,
    }
    return Config.from_dict(raw)


def _make_video(
    path: Path,
    *,
    width: int = 1280,
    height: int = 800,
    frames: int = 8,
    fps: int = 10,
    color: tuple[int, int, int] = (80, 100, 120),
    noise: bool = False,
) -> Path:
    import cv2
    import numpy as np

    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height)
    )
    assert writer.isOpened()
    rng = np.random.default_rng(1234)
    for index in range(frames):
        if noise:
            frame = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
        else:
            frame = np.full((height, width, 3), color, dtype=np.uint8)
            frame[10:20, 10:20 + (index % 5)] = (10, 10, 10)
        writer.write(frame)
    writer.release()
    return path


def test_parse_ocr_entries_rejects_outside_subtitle_band() -> None:
    rect = (0, 0, 640, 360)
    band = (0, 208, 640, 360)
    raw = [
        [[[120, 250], [420, 250], [420, 290], [120, 290]], "字幕在带内", 0.95],
        [[[120, 30], [420, 30], [420, 70], [120, 70]], "背景招牌", 0.95],
    ]
    rejected: list[dict] = []
    entries = _parse_ocr_entries(
        raw, 0.7, content_rect=rect, subtitle_band=band, rejected=rejected
    )
    assert [entry["text"] for entry in entries] == ["字幕在带内"]
    assert any(item["reason"] == "outside_subtitle_band" for item in rejected)


def test_extract_filters_band_low_confidence_and_single_frame(tmp_path: Path) -> None:
    video = _make_video(tmp_path / "ocr.mp4")
    cfg = make_config(tmp_path).subtitles
    calls = {"n": 0}

    def fake_engine(_image):
        calls["n"] += 1
        result = [
            [[[100, 100], [600, 100], [600, 180], [100, 180]], "稳定字幕", 0.95],
            [[[100, -100], [600, -100], [600, -60], [100, -60]], "招牌背景", 0.95],
            [[[100, 110], [600, 110], [600, 180], [100, 180]], "低置信度", 0.3],
        ]
        if calls["n"] == 2:
            result.append(
                [[[100, 110], [600, 110], [600, 180], [100, 180]], "单帧字幕", 0.95]
            )
        return result

    segments = extract_hardsub_segments(
        video,
        config=cfg,
        engine=fake_engine,
        logger=logging.getLogger("test"),
        debug_path=tmp_path / "ocr_debug.json",
    )
    assert [segment.text_src for segment in segments] == ["稳定字幕"]
    assert segments[0].bbox is not None
    assert segments[0].bbox[1] >= 464  # band top cua 800px * (1 - 0.42)
    import json

    debug = json.loads((tmp_path / "ocr_debug.json").read_text(encoding="utf-8"))
    reasons = debug["rejected_reasons"]
    assert reasons.get("outside_subtitle_band", 0) >= 1
    assert reasons.get("low_confidence", 0) >= 1
    assert reasons.get("temporal_single_frame", 0) == 1


def test_extract_confidence_threshold_drops_all(tmp_path: Path) -> None:
    video = _make_video(tmp_path / "low.mp4", frames=5)
    cfg = make_config(tmp_path).subtitles

    def fake_engine(_image):
        return [[[[100, 100], [600, 100], [600, 180], [100, 180]], "低置信字幕", 0.5]]

    segments = extract_hardsub_segments(
        video, config=cfg, engine=fake_engine, logger=logging.getLogger("test")
    )
    assert segments == []


def test_ocr_engine_missing_falls_back_without_crash(
    tmp_path: Path, monkeypatch
) -> None:
    video = _make_video(tmp_path / "noengine.mp4", width=320, height=180, frames=3)
    cfg = make_config(tmp_path).subtitles
    monkeypatch.setattr("cn2yt.subtitles._make_engine", lambda *a, **k: None)
    segments = extract_hardsub_segments(video, config=cfg)
    assert segments == []
    verification = verify_burned_subtitles(video, [], cfg)
    assert verification["skipped"] is True
    assert verification["ok"] is True


def test_extract_rejects_persistent_offcenter_and_oversized_scene_text(
    tmp_path: Path,
) -> None:
    video = _make_video(tmp_path / "scene.mp4", width=1280, height=800, frames=9)
    cfg = make_config(tmp_path).subtitles

    def fake_engine(_image):
        return [
            [[[420, 100], [860, 100], [860, 160], [420, 160]], "稳定字幕", 0.95],
            [[[40, 100], [240, 100], [240, 150], [40, 150]], "店铺招牌", 0.95],
            [[[300, 20], [980, 20], [980, 120], [300, 120]], "巨大背景招牌", 0.95],
        ]

    segments = extract_hardsub_segments(
        video,
        config=cfg,
        engine=fake_engine,
        logger=logging.getLogger("test"),
        debug_path=tmp_path / "ocr_debug_scene.json",
    )
    assert [segment.text_src for segment in segments] == ["稳定字幕"]
    import json

    debug = json.loads(
        (tmp_path / "ocr_debug_scene.json").read_text(encoding="utf-8")
    )
    reasons = debug["rejected_reasons"]
    assert reasons.get("scene_text_not_centered", 0) >= 1
    assert reasons.get("scene_text_too_tall", 0) >= 1


def test_grammar_merge_respects_max_duration() -> None:
    from cn2yt.subtitles import merge_grammar_segments

    segments = [
        SubtitleSegment(0, 1000, "第一句", ""),
        SubtitleSegment(1200, 2200, "第二句", ""),
        SubtitleSegment(2400, 5000, "第三句", ""),
    ]
    merged = merge_grammar_segments(
        segments, max_gap_ms=400, max_chars=60, max_duration_ms=3000
    )
    assert [segment.text_src for segment in merged] == ["第一句第二句", "第三句"]
    assert merged[0].start_ms == 0
    assert merged[0].end_ms == 2200
    assert merged[1].start_ms == 2400
    assert merged[1].end_ms == 5000


def test_grammar_merge_segments_gap_and_punctuation() -> None:
    from cn2yt.subtitles import merge_grammar_segments

    segments = [
        SubtitleSegment(0, 1000, "你好吗", ""),
        SubtitleSegment(1300, 2000, "我很好", ""),
        SubtitleSegment(2050, 2600, "你呢", ""),
        SubtitleSegment(2700, 3300, "结束。", ""),
        SubtitleSegment(3400, 3900, "下一句", ""),
    ]
    merged = merge_grammar_segments(segments, max_gap_ms=400, max_chars=60)
    assert [segment.text_src for segment in merged] == [
        "你好吗我很好你呢",
        "结束。",
        "下一句",
    ]


def _make_ass_and_segment(tmp_path: Path, cfg, width: int = 640, height: int = 360) -> tuple[Path, list[SubtitleSegment]]:
    segment = SubtitleSegment(
        0, 1000, "测试字幕", "Xin chao", 0.9, bbox=[220, 250, 420, 290]
    )
    ass_path = build_ass_file(
        [segment], tmp_path / "subs.vi.ass", cfg, play_res=(width, height), margin_v=20
    )
    return ass_path, [segment]


def _fake_ffmpeg_run(captured: list[list[str]]):
    def fake_run(command, *args, **kwargs):
        captured.append(list(command))
        output = Path(command[-1])
        output.write_bytes(b"rendered")
        return subprocess.CompletedProcess(command, 0, "", "")

    return fake_run


def test_box_blur_feather_builds_soft_mask_ffmpeg_command(
    tmp_path: Path, monkeypatch
) -> None:
    video = _make_video(tmp_path / "in.mp4", width=640, height=360, frames=6)
    config = make_config(tmp_path, mask_mode="box_blur_feather")
    cfg = config.subtitles
    ass_path, segments = _make_ass_and_segment(tmp_path, cfg)
    captured: list[list[str]] = []
    script_contents: list[str] = []

    def fake_run(command, *args, **kwargs):
        captured.append(list(command))
        if "-/filter_complex" in command:
            script_path = Path(command[command.index("-/filter_complex") + 1])
            if not script_path.is_absolute():
                script_path = tmp_path / script_path
            script_contents.append(script_path.read_text(encoding="utf-8"))
        Path(command[-1]).write_bytes(b"rendered")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("cn2yt.subtitles.subprocess.run", fake_run)
    output = tmp_path / "out.mp4"
    mask_original_subtitle_and_burn(
        video,
        output,
        ass_path,
        cfg,
        segments=segments,
        content_rect=(0, 0, 640, 360),
        logger=logging.getLogger("test"),
    )
    assert output.is_file()
    command = captured[0]
    assert "-/filter_complex" in command
    assert "-filter_complex" not in command
    graph = script_contents[0]
    assert "gblur=sigma=12" in graph
    assert "alphamerge" in graph
    assert "overlay=" in graph
    assert "enable='between(t," in graph
    assert "ass=subs.vi.ass" in graph
    assert "crop=" in graph
    assert any(str(part).endswith(".png") for part in command)
    assert not list(tmp_path.glob("_mask_assets_*"))
    assert not (tmp_path / "_cn2yt_burn_filter.txt").exists()


def test_build_mask_filter_graph_mixed_modes() -> None:
    config = make_config(
        Path("."), mask_mode="auto", mask_feather_px=10, mask_blur_sigma=12
    ).subtitles
    boxes = [
        {
            "x": 10,
            "y": 20,
            "w": 100,
            "h": 40,
            "start_ms": 1000,
            "end_ms": 2000,
            "mode": "box_blur_feather",
            "_input_index": 1,
        },
        {
            "x": 200,
            "y": 20,
            "w": 100,
            "h": 40,
            "start_ms": None,
            "end_ms": None,
            "mode": "color_match",
            "_input_index": 2,
        },
    ]
    graph = build_mask_filter_graph(config, boxes, "subs.vi.ass")
    assert "split=2[base0][src0]" in graph
    assert "[src0]crop=100:40:10:20,gblur=sigma=12,format=rgba[blur0]" in graph
    assert "[blur0][1:v]alphamerge[fg0]" in graph
    assert "[m0][2:v]overlay=x=200:y=20:shortest=1[m1]" in graph
    assert graph.endswith("ass=subs.vi.ass[v]")


def test_auto_mask_color_match_when_flat_and_blur_when_busy(tmp_path: Path) -> None:
    config = make_config(tmp_path, mask_mode="auto")
    cfg = config.subtitles
    segment = SubtitleSegment(
        0, 1000, "测试字幕", "Xin chao", 0.9, bbox=[200, 120, 420, 170]
    )
    flat_video = _make_video(
        tmp_path / "flat.mp4", width=640, height=360, frames=4, noise=False
    )
    busy_video = _make_video(
        tmp_path / "busy.mp4", width=640, height=360, frames=4, noise=True
    )
    flat_boxes = resolve_mask_box_modes(
        compute_mask_boxes([segment], 640, 360, cfg, content_rect=(0, 0, 640, 360)),
        cfg,
        video_path=flat_video,
        content_rect=(0, 0, 640, 360),
        logger=logging.getLogger("test"),
    )
    assert flat_boxes[0]["mode"] == "color_match"
    assert "color_bgr" in flat_boxes[0]
    busy_boxes = resolve_mask_box_modes(
        compute_mask_boxes([segment], 640, 360, cfg, content_rect=(0, 0, 640, 360)),
        cfg,
        video_path=busy_video,
        content_rect=(0, 0, 640, 360),
        logger=logging.getLogger("test"),
    )
    assert busy_boxes[0]["mode"] == "box_blur_feather"
    assert busy_boxes[0]["variance"] > cfg.mask_auto_variance_threshold


def test_inpaint_only_runs_when_explicitly_enabled(
    tmp_path: Path, monkeypatch
) -> None:
    video = _make_video(tmp_path / "in.mp4", width=640, height=360, frames=4)
    config = make_config(tmp_path, mask_mode="auto")
    cfg = config.subtitles
    ass_path, segments = _make_ass_and_segment(tmp_path, cfg)
    captured: list[list[str]] = []
    monkeypatch.setattr("cn2yt.subtitles.subprocess.run", _fake_ffmpeg_run(captured))

    def fail_inpaint(*args, **kwargs):
        raise AssertionError("inpaint khong duoc chay khi mode auto")

    monkeypatch.setattr("cn2yt.subtitles._inpaint_video_frames", fail_inpaint)
    mask_original_subtitle_and_burn(
        video,
        tmp_path / "auto.mp4",
        ass_path,
        cfg,
        segments=segments,
        content_rect=(0, 0, 640, 360),
        logger=logging.getLogger("test"),
    )
    assert (tmp_path / "auto.mp4").is_file()

    calls: list[int] = []

    def fake_inpaint(input_path, output_path, boxes, config_arg, logger):
        calls.append(len(boxes))
        output_path.write_bytes(b"inpainted")

    monkeypatch.setattr("cn2yt.subtitles._inpaint_video_frames", fake_inpaint)
    cfg.mask_mode = "inpaint"
    mask_original_subtitle_and_burn(
        video,
        tmp_path / "inpaint.mp4",
        ass_path,
        cfg,
        segments=segments,
        content_rect=(0, 0, 640, 360),
        logger=logging.getLogger("test"),
    )
    assert calls == [1]
    assert (tmp_path / "inpaint.mp4").is_file()


def test_mask_boxes_clamped_inside_content_rect_and_max_height(tmp_path: Path) -> None:
    config = make_config(tmp_path, mask_mode="box_blur_feather")
    cfg = config.subtitles
    rect = (656, 0, 1264, 887)
    huge = SubtitleSegment(0, 1000, "大字", "Chu", 0.9, bbox=[100, 20, 1800, 860])
    boxes = compute_mask_boxes([huge], 1920, 1080, cfg, content_rect=rect)
    assert boxes
    max_height = int((rect[3] - rect[1]) * cfg.mask_clamp_max_height_ratio)
    for box in boxes:
        assert box["x"] >= rect[0]
        assert box["x"] + box["w"] <= rect[2]
        assert box["y"] >= rect[1]
        assert box["y"] + box["h"] <= rect[3]
        assert box["h"] <= max_height

    small = SubtitleSegment(0, 1000, "小字", "Chu", 0.9, bbox=[740, 760, 1180, 815])
    padded = compute_mask_boxes([small], 1920, 1080, cfg, content_rect=rect)[0]
    assert padded["x"] <= 740 - cfg.mask_bbox_padding_px
    assert padded["y"] <= 760 - cfg.mask_bbox_padding_px
    assert padded["x"] + padded["w"] >= 1180 + cfg.mask_bbox_padding_px
    assert padded["y"] + padded["h"] >= 815 + cfg.mask_bbox_padding_px


def test_mask_aesthetic_warnings(tmp_path: Path) -> None:
    cfg_black = make_config(tmp_path, mask_mode="box_black").subtitles
    cfg_feather = make_config(tmp_path, mask_mode="box_blur_feather").subtitles
    boxes = [{"x": 0, "y": 0, "w": 10, "h": 10}]
    assert any("hard edge" in warning for warning in mask_aesthetic_warnings(boxes, cfg_black))
    assert mask_aesthetic_warnings(boxes, cfg_feather) == []


def test_parse_ocr_entries_bbox_scale_and_offset_mapping() -> None:
    raw = [[[[20, 40], [220, 40], [220, 80], [20, 80]], "稳定字幕内容", 0.95]]
    entries = _parse_ocr_entries(
        raw,
        0.7,
        offset_x=100,
        offset_y=300,
        content_rect=(0, 0, 1000, 800),
        subtitle_band=(0, 300, 1000, 800),
        scale=2.0,
    )
    assert len(entries) == 1
    assert entries[0]["bbox"] == [110, 320, 210, 340]


def test_parse_ocr_entries_rejects_low_cjk_numbers_and_watermark() -> None:
    rejected: list[dict] = []
    raw = [
        [[[10, 300], [200, 300], [200, 330], [10, 330]], "12345!!!", 0.95],
        [[[10, 340], [200, 340], [200, 370], [10, 370]], "A1", 0.95],
        [[[10, 380], [200, 380], [200, 410], [10, 410]], "抖音字幕", 0.95],
        [[[10, 420], [200, 420], [200, 450], [10, 450]], "低置信字幕", 0.4],
    ]
    entries = _parse_ocr_entries(
        raw,
        0.7,
        content_rect=(0, 0, 640, 480),
        subtitle_band=(0, 200, 640, 480),
        rejected=rejected,
    )
    assert entries == []
    reasons = {item["reason"] for item in rejected}
    assert "too_few_cjk" in reasons
    assert "low_confidence" in reasons
    assert any(item["reason"] == "watermark" for item in rejected)


def test_feather_mask_png_is_grayscale_gradient_for_alphamerge(tmp_path: Path) -> None:
    import cv2

    from cn2yt.subtitles import _write_mask_png

    cfg = make_config(tmp_path, mask_mode="box_blur_feather").subtitles
    box = {"x": 0, "y": 0, "w": 80, "h": 40}
    path = tmp_path / "mask.png"
    _write_mask_png(path, box, "box_blur_feather", cfg)
    mask = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    assert mask is not None
    assert mask.ndim == 2
    assert int(mask[40 // 2, 80 // 2]) == 255
    assert int(mask[0, 0]) == 0
    assert int(mask[0, 40]) < int(mask[40 // 2, 80 // 2])


def test_color_match_mask_keeps_bgr_order_and_feather_alpha(tmp_path: Path) -> None:
    import cv2

    from cn2yt.subtitles import _write_mask_png

    cfg = make_config(tmp_path, mask_mode="color_match").subtitles
    box = {"x": 0, "y": 0, "w": 80, "h": 40, "color_bgr": [10, 20, 200]}
    path = tmp_path / "color.png"
    _write_mask_png(path, box, "color_match", cfg)
    image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    assert image is not None
    assert image.shape == (40, 80, 4)
    center = image[20, 40]
    assert (int(center[0]), int(center[1]), int(center[2])) == (10, 20, 200)
    assert int(center[3]) > 200
    assert int(image[0, 0, 3]) == 0


def test_box_black_and_box_blur_legacy_filter_generation(tmp_path: Path) -> None:
    black_cfg = make_config(tmp_path, mask_mode="box_black", mask_opacity=1.0).subtitles
    boxes = [
        {"x": 10, "y": 20, "w": 100, "h": 40, "start_ms": 1000, "end_ms": 2000}
    ]
    black_graph = build_mask_filter_graph(black_cfg, boxes, "subs.vi.ass")
    assert "drawbox=x=10:y=20:w=100:h=40:color=black@1.0:t=fill" in black_graph
    assert "ass=subs.vi.ass[v]" in black_graph

    blur_cfg = make_config(tmp_path, mask_mode="box_blur").subtitles
    blur_graph = build_mask_filter_graph(blur_cfg, boxes, "subs.vi.ass")
    assert "gblur=sigma=12" in blur_graph
    assert "alphamerge" not in blur_graph
    assert "overlay=x=10:y=20" in blur_graph


def test_box_blur_feather_mask_assets_use_system_temp_and_cleanup(
    tmp_path: Path, monkeypatch
) -> None:
    video = _make_video(tmp_path / "in.mp4", width=640, height=360, frames=6)
    config = make_config(tmp_path, mask_mode="box_blur_feather")
    cfg = config.subtitles
    ass_path, segments = _make_ass_and_segment(tmp_path, cfg)
    captured: list[list[str]] = []
    seen_png: list[Path] = []

    def fake_run(command, *args, **kwargs):
        captured.append(list(command))
        for part in command:
            if str(part).endswith(".png"):
                png = Path(str(part))
                seen_png.append(png)
                assert png.is_file()
                assert tmp_path not in png.parents
        output = Path(command[-1])
        output.write_bytes(b"rendered")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("cn2yt.subtitles.subprocess.run", fake_run)
    output = tmp_path / "out.mp4"
    mask_original_subtitle_and_burn(
        video,
        output,
        ass_path,
        cfg,
        segments=segments,
        content_rect=(0, 0, 640, 360),
        logger=logging.getLogger("test"),
    )
    assert output.is_file()
    assert seen_png
    assert all(not png.exists() for png in seen_png)


def test_mask_aesthetic_warnings_bounds_and_small_feather() -> None:
    cfg = make_config(
        Path("."), mask_mode="box_blur_feather", mask_feather_px=4
    ).subtitles
    boxes = [{"x": 0, "y": 0, "w": 100, "h": 40, "mode": "box_blur_feather"}]
    warnings = mask_aesthetic_warnings(
        boxes, cfg, content_rect=(50, 0, 640, 360)
    )
    assert any("vuot content_rect" in warning for warning in warnings)
    assert any("qua nho" in warning for warning in warnings)


def test_parse_ocr_entries_collects_stable_latin_candidates() -> None:
    rejected: list[dict] = []
    latin: list[dict] = []
    raw = [
        [[[410, 564], [870, 564], [870, 596], [410, 596]], "中文字幕", 0.95],
        [[[360, 620], [920, 620], [920, 650], [360, 650]], "Tell me he wants to be his lover", 0.95],
    ]
    entries = _parse_ocr_entries(
        raw,
        0.7,
        content_rect=(0, 0, 1280, 800),
        subtitle_band=(0, 464, 1280, 800),
        rejected=rejected,
        latin_entries=latin,
    )
    assert [entry["text"] for entry in entries] == ["中文字幕"]
    assert [entry["text"] for entry in latin] == ["Tell me he wants to be his lover"]
    assert any(item["reason"] == "too_few_cjk" for item in rejected)


def test_extract_attaches_bilingual_latin_lines_and_ignores_scene_latin(
    tmp_path: Path,
) -> None:
    video = _make_video(tmp_path / "bilingual.mp4", width=1280, height=800, frames=9)
    cfg = make_config(tmp_path).subtitles

    def fake_engine(_image):
        return [
            [[[420, 100], [860, 100], [860, 132], [420, 132]], "中文字幕", 0.96],
            [[[360, 156], [920, 156], [920, 186], [360, 186]], "Tell me he wants me", 0.95],
            [[[610, 186], [670, 186], [670, 208], [610, 208]], "to be his lover", 0.94],
            [[[40, 100], [240, 100], [240, 132], [40, 132]], "SHOP SIGN", 0.95],
        ]

    segments = extract_hardsub_segments(
        video,
        config=cfg,
        engine=fake_engine,
        logger=logging.getLogger("test"),
        debug_path=tmp_path / "ocr_debug_bilingual.json",
    )
    assert [segment.text_src for segment in segments] == ["中文字幕"]
    bbox = segments[0].bbox
    assert bbox is not None
    assert bbox[0] <= 360
    assert bbox[2] >= 920
    assert bbox[3] >= 464 + 208
    assert bbox[0] > 40
    assert cfg.ocr_temporal_min_frames == 2


def test_attach_bilingual_latin_boxes_requires_temporal_support() -> None:
    frames = []
    for index in range(3):
        entry = {
            "text": "中文字幕",
            "score": 0.95,
            "bbox": [420, 564, 860, 596],
            "x": 420.0,
            "y": 564.0,
        }
        latin = [
            {
                "text": "English subtitle",
                "score": 0.95,
                "bbox": [360, 620, 920, 650],
                "x": 360.0,
                "y": 620.0,
            }
        ]
        frames.append({"entries": [entry], "latin_entries": latin if index != 2 else []})
    attach_bilingual_latin_boxes(frames, min_frames=2)
    assert frames[0]["entries"][0]["bbox"] == [360, 564, 920, 650]
    assert frames[1]["entries"][0]["bbox"] == [360, 564, 920, 650]
    assert frames[2]["entries"][0]["bbox"] == [420, 564, 860, 596]
    assert len(frames[0].get("bilingual_boxes") or []) == 1
    assert len(frames[2].get("bilingual_boxes") or []) == 0
