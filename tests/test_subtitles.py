from __future__ import annotations

import logging
from pathlib import Path

from cn2yt.config import Config
from cn2yt.localizer import TextTranslation
from cn2yt.subtitles import (
    SubtitleSegment,
    _OcrSample,
    _group_samples,
    _parse_ocr_entries,
    build_ass_file,
    build_burn_filter,
    build_srt_file,
    compute_mask_boxes,
    compute_mask_rect,
    detect_content_rect,
    extract_hardsub_segments,
    load_segments_file,
    process_video_subtitles,
    resolve_subtitle_margin_v,
    translate_segments,
    write_segments_json,
)


def make_config(tmp_path: Path, *, enabled: bool = True, mode: str = "hardsub") -> Config:
    raw = {
        "discovery": {"keywords": ["x"]},
        "app": {
            "workdir": str(tmp_path / "work"),
            "library_dir": str(tmp_path / "library"),
        },
        "state": {"db_path": str(tmp_path / "state.sqlite3")},
        "subtitles": {
            "enabled": enabled,
            "mode": mode,
            "ocr_sample_fps": 3,
            "target_language": "vi",
            "mask_mode": "box_black",
            "mask_box_height_ratio": 0.16,
            "mask_box_bottom_margin_ratio": 0.02,
        },
    }
    return Config.from_dict(raw)


class FakeLocalizer:
    def __init__(self, translations: dict[str, str], provider: str = "tokenrouter") -> None:
        self.translations = translations
        self.provider = provider
        self.calls: list[list[str]] = []

    def translate_lines(self, texts, target_language=None):
        self.calls.append(list(texts))
        return [
            TextTranslation(
                self.translations.get(text, text),
                self.provider,
                "ok" if self.provider != "none" else "fallback_original",
                target_language or "vi",
                [],
            )
            for text in texts
        ]


def test_group_samples_and_merge_gap() -> None:
    samples = [
        _OcrSample(0, 500, "用一天时间消费乌克兰人", 0.95),
        _OcrSample(500, 600, "", 0.0),
        _OcrSample(600, 1100, "用一天时间消费乌克兰人", 0.96),
        _OcrSample(1100, 1600, "第二天我们去了基辅", 0.94),
    ]
    segments = _group_samples(samples, merge_gap_ms=180)
    assert len(segments) == 2
    assert segments[0].start_ms == 0
    assert segments[0].end_ms == 1100
    assert segments[1].text_src == "第二天我们去了基辅"


def test_translate_segments_batches_unique_text() -> None:
    segments = [
        SubtitleSegment(0, 1000, "你好"),
        SubtitleSegment(1000, 2000, "你好"),
        SubtitleSegment(2000, 3000, "世界"),
    ]
    localizer = FakeLocalizer({"你好": "Xin chào", "世界": "Thế giới"})
    result = translate_segments(segments, localizer, "vi")  # type: ignore[arg-type]
    assert localizer.calls == [["你好", "世界"]]
    assert result.provider_used == "tokenrouter"
    assert result.status == "ok"
    assert [segment.text_translated for segment in segments] == [
        "Xin chào",
        "Xin chào",
        "Thế giới",
    ]


def test_build_ass_escapes_and_times(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    segments = [
        SubtitleSegment(1000, 2500, "你好", "Xin chào {name}\\line"),
        SubtitleSegment(2500, 4000, "世界", "Thế giới\nsecond"),
    ]
    path = build_ass_file(segments, tmp_path / "subs.ass", config.subtitles)
    text = path.read_text(encoding="utf-8")
    assert "PlayResX: 1920" in text
    assert "Style: Default,Arial,48" in text
    assert "Dialogue: 0,0:00:01.00,0:00:02.50,Default" in text
    assert "Xin chào \\{name\\}\\\\line" in text
    assert "Thế giới\\Nsecond" in text


def test_build_srt_source_and_translated(tmp_path: Path) -> None:
    segments = [SubtitleSegment(1000, 2000, "你好", "Xin chào")]
    source = build_srt_file(segments, tmp_path / "zh.srt", use_translation=False)
    target = build_srt_file(segments, tmp_path / "vi.srt")
    assert "你好" in source.read_text(encoding="utf-8")
    assert "Xin chào" in target.read_text(encoding="utf-8")
    assert "00:00:01,000 --> 00:00:02,000" in target.read_text(encoding="utf-8")


def test_build_burn_filter_drawbox_and_ass(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    filter_value = build_burn_filter(config.subtitles, 1920, 1080, "subs.vi.ass")
    assert "drawbox=" in filter_value
    assert "color=black@1.0" in filter_value
    assert filter_value.endswith("ass=subs.vi.ass")
    config.subtitles.mask_mode = "none"
    assert build_burn_filter(config.subtitles, 1920, 1080, "subs.vi.ass") == "ass=subs.vi.ass"


def test_process_uses_existing_srt_and_softsub(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path, mode="softsub")
    workdir = tmp_path / "work"
    workdir.mkdir()
    video = workdir / "edited.mp4"
    video.write_bytes(b"video")
    srt = workdir / "source.zh.srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n你好\n", encoding="utf-8"
    )
    localizer = FakeLocalizer({"你好": "Xin chào"})

    def fail_extract(*args, **kwargs):
        raise AssertionError("OCR should not run when SRT exists")

    monkeypatch.setattr("cn2yt.subtitles.extract_hardsub_segments", fail_extract)
    outcome = process_video_subtitles(
        video,
        workdir,
        config,
        localizer,  # type: ignore[arg-type]
        logger=logging.getLogger("test"),
    )
    assert outcome.path == str(video)
    assert outcome.info["source"] == "srt"
    assert outcome.info["mode"] == "softsub_srt"
    assert outcome.info["segments_count"] == 1
    assert (workdir / "subs.zh.srt").is_file()
    target_srt = workdir / "subs.vi.srt"
    assert "Xin chào" in target_srt.read_text(encoding="utf-8")
    assert "你好" in (workdir / "subs.zh.srt").read_text(encoding="utf-8")


def test_process_hardsub_ocr_burns_output(tmp_path: Path, monkeypatch) -> None:
    config = make_config(tmp_path, mode="hardsub")
    workdir = tmp_path / "work"
    workdir.mkdir()
    video = workdir / "edited.mp4"
    video.write_bytes(b"video")
    segments = [SubtitleSegment(0, 1000, "你好", "", 0.9)]
    localizer = FakeLocalizer({"你好": "Xin chào"})

    monkeypatch.setattr(
        "cn2yt.subtitles.extract_hardsub_segments",
        lambda *a, **k: segments,
    )
    monkeypatch.setattr("cn2yt.subtitles._video_size", lambda path: (1920, 1080))
    burned = workdir / "edited_translated.mp4"
    burned.write_bytes(b"burned")

    def fake_burn(video_in, video_out, ass_path, cfg, **kwargs):
        assert Path(ass_path).is_file()
        return Path(video_out)

    monkeypatch.setattr("cn2yt.subtitles.mask_original_subtitle_and_burn", fake_burn)
    outcome = process_video_subtitles(
        video,
        workdir,
        config,
        localizer,  # type: ignore[arg-type]
        logger=logging.getLogger("test"),
    )
    assert outcome.path == str(burned)
    assert outcome.info["mode"] == "hardsub_ocr"
    assert outcome.info["translation_provider"] == "tokenrouter"
    assert outcome.info["translation_status"] == "ok"
    assert outcome.info["mask_mode"] == "box_black"
    assert outcome.info["segments_count"] == 1
    ass = Path(outcome.info["ass"])
    assert "Xin chào" in ass.read_text(encoding="utf-8")


def test_process_disabled_returns_original(tmp_path: Path) -> None:
    config = make_config(tmp_path, enabled=False)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    outcome = process_video_subtitles(
        video,
        tmp_path,
        config,
        FakeLocalizer({}),  # type: ignore[arg-type]
    )
    assert outcome.path == str(video)
    assert outcome.info == {"enabled": False}

def _make_vertical_padded_video(path: Path) -> None:
    import cv2
    import numpy as np

    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 5, (1920, 1080))
    assert writer.isOpened()
    for _ in range(10):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[0:887, 656:1264] = 160
        writer.write(frame)
    writer.release()


def test_vertical_padded_ocr_bbox_maps_to_content_and_masks_inside_content(tmp_path: Path) -> None:
    video = tmp_path / "vertical_padded.mp4"
    _make_vertical_padded_video(video)
    config = make_config(tmp_path)
    rect = detect_content_rect(video)
    assert abs(rect[0] - 656) <= 12
    assert abs(rect[2] - 1264) <= 12
    assert rect[1] <= 5
    assert abs(rect[3] - 887) <= 15

    # OCR runs on crop [crop_top:rect_y1, rect_x0:rect_x1]; box is in crop coords.
    full_bbox = [720, 760, 1200, 815]
    crop_top = max(rect[1], rect[3] - int((rect[3] - rect[1]) * config.subtitles.ocr_bottom_ratio))
    crop_box = [
        [full_bbox[0] - rect[0], full_bbox[1] - crop_top],
        [full_bbox[2] - rect[0], full_bbox[1] - crop_top],
        [full_bbox[2] - rect[0], full_bbox[3] - crop_top],
        [full_bbox[0] - rect[0], full_bbox[3] - crop_top],
    ]

    def fake_engine(_crop):
        return [[crop_box, "还有烧烤呢我们买了", 0.99]]

    segments = extract_hardsub_segments(
        video, config=config.subtitles, engine=fake_engine, logger=logging.getLogger("test")
    )
    assert segments
    segment = segments[0]
    assert segment.text_src == "还有烧烤呢我们买了"
    assert segment.bbox is not None
    assert abs(segment.bbox[0] - full_bbox[0]) <= 2
    assert abs(segment.bbox[1] - full_bbox[1]) <= 2
    assert abs(segment.bbox[2] - full_bbox[2]) <= 2
    assert abs(segment.bbox[3] - full_bbox[3]) <= 2

    boxes = compute_mask_boxes(
        segments, 1920, 1080, config.subtitles, content_rect=rect
    )
    assert len(boxes) == 1
    mask = boxes[0]
    assert mask["x"] >= rect[0] and mask["x"] + mask["w"] <= rect[2]
    assert mask["y"] >= rect[1] and mask["y"] + mask["h"] <= rect[3]
    assert mask["x"] <= full_bbox[0] - config.subtitles.mask_bbox_padding_px
    assert mask["y"] <= full_bbox[1] - config.subtitles.mask_bbox_padding_px
    assert mask["w"] < 900  # not the full 1920px frame / black bars

    filter_value = build_burn_filter(
        config.subtitles, 1920, 1080, "subs.vi.ass", segments=segments, content_rect=rect
    )
    assert f"drawbox=x={mask['x']}:y={mask['y']}:w={mask['w']}:h={mask['h']}" in filter_value
    assert "enable='between(t," in filter_value
    assert filter_value.endswith("ass=subs.vi.ass")


def test_ocr_entries_filter_boxes_in_black_bars() -> None:
    rect = (656, 0, 1264, 887)
    raw = [
        [[[100, 800], [300, 800], [300, 850], [100, 850]], "黑色栏里的字", 0.99],
        [[[740, 760], [1180, 760], [1180, 815], [740, 815]], "还有烧烤呢我们买了", 0.99],
    ]
    entries = _parse_ocr_entries(raw, 0.5, content_rect=rect)
    texts = [entry["text"] for entry in entries]
    assert "还有烧烤呢我们买了" in texts
    assert "黑色栏里的字" not in texts
    assert entries[0]["bbox"] == [740, 760, 1180, 815]


def test_fallback_mask_uses_content_rect_without_bbox(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    segments = [SubtitleSegment(0, 1000, "还有烧烤呢我们买了", "Còn có cả đồ nướng")]
    rect = (656, 0, 1264, 887)
    boxes = compute_mask_boxes(segments, 1920, 1080, config.subtitles, content_rect=rect)
    assert len(boxes) == 1
    box = boxes[0]
    assert box["x"] == rect[0]
    assert box["w"] == rect[2] - rect[0]
    assert box["y"] >= rect[1] and box["y"] + box["h"] <= rect[3]
    assert box["h"] == int((rect[3] - rect[1]) * config.subtitles.mask_box_height_ratio)

    filter_value = build_burn_filter(
        config.subtitles, 1920, 1080, "subs.vi.ass", segments=segments, content_rect=rect
    )
    assert "x=656" in filter_value
    assert "w=608" in filter_value
    assert "w=1920" not in filter_value
    assert "x=0:" not in filter_value

    config.subtitles.mask_use_content_rect_fallback = False
    legacy_boxes = compute_mask_boxes(
        segments, 1920, 1080, config.subtitles, content_rect=rect
    )
    legacy_y, legacy_h = compute_mask_rect(1920, 1080, config.subtitles)
    assert legacy_boxes[0]["x"] == 0
    assert legacy_boxes[0]["w"] == 1920
    assert legacy_boxes[0]["y"] == legacy_y
    assert legacy_boxes[0]["h"] == legacy_h


def test_subtitle_placement_content_bottom_vs_letterbox(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    rect = (656, 0, 1264, 887)
    margin_v, placement = resolve_subtitle_margin_v(
        config.subtitles, 1920, 1080, rect, has_mask=True
    )
    assert placement == "content_bottom"
    assert margin_v > 1080 - rect[3]
    subtitle_bottom_y = 1080 - margin_v
    assert rect[1] < subtitle_bottom_y <= rect[3]

    config.subtitles.subtitle_placement = "letterbox_bottom"
    margin_letter, placement_letter = resolve_subtitle_margin_v(
        config.subtitles, 1920, 1080, rect, has_mask=True
    )
    assert placement_letter == "letterbox_bottom"
    assert margin_letter == config.subtitles.ass_margin_v
    assert 1080 - margin_letter > rect[3]


def test_horizontal_16_9_mask_unchanged(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    rect = (0, 0, 1920, 1080)
    segments = [SubtitleSegment(0, 1000, "你好", "Xin chào")]
    boxes = compute_mask_boxes(segments, 1920, 1080, config.subtitles, content_rect=rect)
    y, box_height = compute_mask_rect(1920, 1080, config.subtitles)
    assert len(boxes) == 1
    assert boxes[0]["x"] == 0
    assert boxes[0]["w"] == 1920
    assert boxes[0]["y"] == y
    assert boxes[0]["h"] == box_height
    margin_v, placement = resolve_subtitle_margin_v(
        config.subtitles, 1920, 1080, rect, has_mask=True
    )
    assert margin_v == config.subtitles.ass_margin_v
    assert placement == "content_bottom"


def test_segments_json_roundtrip_bbox_and_union(tmp_path: Path) -> None:
    samples = [
        _OcrSample(0, 500, "你好", 0.9, [[10, 20, 50, 60]]),
        _OcrSample(500, 1000, "你好", 0.95, [[12, 22, 52, 62]]),
    ]
    segments = _group_samples(samples, merge_gap_ms=180)
    assert len(segments) == 1
    assert segments[0].bbox == [10, 20, 52, 62]
    assert segments[0].line_bboxes == [[10, 20, 50, 60], [12, 22, 52, 62]]
    path = write_segments_json(segments, tmp_path / "segments.json")
    loaded = load_segments_file(path)
    assert loaded[0].bbox == [10, 20, 52, 62]
    assert loaded[0].line_bboxes == [[10, 20, 50, 60], [12, 22, 52, 62]]


def test_sanitize_translated_text_removes_cjk_proper_nouns() -> None:
    from cn2yt.subtitles import _sanitize_translated_text
    assert _sanitize_translated_text("Cô ấy là hoa khôi của 淮朔大学, 温禾") == "Cô ấy là hoa khôi của,"
    assert _sanitize_translated_text("Xin chào bình thường") == "Xin chào bình thường"
    assert "淮" not in _sanitize_translated_text("Tên 淮朔")
