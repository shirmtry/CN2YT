from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .config import Config, SubtitlesConfig
from .errors import PipelineError
from .localizer import Localizer

WATERMARK_PATTERNS = (
    "抖音",
    "douyin",
    "tiktok",
    "剪映",
    "关注",
    "点赞",
    "评论",
    "粉丝",
    "原创",
    "@",
    "模板",
)
_NORMALIZE_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_LATINISH_RE = re.compile(r"[A-Za-z\u0400-\u04FF]")
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)


class SubtitleError(PipelineError):
    pass


@dataclass
class SubtitleSegment:
    start_ms: int
    end_ms: int
    text_src: str
    text_translated: str = ""
    confidence: float = 0.0
    effective_start_ms: int | None = None
    effective_end_ms: int | None = None
    bbox: list[int] | None = None
    line_bboxes: list[list[int]] = field(default_factory=list)
    speaker_id: str = ""
    speaker_confidence: float = 0.0
    voice_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text_src": self.text_src,
            "text_translated": self.text_translated,
            "confidence": round(self.confidence, 4),
            "effective_start_ms": self.effective_start_ms,
            "effective_end_ms": self.effective_end_ms,
            "bbox": self.bbox,
            "line_bboxes": self.line_bboxes,
            "speaker_id": self.speaker_id,
            "speaker_confidence": round(self.speaker_confidence, 4),
            "voice_id": self.voice_id,
        }


@dataclass
class SubtitleTranslation:
    provider_used: str = "none"
    status: str = "fallback_original"
    target_language: str = ""
    warnings: list[str] = field(default_factory=list)
    memory_reused: int = 0


@dataclass
class SubtitleOutcome:
    path: str
    info: dict[str, Any] = field(default_factory=dict)
    segments: list[SubtitleSegment] = field(default_factory=list)


@dataclass
class _OcrSample:
    start_ms: int
    end_ms: int
    text: str
    confidence: float
    bboxes: list[list[int]] = field(default_factory=list)


class RapidOCREngine:
    def __init__(self) -> None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise SubtitleError(
                "Thieu rapidocr-onnxruntime. Chay: pip install rapidocr-onnxruntime opencv-python numpy"
            ) from exc
        try:
            self.engine = RapidOCR(
                det_limit_type="max",
                det_limit_side_len=1280,
            )
        except Exception:
            self.engine = RapidOCR()

    def __call__(self, image: Any) -> Any:
        result, _ = self.engine(image, use_det=True, use_cls=False, use_rec=True)
        return result or []


class PaddleOCREngine:
    def __init__(self) -> None:
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise SubtitleError(
                "Thieu paddleocr. Chay: pip install paddleocr paddlepaddle"
            ) from exc
        self.engine = PaddleOCR(lang="ch", use_angle_cls=True, show_log=False)

    def __call__(self, image: Any) -> Any:
        result = self.engine.ocr(image, cls=True)
        if not result or not result[0]:
            return []
        return [
            [line[0], line[1][0], line[1][1]]
            for line in result[0]
            if line and len(line) >= 2
        ]


def _make_engine(
    config: SubtitlesConfig, logger: logging.Logger | None = None
) -> Any | None:
    log = logger or logging.getLogger("cn2yt.subtitles")
    if config.ocr_engine == "paddleocr":
        order = ["paddleocr", "rapidocr"]
    else:
        order = ["rapidocr", "paddleocr"]
    errors: list[str] = []
    for name in order:
        try:
            if name == "paddleocr":
                return PaddleOCREngine()
            return RapidOCREngine()
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            log.debug("OCR engine %s khong kha dung: %s", name, exc)
    log.warning(
        "Khong co OCR engine nao kha dung (rapidocr/paddleocr): %s. Bo qua OCR, khong crash.",
        "; ".join(errors),
    )
    return None


def _normalize_text(text: str) -> str:
    return _NORMALIZE_RE.sub("", (text or "").lower())


def _similarity(left: str, right: str) -> float:
    a = _normalize_text(left)
    b = _normalize_text(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _is_watermark(text: str) -> bool:
    lowered = text.lower()
    return any(pattern in lowered for pattern in WATERMARK_PATTERNS)


def _clean_ocr_text(text: str) -> str:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return ""
    cjk_runs = _CJK_RUN_RE.findall(cleaned)
    cjk_chars = sum(len(run) for run in cjk_runs)
    if cjk_chars < 2:
        return ""
    latinish = len(_LATINISH_RE.findall(cleaned))
    if latinish >= 5 and cjk_chars / max(len(cleaned), 1) < 0.55:
        cleaned = " ".join(cjk_runs)
    return cleaned


def _bbox_from_points(points: Any) -> list[int] | None:
    try:
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
    except (TypeError, ValueError, IndexError):
        return None
    if not xs or not ys:
        return None
    return [int(round(min(xs))), int(round(min(ys))), int(round(max(xs))), int(round(max(ys)))]


def _normalize_rect(
    width: int,
    height: int,
    content_rect: tuple[int, int, int, int] | list[int] | None,
) -> tuple[int, int, int, int]:
    if not content_rect or len(content_rect) != 4:
        return (0, 0, width, height)
    x0, y0, x1, y1 = (int(value) for value in content_rect)
    x0 = max(0, min(width - 1, x0))
    y0 = max(0, min(height - 1, y0))
    x1 = max(x0 + 1, min(width, x1))
    y1 = max(y0 + 1, min(height, y1))
    return (x0, y0, x1, y1)


def _clip_bbox(bbox: list[int], rect: tuple[int, int, int, int]) -> list[int] | None:
    x0 = max(rect[0], min(rect[2], int(bbox[0])))
    y0 = max(rect[1], min(rect[3], int(bbox[1])))
    x1 = max(rect[0], min(rect[2], int(bbox[2])))
    y1 = max(rect[1], min(rect[3], int(bbox[3])))
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0, y0, x1, y1]


def _bbox_overlap_ratio(bbox: list[int], rect: tuple[int, int, int, int]) -> float:
    area = max(0, bbox[2] - bbox[0]) * max(0, bbox[3] - bbox[1])
    if area <= 0:
        return 0.0
    clipped = _clip_bbox(bbox, rect)
    if clipped is None:
        return 0.0
    clipped_area = (clipped[2] - clipped[0]) * (clipped[3] - clipped[1])
    return clipped_area / area


def _union_bboxes(bboxes: list[list[int]] | None) -> list[int] | None:
    valid = [
        bbox
        for bbox in (bboxes or [])
        if isinstance(bbox, (list, tuple))
        and len(bbox) == 4
        and bbox[2] > bbox[0]
        and bbox[3] > bbox[1]
    ]
    if not valid:
        return None
    return [
        min(int(box[0]) for box in valid),
        min(int(box[1]) for box in valid),
        max(int(box[2]) for box in valid),
        max(int(box[3]) for box in valid),
    ]


def _latin_candidate_text(raw_text: str) -> str:
    cleaned = " ".join((raw_text or "").split())
    if not cleaned or len(cleaned) > 160:
        return ""
    if len(_LATINISH_RE.findall(cleaned)) < 2:
        return ""
    if _CJK_RUN_RE.search(cleaned):
        return ""
    if _is_watermark(cleaned):
        return ""
    return cleaned


def _parse_ocr_entries(
    result: Any,
    min_confidence: float,
    *,
    offset_x: int = 0,
    offset_y: int = 0,
    content_rect: tuple[int, int, int, int] | None = None,
    subtitle_band: tuple[int, int, int, int] | None = None,
    max_line_height: int | None = None,
    scale: float = 1.0,
    rejected: list[dict[str, Any]] | None = None,
    latin_entries: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []

    def _reject_raw(raw_text: str, score: float, bbox: list[int] | None, reason: str) -> None:
        if rejected is not None:
            rejected.append(
                {
                    "text": str(raw_text or "")[:200],
                    "score": round(float(score or 0.0), 4),
                    "bbox": bbox,
                    "reason": reason,
                }
            )

    for item in result or []:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        box, raw_text, raw_score = item[0], str(item[1]), item[2]
        try:
            score = float(raw_score)
        except (TypeError, ValueError):
            score = 0.0
        bbox = _bbox_from_points(box)
        if bbox is not None:
            if scale and abs(scale - 1.0) > 1e-6:
                bbox = [
                    int(round(bbox[0] / scale)),
                    int(round(bbox[1] / scale)),
                    int(round(bbox[2] / scale)),
                    int(round(bbox[3] / scale)),
                ]
            bbox = [
                bbox[0] + int(offset_x),
                bbox[1] + int(offset_y),
                bbox[2] + int(offset_x),
                bbox[3] + int(offset_y),
            ]
        if not raw_text.strip():
            _reject_raw(raw_text, score, bbox, "empty_text")
            continue
        if score < min_confidence:
            _reject_raw(raw_text, score, bbox, "low_confidence")
            continue
        if bbox is None:
            _reject_raw(raw_text, score, None, "missing_bbox")
            continue
        if content_rect is not None:
            if _bbox_overlap_ratio(bbox, content_rect) < 0.5:
                _reject_raw(raw_text, score, bbox, "outside_content_rect")
                continue
            clipped = _clip_bbox(bbox, content_rect)
            if clipped is None:
                _reject_raw(raw_text, score, bbox, "outside_content_rect")
                continue
            bbox = clipped
        if subtitle_band is not None:
            if _bbox_overlap_ratio(bbox, subtitle_band) < 0.5:
                _reject_raw(raw_text, score, bbox, "outside_subtitle_band")
                continue
        if max_line_height and (int(bbox[3]) - int(bbox[1])) > int(max_line_height):
            _reject_raw(raw_text, score, bbox, "line_too_tall")
            continue
        if _is_watermark(raw_text):
            _reject_raw(raw_text, score, bbox, "watermark")
            continue
        text = _clean_ocr_text(raw_text)
        if not text:
            latin_text = _latin_candidate_text(raw_text)
            if latin_entries is not None and latin_text:
                latin_entries.append(
                    {
                        "text": latin_text,
                        "score": score,
                        "bbox": bbox,
                        "x": float(bbox[0]),
                        "y": float(bbox[1]),
                    }
                )
            _reject_raw(raw_text, score, bbox, "too_few_cjk")
            continue
        entries.append(
            {
                "text": text,
                "score": score,
                "bbox": bbox,
                "x": float(bbox[0]),
                "y": float(bbox[1]),
            }
        )
    entries.sort(key=lambda entry: (entry["y"], entry["x"]))
    if latin_entries is not None:
        latin_entries.sort(key=lambda entry: (entry["y"], entry["x"]))
    return entries


def _parse_rapidocr(result: Any, min_confidence: float) -> tuple[str, float]:
    entries = _parse_ocr_entries(result, min_confidence)
    if not entries:
        return "", 0.0
    text = " ".join(str(entry["text"]) for entry in entries)
    confidence = sum(float(entry["score"]) for entry in entries) / len(entries)
    return text, confidence


def _preprocess_ocr_crop(crop: Any, config: SubtitlesConfig, scale: float = 1.0) -> Any:
    import cv2

    mode = (config.ocr_preprocess or "clahe").lower()
    image = crop
    if scale and abs(scale - 1.0) > 1e-6:
        image = cv2.resize(
            image, None, fx=float(scale), fy=float(scale), interpolation=cv2.INTER_CUBIC
        )
    if mode == "none":
        return image
    if image.ndim == 3:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    else:
        gray = image
    try:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        gray = clahe.apply(gray)
    except Exception:
        pass
    if mode == "adaptive":
        gray = cv2.adaptiveThreshold(
            gray,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            8,
        )
    try:
        gray = cv2.medianBlur(gray, 3)
    except Exception:
        pass
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def compute_subtitle_band(
    content_rect: tuple[int, int, int, int], ratio: float = 0.42
) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = (int(value) for value in content_rect)
    content_h = max(1, y1 - y0)
    clamped_ratio = min(0.9, max(0.05, float(ratio)))
    band_h = max(1, min(content_h, int(round(content_h * clamped_ratio))))
    return (x0, max(y0, y1 - band_h), x1, y1)


def detect_subtitle_band_auto(
    video_path: str | Path,
    content_rect: tuple[int, int, int, int],
    *,
    max_samples: int = 12,
) -> tuple[int, int, int, int] | None:
    import cv2
    import numpy as np

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        return None
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if frame_count <= 0:
        capture.release()
        return None
    count = max(3, min(max_samples, frame_count))
    step = max(1, frame_count // count)
    positions = [min(frame_count - 1, index * step) for index in range(count)]
    x0, y0, x1, y1 = (int(value) for value in content_rect)
    content_h = max(1, y1 - y0)
    hits = np.zeros((content_h,), dtype=np.int32)
    used = 0
    for position in positions:
        capture.set(cv2.CAP_PROP_POS_FRAMES, position)
        ok, frame = capture.read()
        if not ok or frame is None:
            continue
        crop = frame[y0:y1, x0:x1]
        if crop.size == 0:
            continue
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        target_w = 480
        scale = target_w / max(1, gray.shape[1])
        resized = cv2.resize(
            gray,
            (target_w, max(1, int(gray.shape[0] * scale))),
            interpolation=cv2.INTER_AREA,
        )
        grad = np.abs(cv2.Sobel(resized, cv2.CV_32F, 0, 1, ksize=3))
        strong = grad > 45.0
        row_density = strong.mean(axis=1)
        active = row_density > 0.01
        if active.shape[0] != content_h:
            active = np.interp(
                np.linspace(0, active.shape[0] - 1, content_h),
                np.arange(active.shape[0]),
                active.astype(np.float32),
            ) > 0.4
        hits += active.astype(np.int32)
        used += 1
    capture.release()
    if used < 2:
        return None
    frequency = hits / float(used)
    active_rows = (frequency >= 0.6).tolist()
    start_index = int(content_h * 0.45)
    window = active_rows[start_index:]
    run = _longest_true_run(window)
    fallback = compute_subtitle_band(content_rect, 0.42)
    if run is None:
        return fallback
    run_start = y0 + start_index + run[0]
    run_end = y0 + start_index + run[1]
    run_height = run_end - run_start
    if run_height < max(4, int(content_h * 0.015)) or run_height > int(content_h * 0.45):
        return fallback
    pad = max(4, int(content_h * 0.015))
    band_top = max(y0, run_start - pad)
    band_bottom = min(y1, run_end + pad)
    if band_bottom - band_top < int(content_h * 0.06):
        band_bottom = min(y1, band_top + max(1, int(content_h * 0.06)))
    max_band = max(1, int(content_h * 0.45))
    if band_bottom - band_top > max_band:
        band_top = band_bottom - max_band
    return (x0, band_top, x1, band_bottom)


def _bbox_iou(left: list[int] | None, right: list[int] | None) -> float:
    if not left or not right:
        return 0.0
    ix0 = max(int(left[0]), int(right[0]))
    iy0 = max(int(left[1]), int(right[1]))
    ix1 = min(int(left[2]), int(right[2]))
    iy1 = min(int(left[3]), int(right[3]))
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    if inter <= 0:
        return 0.0
    area_l = max(0, int(left[2]) - int(left[0])) * max(0, int(left[3]) - int(left[1]))
    area_r = max(0, int(right[2]) - int(right[0])) * max(0, int(right[3]) - int(right[1]))
    union = area_l + area_r - inter
    return inter / union if union > 0 else 0.0


def _same_text_region(
    text_a: str,
    bbox_a: list[int] | None,
    text_b: str,
    bbox_b: list[int] | None,
) -> bool:
    if _similarity(text_a, text_b) < 0.75:
        return False
    if bbox_a is None or bbox_b is None:
        return True
    if _bbox_iou(bbox_a, bbox_b) >= 0.12:
        return True
    height_a = max(1, int(bbox_a[3]) - int(bbox_a[1]))
    height_b = max(1, int(bbox_b[3]) - int(bbox_b[1]))
    center_a = (int(bbox_a[1]) + int(bbox_a[3])) / 2.0
    center_b = (int(bbox_b[1]) + int(bbox_b[3])) / 2.0
    if abs(center_a - center_b) > max(24.0, 0.6 * max(height_a, height_b)):
        return False
    width_a = max(1, int(bbox_a[2]) - int(bbox_a[0]))
    width_b = max(1, int(bbox_b[2]) - int(bbox_b[0]))
    horizontal = max(
        0, min(int(bbox_a[2]), int(bbox_b[2])) - max(int(bbox_a[0]), int(bbox_b[0]))
    )
    return horizontal / max(1, min(width_a, width_b)) >= 0.25


def apply_temporal_stability(
    frames: list[dict[str, Any]],
    min_frames: int = 2,
) -> list[dict[str, Any]]:
    total = len(frames)
    for index, frame in enumerate(frames):
        entries = frame.get("entries") or []
        if not entries:
            continue
        kept: list[dict[str, Any]] = []
        dropped: list[dict[str, Any]] = []
        for entry in entries:
            confirmed = min_frames <= 1
            if not confirmed:
                for neighbor in range(
                    max(0, index - min_frames + 1),
                    min(total, index + min_frames),
                ):
                    if neighbor == index:
                        continue
                    for other in frames[neighbor].get("entries") or []:
                        if _same_text_region(
                            str(entry.get("text") or ""),
                            entry.get("bbox"),
                            str(other.get("text") or ""),
                            other.get("bbox"),
                        ):
                            confirmed = True
                            break
                    if confirmed:
                        break
            if confirmed:
                kept.append(entry)
            else:
                dropped.append(entry)
        frame["entries"] = kept
        for entry in dropped:
            frame.setdefault("rejected", []).append(
                {
                    "text": str(entry.get("text") or "")[:200],
                    "score": round(float(entry.get("score") or 0.0), 4),
                    "bbox": entry.get("bbox"),
                    "reason": "temporal_single_frame",
                }
            )
    return frames


_STRONG_PUNCTUATION = "。！？!?；;…"


def _ends_with_strong_punctuation(text: str) -> bool:
    stripped = (text or "").strip()
    return bool(stripped) and stripped[-1] in _STRONG_PUNCTUATION


def _join_phrase_text(left: str, right: str) -> str:
    left = (left or "").strip()
    right = (right or "").strip()
    if not left:
        return right
    if not right:
        return left
    last = left[-1]
    first = right[0]
    if _CJK_RUN_RE.match(first) and (
        _CJK_RUN_RE.match(last) or last in "，。！？、,.!?:："
    ):
        return left + right
    return f"{left} {right}"


def merge_grammar_segments(
    segments: list[SubtitleSegment],
    *,
    max_gap_ms: int = 400,
    max_chars: int = 60,
    max_duration_ms: int = 3000,
) -> list[SubtitleSegment]:
    if not segments:
        return []
    merged: list[SubtitleSegment] = [segments[0]]
    for segment in segments[1:]:
        previous = merged[-1]
        gap = int(segment.start_ms) - int(previous.end_ms)
        total_chars = len(_normalize_text(previous.text_src)) + len(
            _normalize_text(segment.text_src)
        )
        combined_duration = int(segment.end_ms) - int(previous.start_ms)
        duration_ok = max_duration_ms <= 0 or combined_duration <= int(
            max_duration_ms
        )
        if (
            gap <= int(max_gap_ms)
            and total_chars <= int(max_chars)
            and duration_ok
            and not _ends_with_strong_punctuation(previous.text_src)
            and not _ends_with_strong_punctuation(segment.text_src)
        ):
            previous.end_ms = max(previous.end_ms, segment.end_ms)
            previous.text_src = _join_phrase_text(previous.text_src, segment.text_src)
            if segment.confidence > previous.confidence:
                previous.confidence = segment.confidence
            boxes: list[list[int]] = []
            if segment.bbox:
                boxes.append(segment.bbox)
            boxes.extend(segment.line_bboxes)
            _merge_segment_boxes(previous, boxes)
            continue
        merged.append(segment)
    return merged


def _refine_small_entries(
    engine: Any,
    crop: Any,
    entries: list[dict[str, Any]],
    *,
    crop_x0: int,
    crop_y0: int,
    rect: tuple[int, int, int, int],
    band: tuple[int, int, int, int] | None,
    config: SubtitlesConfig,
    rejected: list[dict[str, Any]],
    log: logging.Logger,
) -> list[dict[str, Any]]:
    if not entries:
        return entries
    min_height = int(config.ocr_upscale_min_height_px or 0)
    if min_height <= 0:
        return entries

    crop_h, crop_w = crop.shape[:2]
    refined_entries: list[dict[str, Any]] = []
    for entry in entries:
        bbox = entry.get("bbox")
        if not bbox:
            refined_entries.append(entry)
            continue
        height = int(bbox[3]) - int(bbox[1])
        if height >= min_height or height <= 0:
            refined_entries.append(entry)
            continue
        factor = min(3.0, max(2.0, min_height / float(height)))
        local_x0 = max(0, int(bbox[0]) - crop_x0 - 8)
        local_y0 = max(0, int(bbox[1]) - crop_y0 - 6)
        local_x1 = min(crop_w, int(bbox[2]) - crop_x0 + 8)
        local_y1 = min(crop_h, int(bbox[3]) - crop_y0 + 6)
        if local_x1 <= local_x0 or local_y1 <= local_y0:
            refined_entries.append(entry)
            continue
        try:
            small_crop = crop[local_y0:local_y1, local_x0:local_x1]
            processed = _preprocess_ocr_crop(
                small_crop, config, scale=min(3.0, factor)
            )
            raw_small = engine(processed)
            small_entries = _parse_ocr_entries(
                raw_small,
                float(config.ocr_min_confidence),
                offset_x=crop_x0 + local_x0,
                offset_y=crop_y0 + local_y0,
                content_rect=rect,
                subtitle_band=band,
                max_line_height=int(
                    max(1, rect[3] - rect[1]) * config.ocr_max_line_height_ratio
                ),
                scale=min(3.0, factor),
                rejected=rejected,
            )
        except Exception as exc:
            log.debug("OCR refine chu nho loi: %s", exc)
            refined_entries.append(entry)
            continue
        if not small_entries:
            refined_entries.append(entry)
            continue
        best = max(small_entries, key=lambda item: float(item.get("score") or 0.0))
        if float(best.get("score") or 0.0) >= float(entry.get("score") or 0.0) - 0.01:
            updated = dict(entry)
            updated["text"] = best["text"]
            updated["score"] = max(float(entry.get("score") or 0.0), float(best["score"]))
            refined_entries.append(updated)
        else:
            refined_entries.append(entry)
    return refined_entries


def _longest_true_run(mask: Any) -> tuple[int, int] | None:
    best: tuple[int, int] | None = None
    start: int | None = None
    for index, value in enumerate(mask):
        if value and start is None:
            start = index
        elif not value and start is not None:
            if best is None or index - start > best[1] - best[0]:
                best = (start, index)
            start = None
    if start is not None and (best is None or len(mask) - start > best[1] - best[0]):
        best = (start, len(mask))
    return best


def detect_content_rect(
    video_path: str | Path,
    *,
    max_samples: int = 8,
    threshold: int = 16,
    min_fraction: float = 0.01,
) -> tuple[int, int, int, int]:
    import cv2
    import numpy as np

    video = Path(video_path)
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise SubtitleError(f"Khong mo duoc video de detect content rect: {video}")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if width <= 0 or height <= 0:
        capture.release()
        raise SubtitleError(f"Khong doc duoc kich thuoc video: {video}")
    if frame_count > 1 and max_samples > 1:
        step = max(1, (frame_count - 1) // (max_samples - 1))
        positions = list(range(0, frame_count, step))[:max_samples]
    else:
        positions = [0]
    union_mask = np.zeros((height, width), dtype=bool)
    for position in positions:
        capture.set(cv2.CAP_PROP_POS_FRAMES, position)
        ok, frame = capture.read()
        if not ok or frame is None:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        union_mask |= gray > threshold
    capture.release()
    if not union_mask.any():
        return (0, 0, width, height)
    col_has = union_mask.mean(axis=0) >= min_fraction
    row_has = union_mask.mean(axis=1) >= min_fraction
    col_run = _longest_true_run(col_has.tolist())
    row_run = _longest_true_run(row_has.tolist())
    if col_run is None or row_run is None:
        return (0, 0, width, height)
    x0, x1 = col_run
    y0, y1 = row_run
    if (x1 - x0) < width * 0.1 or (y1 - y0) < height * 0.1:
        return (0, 0, width, height)
    return (int(x0), int(y0), int(x1), int(y1))


def _merge_segment_boxes(segment: SubtitleSegment, bboxes: list[list[int]] | None) -> None:
    if not bboxes:
        return
    valid = [
        list(box)
        for box in bboxes
        if isinstance(box, (list, tuple))
        and len(box) == 4
        and box[2] > box[0]
        and box[3] > box[1]
    ]
    if not valid:
        return
    segment.bbox = _union_bboxes([segment.bbox, *valid]) if segment.bbox else _union_bboxes(valid)
    for box in valid:
        if box not in segment.line_bboxes and len(segment.line_bboxes) < 64:
            segment.line_bboxes.append(box)


def _group_samples(samples: list[_OcrSample], merge_gap_ms: int) -> list[SubtitleSegment]:
    raw: list[SubtitleSegment] = []
    current: SubtitleSegment | None = None
    for sample in samples:
        if not sample.text.strip():
            if current is not None:
                raw.append(current)
                current = None
            continue
        if current is not None and _similarity(current.text_src, sample.text) >= 0.75:
            current.end_ms = max(current.end_ms, sample.end_ms)
            if sample.confidence > current.confidence:
                current.text_src = sample.text
                current.confidence = sample.confidence
            _merge_segment_boxes(current, sample.bboxes)
        else:
            if current is not None:
                raw.append(current)
            current = SubtitleSegment(
                start_ms=sample.start_ms,
                end_ms=sample.end_ms,
                text_src=sample.text,
                confidence=sample.confidence,
            )
            _merge_segment_boxes(current, sample.bboxes)
    if current is not None:
        raw.append(current)

    merged: list[SubtitleSegment] = []
    for segment in raw:
        if (
            merged
            and segment.start_ms - merged[-1].end_ms <= merge_gap_ms
            and _similarity(merged[-1].text_src, segment.text_src) >= 0.7
        ):
            merged[-1].end_ms = max(merged[-1].end_ms, segment.end_ms)
            if segment.confidence > merged[-1].confidence:
                merged[-1].text_src = segment.text_src
                merged[-1].confidence = segment.confidence
            _merge_segment_boxes(merged[-1], [segment.bbox] if segment.bbox else [])
            continue
        merged.append(segment)
    return [
        segment
        for segment in merged
        if segment.end_ms > segment.start_ms
        and segment.end_ms - segment.start_ms >= 250
        and len(_NORMALIZE_RE.sub("", segment.text_src)) >= 2
    ]


def _group_entries_into_lines(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    ordered = sorted(
        entries,
        key=lambda entry: (
            (entry["bbox"][1] + entry["bbox"][3]) / 2.0,
            entry["bbox"][0],
        ),
    )
    for entry in ordered:
        bbox = entry["bbox"]
        height = max(1, int(bbox[3]) - int(bbox[1]))
        center_y = (int(bbox[1]) + int(bbox[3])) / 2.0
        placed = False
        for group in groups:
            other = group["bbox"]
            other_h = max(1, int(other[3]) - int(other[1]))
            other_cy = (int(other[1]) + int(other[3])) / 2.0
            horizontal_gap = max(
                0.0,
                float(
                    max(int(bbox[0]), int(other[0]))
                    - min(int(bbox[2]), int(other[2]))
                ),
            )
            if (
                abs(center_y - other_cy) <= max(
                    6.0, 0.45 * min(height, other_h)
                )
                and horizontal_gap <= max(30.0, 2.5 * min(height, other_h))
            ):
                group["bbox"] = _union_bboxes([other, bbox]) or list(bbox)
                group["entries"].append(entry)
                placed = True
                break
        if not placed:
            groups.append({"bbox": list(bbox), "entries": [entry]})
    return groups


def filter_scene_text_geometry(
    frames: list[dict[str, Any]],
    content_rect: tuple[int, int, int, int],
    *,
    logger: logging.Logger | None = None,
) -> list[dict[str, Any]]:
    """Loai bo text canh nen (bien hieu/bang hieu) khong khop hinh hoc subtitle.

    Subtitle hardsub thuong nam tren mot tuyen ngang/chieu cao on dinh;
    text canh nen lech tam hoac cao dot bien se bi loai.
    """
    import statistics

    log = logger or logging.getLogger("cn2yt.subtitles")
    all_groups: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for frame in frames:
        entries = [
            entry
            for entry in (frame.get("entries") or [])
            if entry.get("bbox") and len(entry["bbox"]) == 4
        ]
        if not entries:
            continue
        for group in _group_entries_into_lines(entries):
            all_groups.append((frame, group))
    if len(all_groups) < 3:
        return frames
    centers_x: list[float] = []
    centers_y: list[float] = []
    heights: list[float] = []
    for _, group in all_groups:
        bbox = group["bbox"]
        centers_x.append((bbox[0] + bbox[2]) / 2.0)
        centers_y.append((bbox[1] + bbox[3]) / 2.0)
        heights.append(float(max(1, bbox[3] - bbox[1])))
    median_x = statistics.median(centers_x)
    median_y = statistics.median(centers_y)
    median_h = statistics.median(heights)
    if median_h <= 0:
        return frames
    content_w = max(1, content_rect[2] - content_rect[0])
    content_h = max(1, content_rect[3] - content_rect[1])
    x_tolerance = max(60.0, content_w * 0.12)
    y_tolerance = max(56.0, content_h * 0.08)
    max_height = median_h * 1.45 + 4.0
    dropped_entries = 0
    for frame, group in all_groups:
        bbox = group["bbox"]
        center_x = (bbox[0] + bbox[2]) / 2.0
        center_y = (bbox[1] + bbox[3]) / 2.0
        height = float(max(1, bbox[3] - bbox[1]))
        outlier_reason = ""
        if abs(center_x - median_x) > x_tolerance:
            outlier_reason = "scene_text_not_centered"
        elif abs(center_y - median_y) > y_tolerance:
            outlier_reason = "scene_text_position"
        elif height > max_height:
            outlier_reason = "scene_text_too_tall"
        if not outlier_reason:
            continue
        for entry in group["entries"]:
            try:
                frame["entries"].remove(entry)
            except ValueError:
                continue
            dropped_entries += 1
            frame.setdefault("rejected", []).append(
                {
                    "text": str(entry.get("text") or "")[:200],
                    "score": round(float(entry.get("score") or 0.0), 4),
                    "bbox": entry.get("bbox"),
                    "reason": outlier_reason,
                }
            )
    if dropped_entries:
        log.info(
            "OCR loc bo %s entry text canh nen (median h=%.0f, cx=%.0f).",
            dropped_entries,
            median_h,
            median_x,
        )
    return frames


def _adjacent_subtitle_line(
    first: list[int], second: list[int], min_height: float
) -> bool:
    overlap_allow = -0.4 * max(1.0, min_height)
    limit = max(8.0, 1.2 * max(1.0, min_height) + 4.0)
    gap_below = int(second[1]) - int(first[3])
    gap_above = int(first[1]) - int(second[3])
    return (overlap_allow <= gap_below <= limit) or (
        overlap_allow <= gap_above <= limit
    )


def attach_bilingual_latin_boxes(
    frames: list[dict[str, Any]],
    *,
    min_frames: int = 2,
    logger: logging.Logger | None = None,
) -> list[dict[str, Any]]:
    """Gom cac dong Latin cung cum phu de (hardsub song ngu) vao bbox CJK.

    Chi nhan cac dong Latin nam sat tren/duoi dong CJK, cung truc ngang va on
    dinh theo thoi gian; nho vay mask che ca ban dich goc ma khong quet bien
    hieu/canh nen o xa.
    """
    log = logger or logging.getLogger("cn2yt.subtitles")
    anchored: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for index, frame in enumerate(frames):
        entries = frame.get("entries") or []
        latin_entries = frame.get("latin_entries") or []
        if not entries or not latin_entries:
            continue
        for entry in entries:
            cbbox = entry.get("bbox")
            if not cbbox or len(cbbox) != 4:
                continue
            cw = max(1.0, float(cbbox[2] - cbbox[0]))
            ch = max(1.0, float(cbbox[3] - cbbox[1]))
            ccx = (float(cbbox[0]) + float(cbbox[2])) / 2.0
            accepted: list[dict[str, Any]] = []
            stack: list[list[int]] = [list(cbbox)]
            remaining = [
                candidate
                for candidate in latin_entries
                if candidate.get("bbox") and len(candidate["bbox"]) == 4
            ]
            while remaining and len(accepted) < 4:
                matched: dict[str, Any] | None = None
                for candidate in remaining:
                    lbbox = candidate["bbox"]
                    lw = max(1.0, float(lbbox[2] - lbbox[0]))
                    lh = max(1.0, float(lbbox[3] - lbbox[1]))
                    if lh < max(6.0, 0.45 * ch) or lh > 1.9 * ch:
                        continue
                    lcx = (float(lbbox[0]) + float(lbbox[2])) / 2.0
                    if abs(lcx - ccx) > max(40.0, 0.25 * max(cw, lw)):
                        continue
                    if not any(
                        _adjacent_subtitle_line(box, lbbox, min(ch, lh))
                        for box in stack
                    ):
                        continue
                    union = _union_bboxes([*stack, lbbox])
                    if union is None:
                        continue
                    if float(union[3] - union[1]) > max(4.2 * ch, 140.0):
                        continue
                    matched = candidate
                    break
                if matched is None:
                    break
                accepted.append(matched)
                stack.append(list(matched["bbox"]))
                remaining.remove(matched)
            for candidate in accepted:
                anchored.append((index, entry, candidate))
    if not anchored:
        return frames

    def _same_candidate(left: dict[str, Any], right: dict[str, Any]) -> bool:
        if _bbox_iou(left.get("bbox"), right.get("bbox")) < 0.45:
            return False
        return _similarity(str(left.get("text") or ""), str(right.get("text") or "")) >= 0.6

    required_frames = max(1, int(min_frames))
    attached = 0
    seen: set[tuple[int, int, tuple[int, ...]]] = set()
    for frame_index, entry, candidate in anchored:
        if required_frames <= 1:
            supported = True
        else:
            support_frames = {frame_index}
            for other_index, _, other_candidate in anchored:
                if other_index in support_frames:
                    continue
                if _same_candidate(candidate, other_candidate):
                    support_frames.add(other_index)
            supported = len(support_frames) >= required_frames
        if not supported:
            continue
        key = (frame_index, id(entry), tuple(int(value) for value in candidate["bbox"]))
        if key in seen:
            continue
        seen.add(key)
        union = _union_bboxes([entry.get("bbox"), candidate["bbox"]])
        if union is None:
            continue
        entry["bbox"] = union
        entry["x"] = float(union[0])
        entry["y"] = float(union[1])
        frame = frames[frame_index]
        frame.setdefault("bilingual_boxes", []).append(
            {
                "text": str(candidate.get("text") or "")[:200],
                "score": round(float(candidate.get("score") or 0.0), 4),
                "bbox": candidate["bbox"],
            }
        )
        attached += 1
    if attached:
        log.info(
            "OCR gom %s dong Latin song ngu vao mask (%s cum).",
            attached,
            len({(frame_index, id(entry)) for frame_index, entry, _ in anchored}),
        )
    return frames


def extract_hardsub_segments(
    video_path: str | Path,
    region: str = "bottom",
    lang: str = "ch",
    *,
    config: SubtitlesConfig | None = None,
    logger: logging.Logger | None = None,
    engine: Any | None = None,
    debug_path: str | Path | None = None,
) -> list[SubtitleSegment]:
    import cv2

    cfg = config or SubtitlesConfig(enabled=True)
    log = (logger or logging.getLogger("cn2yt.subtitles")).getChild("ocr")
    video = Path(video_path)
    if not video.is_file():
        raise SubtitleError(f"Khong thay video: {video}")
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise SubtitleError(f"Khong mo duoc video: {video}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration_ms = int(frame_count / fps * 1000) if frame_count else 0
    interval_ms = max(1, int(1000 / cfg.ocr_sample_fps))
    capture.release()
    try:
        content_rect = detect_content_rect(video)
    except SubtitleError:
        content_rect = (0, 0, width, height)
    cx0, cy0, cx1, cy1 = content_rect
    content_h = max(1, cy1 - cy0)
    ocr_mode = (cfg.ocr_mode or "subtitle_only").lower()
    subtitle_only = ocr_mode != "full_frame"
    band = compute_subtitle_band(content_rect, cfg.subtitle_band_ratio)
    if subtitle_only and (cfg.ocr_band_mode or "ratio").lower() == "auto":
        auto_band = detect_subtitle_band_auto(video, content_rect)
        if auto_band is not None:
            band = auto_band
    if subtitle_only:
        crop_x0, crop_y0, crop_x1, crop_y1 = band
    else:
        crop_x0, crop_y0, crop_x1, crop_y1 = content_rect
    debug_output = (
        Path(debug_path)
        if debug_path is not None
        else video.parent / "ocr_debug.json"
    )
    debug_payload: dict[str, Any] = {
        "video": video.name,
        "ocr_mode": ocr_mode,
        "ocr_band_mode": (cfg.ocr_band_mode or "ratio").lower(),
        "engine": cfg.ocr_engine,
        "content_rect": list(content_rect),
        "subtitle_band": list(band),
        "box_ocr_rect": [crop_x0, crop_y0, crop_x1, crop_y1],
        "min_confidence": cfg.ocr_min_confidence,
        "temporal_min_frames": cfg.ocr_temporal_min_frames,
        "frames": [],
        "rejected_reasons": {},
        "segments": [],
    }
    if engine is None:
        engine = _make_engine(cfg, log)
        if engine is None:
            debug_payload["error"] = "ocr_engine_unavailable"
            if cfg.ocr_debug:
                _write_ocr_debug(debug_output, debug_payload)
            return []
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise SubtitleError(f"Khong mo duoc video: {video}")
    log.info(
        "OCR %s: %.1fs, %sx%s, content=%sx%s+%s+%s, sample=%sfps, mode=%s, band=%s, engine=%s",
        video.name,
        duration_ms / 1000,
        width,
        height,
        cx1 - cx0,
        cy1 - cy0,
        cx0,
        cy0,
        cfg.ocr_sample_fps,
        ocr_mode,
        band if subtitle_only else None,
        cfg.ocr_engine,
    )

    base_scale = 1.0
    if content_h <= 720 or (crop_y1 - crop_y0) < 180:
        base_scale = min(2.0, max(1.5, float(cfg.ocr_upscale_factor or 1.5)))
    max_line_height = max(12, int(content_h * cfg.ocr_max_line_height_ratio))

    frames: list[dict[str, Any]] = []
    next_sample = 0.0
    frame_index = 0
    next_progress_pct = 10
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        timestamp = frame_index * 1000.0 / fps
        if timestamp + 1.0 < next_sample:
            frame_index += 1
            continue
        crop = frame[crop_y0:crop_y1, crop_x0:crop_x1]
        rejected: list[dict[str, Any]] = []
        latin_entries: list[dict[str, Any]] = []
        raw = []
        if crop.size:
            try:
                processed = _preprocess_ocr_crop(crop, cfg, scale=base_scale)
                raw = engine(processed)
            except Exception as exc:
                log.warning("OCR loi tai %.2fs: %s", timestamp / 1000, exc)
                rejected.append(
                    {
                        "text": "",
                        "score": 0.0,
                        "bbox": None,
                        "reason": f"engine_error: {str(exc)[:120]}",
                    }
                )
                raw = []
        entries = _parse_ocr_entries(
            raw,
            cfg.ocr_min_confidence,
            offset_x=crop_x0,
            offset_y=crop_y0,
            content_rect=content_rect,
            subtitle_band=band if subtitle_only else None,
            max_line_height=max_line_height,
            scale=base_scale,
            rejected=rejected,
            latin_entries=latin_entries,
        )
        if entries and cfg.ocr_upscale_min_height_px > 0:
            entries = _refine_small_entries(
                engine,
                crop,
                entries,
                crop_x0=crop_x0,
                crop_y0=crop_y0,
                rect=content_rect,
                band=band if subtitle_only else None,
                config=cfg,
                rejected=rejected,
                log=log,
            )
        end_ms = min(
            int(timestamp + interval_ms),
            duration_ms or int(timestamp + interval_ms),
        )
        frames.append(
            {
                "time_ms": int(timestamp),
                "end_ms": end_ms,
                "entries": entries,
                "rejected": rejected,
                "latin_entries": latin_entries,
            }
        )
        if entries:
            log.debug(
                "OCR %.2fs conf=%.3f text=%s",
                timestamp / 1000,
                sum(float(item["score"]) for item in entries) / len(entries),
                " ".join(str(item["text"]) for item in entries),
            )
        expected_total = max(1, int(math.ceil((duration_ms or 0) / interval_ms))) if duration_ms else 0
        if expected_total:
            pct = min(100, int(len(frames) * 100 / expected_total))
            if pct >= next_progress_pct:
                log.info(
                    "OCR tien do: %s%% (%s/%s mau)",
                    pct,
                    len(frames),
                    expected_total,
                )
                next_progress_pct = (pct // 10 + 1) * 10
        next_sample += interval_ms
        frame_index += 1
    capture.release()

    apply_temporal_stability(frames, min_frames=cfg.ocr_temporal_min_frames)
    filter_scene_text_geometry(
        frames, content_rect, logger=log
    )
    attach_bilingual_latin_boxes(
        frames,
        min_frames=max(1, int(cfg.ocr_temporal_min_frames)),
        logger=log,
    )

    samples: list[_OcrSample] = []
    for item in frames:
        valid_entries = item.get("entries") or []
        text = " ".join(str(entry["text"]) for entry in valid_entries)
        confidence = (
            sum(float(entry["score"]) for entry in valid_entries) / len(valid_entries)
            if valid_entries
            else 0.0
        )
        bboxes = [entry["bbox"] for entry in valid_entries if entry.get("bbox")]
        samples.append(
            _OcrSample(
                int(item["time_ms"]),
                int(item["end_ms"]),
                text,
                confidence,
                bboxes,
            )
        )
    segments = _group_samples(samples, cfg.merge_gap_ms)
    if cfg.phrase_merge_enabled:
        segments = merge_grammar_segments(
            segments,
            max_gap_ms=cfg.phrase_merge_gap_ms,
            max_chars=cfg.phrase_max_chars,
            max_duration_ms=cfg.phrase_merge_max_duration_ms,
        )
    log.info(
        "OCR xong: %s segment, %s segment co bbox",
        len(segments),
        sum(1 for segment in segments if segment.bbox),
    )
    if cfg.ocr_debug:
        reason_counts: dict[str, int] = {}
        for item in frames:
            for rejected_item in item.get("rejected") or []:
                reason = str(rejected_item.get("reason") or "unknown")
                reason_counts[reason] = reason_counts.get(reason, 0) + 1
        debug_payload["frames"] = frames
        debug_payload["rejected_reasons"] = reason_counts
        debug_payload["segments"] = [segment.as_dict() for segment in segments]
        _write_ocr_debug(debug_output, debug_payload)
    return segments


def _write_ocr_debug(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def parse_srt_file(path: Path) -> list[SubtitleSegment]:
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    segments: list[SubtitleSegment] = []
    for block in re.split(r"\r?\n\s*\r?\n", text.strip()):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        time_line = next((line for line in lines if "-->" in line), "")
        match = _SRT_TIME_RE.search(time_line)
        if not match:
            continue
        groups = [int(value) for value in match.groups()]
        start = ((groups[0] * 60 + groups[1]) * 60 + groups[2]) * 1000 + groups[3]
        end = ((groups[4] * 60 + groups[5]) * 60 + groups[6]) * 1000 + groups[7]
        text_lines = [line for line in lines if line != time_line and not line.isdigit()]
        content = " ".join(text_lines).strip()
        if not content:
            continue
        segments.append(SubtitleSegment(start, end, content))
    return segments


def _sanitize_translated_text(text: str) -> str:
    value = str(text or "")
    if not _CJK_RUN_RE.search(value):
        return value
    cleaned = _CJK_RUN_RE.sub("", value)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"([,;:])\s*([,.;:!?])", r"\2", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned or "…"


def _translate_lines_compat(
    localizer: Localizer,
    lines: list[str],
    target_language: str,
    *,
    cache_dir: Path | None = None,
):
    try:
        return localizer.translate_lines(
            lines, target_language, cache_dir=cache_dir
        )
    except TypeError:
        return localizer.translate_lines(lines, target_language)


def translate_segments(
    segments: list[SubtitleSegment],
    localizer: Localizer,
    target_language: str,
    *,
    cache_dir: Path | None = None,
    logger: logging.Logger | None = None,
) -> SubtitleTranslation:
    log = (logger or logging.getLogger("cn2yt.subtitles")).getChild("translate")
    unique: list[str] = []
    mapping: dict[str, str] = {}
    for segment in segments:
        source = segment.text_src.strip()
        if not source:
            continue
        if source not in mapping:
            mapping[source] = ""
            unique.append(source)
    if not unique:
        return SubtitleTranslation("none", "no_segments", target_language, [])
    results = _translate_lines_compat(
        localizer, unique, target_language, cache_dir=cache_dir
    )
    providers: list[str] = []
    statuses: list[str] = []
    warnings: list[str] = []
    for source, result in zip(unique, results):
        mapping[source] = _sanitize_translated_text(result.text)
        providers.append(result.provider_used)
        statuses.append(result.status)
        warnings.extend(result.warnings)
    for segment in segments:
        segment.text_translated = mapping.get(segment.text_src.strip(), segment.text_translated)
    provider_used = providers[0] if providers and len(set(providers)) == 1 else "+".join(
        sorted(set(providers))
    )
    status = "ok" if statuses and all(value == "ok" for value in statuses) else "fallback_original"
    log.info(
        "Dich phu de: %s segment, provider=%s, status=%s",
        len(segments),
        provider_used,
        status,
    )
    return SubtitleTranslation(provider_used, status, target_language, warnings)


def _memory_key(text: str) -> str:
    return _normalize_text(text)


def _memory_match(
    source: str,
    memory: list[tuple[str, str, str]],
    *,
    min_similarity: float = 0.95,
) -> str:
    key = _memory_key(source)
    if not key:
        return ""
    for candidate_key, candidate_source, translation in memory:
        if candidate_key == key and translation:
            return translation
    best_score = 0.0
    best_translation = ""
    for candidate_key, candidate_source, translation in memory:
        if not candidate_key or not translation:
            continue
        length_ratio = min(len(key), len(candidate_key)) / max(
            len(key), len(candidate_key)
        )
        if length_ratio < 0.8:
            continue
        score = SequenceMatcher(None, key, candidate_key).ratio()
        if score > best_score:
            best_score = score
            best_translation = translation
    if best_score >= min_similarity:
        return best_translation
    return ""


def translate_segments_with_memory(
    segments: list[SubtitleSegment],
    localizer: Localizer,
    target_language: str,
    *,
    memory_segments: list[SubtitleSegment] | None = None,
    min_similarity: float = 0.95,
    cache_dir: Path | None = None,
    logger: logging.Logger | None = None,
) -> SubtitleTranslation:
    """Dich segment, tai su dung ban dich cu chi khi trung khop hoac rat giong.

    Khong tai su dung theo fuzzy similarity thap; segment moi/thay doi duoc
    dich qua Localizer nhu binh thuong.
    """
    log = (logger or logging.getLogger("cn2yt.subtitles")).getChild("translate")
    unique: list[str] = []
    mapping: dict[str, str] = {}
    memory: list[tuple[str, str, str]] = []
    for old in memory_segments or []:
        old_source = (old.text_src or "").strip()
        old_translation = (old.text_translated or "").strip()
        if not old_source or not old_translation:
            continue
        if _normalize_text(old_source) == _normalize_text(old_translation):
            continue
        memory.append(
            (_memory_key(old_source), old_source, old_translation)
        )
    reused_sources: set[str] = set()
    for segment in segments:
        source = segment.text_src.strip()
        if not source:
            continue
        reused = _memory_match(source, memory, min_similarity=min_similarity)
        if reused:
            mapping[source] = reused
            if source not in reused_sources:
                reused_sources.add(source)
                log.info("Tai su dung ban dich memory: %r -> %r", source, reused)
            continue
        if source not in mapping:
            mapping[source] = ""
            unique.append(source)
    if not unique:
        for segment in segments:
            key = segment.text_src.strip()
            if key and mapping.get(key):
                segment.text_translated = mapping[key]
        reused_segments = sum(
            1
            for segment in segments
            if segment.text_src.strip() in mapping and mapping[segment.text_src.strip()]
        )
        if not mapping:
            return SubtitleTranslation("none", "no_segments", target_language, [])
        log.info(
            "Dich phu de: tai su dung %s/%s segment tu memory, khong can goi API.",
            reused_segments,
            len(segments),
        )
        return SubtitleTranslation(
            "memory", "ok", target_language, [], memory_reused=reused_segments
        )
    results = _translate_lines_compat(
        localizer, unique, target_language, cache_dir=cache_dir
    )
    providers: list[str] = []
    statuses: list[str] = []
    warnings: list[str] = []
    for source, result in zip(unique, results):
        mapping[source] = _sanitize_translated_text(result.text)
        providers.append(result.provider_used)
        statuses.append(result.status)
        warnings.extend(result.warnings)
    reused_segments = 0
    for segment in segments:
        key = segment.text_src.strip()
        translated = mapping.get(key, "")
        if translated:
            segment.text_translated = translated
        if key in reused_sources:
            reused_segments += 1
    provider_parts = sorted(set(providers))
    if reused_sources:
        provider_parts.append("memory")
    provider_used = "+".join(provider_parts) if provider_parts else "none"
    status = "ok" if statuses and all(value == "ok" for value in statuses) else "fallback_original"
    log.info(
        "Dich phu de (memory): %s segment, tai su dung=%s, provider=%s, status=%s",
        len(segments),
        reused_segments,
        provider_used,
        status,
    )
    return SubtitleTranslation(
        provider_used,
        status,
        target_language,
        warnings,
        memory_reused=reused_segments,
    )


def _format_srt_time(ms: int) -> str:
    ms = max(0, int(ms))
    hours, remainder = divmod(ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def write_segments_json(segments: list[SubtitleSegment], output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps([segment.as_dict() for segment in segments], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return output_path


def load_segments_file(path: Path) -> list[SubtitleSegment]:
    suffix = Path(path).suffix.lower()
    if suffix == ".json":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            payload = payload.get("segments") or payload.get("items") or []
        if not isinstance(payload, list):
            raise SubtitleError("segments.json phai la array hoac object co 'segments'.")
        segments: list[SubtitleSegment] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            raw_bbox = item.get("bbox")
            bbox = (
                [int(value) for value in raw_bbox]
                if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4
                else None
            )
            raw_line_bboxes = item.get("line_bboxes")
            line_bboxes: list[list[int]] = []
            if isinstance(raw_line_bboxes, list):
                for raw_line in raw_line_bboxes:
                    if isinstance(raw_line, (list, tuple)) and len(raw_line) == 4:
                        line_bboxes.append([int(value) for value in raw_line])
            segments.append(
                SubtitleSegment(
                    start_ms=int(item.get("start_ms") or 0),
                    end_ms=int(item.get("end_ms") or 0),
                    text_src=str(item.get("text_src") or item.get("text_zh") or ""),
                    text_translated=str(
                        item.get("text_translated")
                        or item.get("text_vi")
                        or item.get("text_target")
                        or ""
                    ),
                    confidence=float(item.get("confidence") or 0.0),
                    effective_start_ms=(
                        int(item["effective_start_ms"])
                        if item.get("effective_start_ms") is not None
                        else None
                    ),
                    effective_end_ms=(
                        int(item["effective_end_ms"])
                        if item.get("effective_end_ms") is not None
                        else None
                    ),
                    bbox=bbox,
                    line_bboxes=line_bboxes,
                    speaker_id=str(item.get("speaker_id") or ""),
                    speaker_confidence=float(item.get("speaker_confidence") or 0.0),
                    voice_id=str(item.get("voice_id") or ""),
                )
            )
        return segments
    if suffix in (".srt",):
        segments = parse_srt_file(Path(path))
        for segment in segments:
            segment.text_translated = segment.text_src
        return segments
    raise SubtitleError(f"Khong ho tro segments file: {path}")


def build_srt_file(
    segments: list[SubtitleSegment],
    output_path: Path,
    *,
    use_translation: bool = True,
) -> Path:
    blocks: list[str] = []
    index = 1
    for segment in segments:
        text = (
            segment.text_translated or segment.text_src
            if use_translation
            else segment.text_src
        ).strip()
        if not text:
            continue
        blocks.append(
            f"{index}\n{_format_srt_time(segment.start_ms)} --> {_format_srt_time(segment.end_ms)}\n{text}"
        )
        index += 1
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    return output_path


def _ass_time(ms: int) -> str:
    ms = max(0, int(ms))
    hours, remainder = divmod(ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{millis // 10:02d}"


def _ass_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("{", "\\{")
        .replace("}", "\\}")
        .replace("\r", "")
        .replace("\n", "\\N")
    )


def build_ass_file(
    segments: list[SubtitleSegment],
    output_path: Path,
    config: SubtitlesConfig,
    *,
    play_res: tuple[int, int] = (1920, 1080),
    margin_v: int | None = None,
) -> Path:
    width, height = play_res
    margin = config.ass_margin_v if margin_v is None else margin_v
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{config.ass_font},{config.ass_font_size},{config.ass_primary_color},&H000000FF,{config.ass_outline_color},&H64000000,0,0,0,0,100,100,0,0,1,{config.ass_outline},{config.ass_shadow},2,60,60,{margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header.rstrip("\n")]
    for segment in segments:
        text = (segment.text_translated or segment.text_src).strip()
        if not text:
            continue
        lines.append(
            "Dialogue: 0,"
            f"{_ass_time(segment.start_ms)},{_ass_time(segment.end_ms)},"
            f"Default,,0,0,0,,{_ass_escape(text)}"
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


def compute_mask_rect(
    width: int,
    height: int,
    config: SubtitlesConfig,
) -> tuple[int, int]:
    box_height = max(1, int(height * config.mask_box_height_ratio))
    bottom_margin = max(0, int(height * config.mask_box_bottom_margin_ratio))
    y = max(0, height - box_height - bottom_margin)
    return y, box_height


def _fallback_mask_box(
    width: int,
    height: int,
    config: SubtitlesConfig,
    content_rect: tuple[int, int, int, int] | None,
) -> dict[str, int | None]:
    if config.mask_use_content_rect_fallback and content_rect:
        x0, y0, x1, y1 = content_rect
        content_w = max(1, x1 - x0)
        content_h = max(1, y1 - y0)
        box_height = max(1, int(content_h * config.mask_box_height_ratio))
        bottom_margin = max(0, int(content_h * config.mask_box_bottom_margin_ratio))
        y = max(y0, y1 - box_height - bottom_margin)
        clamped_height = max(1, min(box_height, y1 - y))
        return {
            "x": x0,
            "y": y,
            "w": content_w,
            "h": clamped_height,
            "start_ms": None,
            "end_ms": None,
        }
    y, box_height = compute_mask_rect(width, height, config)
    return {
        "x": 0,
        "y": y,
        "w": width,
        "h": box_height,
        "start_ms": None,
        "end_ms": None,
    }


def _clamp_mask_box(
    box: dict[str, Any],
    rect: tuple[int, int, int, int],
    config: SubtitlesConfig,
) -> dict[str, Any]:
    x0 = max(rect[0], min(rect[2] - 1, int(box["x"])))
    y0 = max(rect[1], min(rect[3] - 1, int(box["y"])))
    x1 = max(x0 + 1, min(rect[2], int(box["x"]) + int(box["w"])))
    y1 = max(y0 + 1, min(rect[3], int(box["y"]) + int(box["h"])))
    content_h = max(1, rect[3] - rect[1])
    max_h = max(1, int(content_h * config.mask_clamp_max_height_ratio))
    if y1 - y0 > max_h:
        new_y = y0 + (y1 - y0 - max_h) // 2
        new_y = max(rect[1], min(rect[3] - max_h, new_y))
        y0 = new_y
        y1 = min(rect[3], y0 + max_h)
    updated = dict(box)
    updated["x"] = x0
    updated["y"] = y0
    updated["w"] = max(1, x1 - x0)
    updated["h"] = max(1, y1 - y0)
    return updated


def _align_mask_box_even(
    box: dict[str, Any],
    rect: tuple[int, int, int, int],
    config: SubtitlesConfig,
) -> dict[str, Any]:
    x0 = int(box["x"])
    y0 = int(box["y"])
    x1 = x0 + max(1, int(box["w"]))
    y1 = y0 + max(1, int(box["h"]))
    if x0 % 2 and x0 - 1 >= rect[0]:
        x0 -= 1
    elif x0 % 2 and x0 + 1 < rect[2]:
        x0 += 1
    if x1 % 2 and x1 + 1 <= rect[2]:
        x1 += 1
    elif x1 % 2 and x1 - 1 > x0:
        x1 -= 1
    if y0 % 2 and y0 - 1 >= rect[1]:
        y0 -= 1
    elif y0 % 2 and y0 + 1 < rect[3]:
        y0 += 1
    if y1 % 2 and y1 + 1 <= rect[3]:
        y1 += 1
    elif y1 % 2 and y1 - 1 > y0:
        y1 -= 1
    content_h = max(1, rect[3] - rect[1])
    max_h = max(2, int(content_h * config.mask_clamp_max_height_ratio))
    if y1 - y0 > max_h:
        y1 = y0 + max_h
        if y1 % 2 and y1 - 1 > y0:
            y1 -= 1
    updated = dict(box)
    updated["x"] = x0
    updated["y"] = y0
    updated["w"] = max(1, x1 - x0)
    updated["h"] = max(1, y1 - y0)
    return updated


def compute_mask_boxes(
    segments: list[SubtitleSegment] | None,
    width: int,
    height: int,
    config: SubtitlesConfig,
    *,
    content_rect: tuple[int, int, int, int] | None = None,
) -> list[dict[str, Any]]:
    if not config.mask_original or config.mask_mode == "none":
        return []
    full_rect = (0, 0, width, height)
    rect = _normalize_rect(width, height, content_rect) if content_rect else full_rect
    fallback_content_rect = rect if content_rect else None
    segment_list = list(segments or [])

    def _use_content_fallback() -> bool:
        return bool(config.mask_use_content_rect_fallback and fallback_content_rect is not None)

    def _prepare_fallback() -> dict[str, Any]:
        fallback = _fallback_mask_box(width, height, config, fallback_content_rect)
        if _use_content_fallback():
            return _clamp_mask_box(fallback, rect, config)
        return fallback

    if not config.mask_from_ocr_bbox or not segment_list:
        return [_prepare_fallback()]
    has_any_bbox = any(segment.bbox for segment in segment_list)
    if not has_any_bbox:
        return [_prepare_fallback()]

    boxes: list[dict[str, Any]] = []
    padding = max(0, int(config.mask_bbox_padding_px))
    time_pad = max(0, int(getattr(config, "mask_time_padding_ms", 0) or 0))
    for segment in segment_list:
        clipped = _clip_bbox(segment.bbox, rect) if segment.bbox else None
        if clipped is not None:
            x0 = max(rect[0], clipped[0] - padding)
            y0 = max(rect[1], clipped[1] - padding)
            x1 = min(rect[2], clipped[2] + padding)
            y1 = min(rect[3], clipped[3] + padding)
            if x1 - x0 >= 2 and y1 - y0 >= 2:
                boxes.append(
                    _clamp_mask_box(
                        {
                            "x": x0,
                            "y": y0,
                            "w": x1 - x0,
                            "h": y1 - y0,
                            "start_ms": max(0, int(segment.start_ms) - time_pad),
                            "end_ms": int(segment.end_ms) + time_pad,
                        },
                        rect,
                        config,
                    )
                )
                continue
        fallback = _fallback_mask_box(width, height, config, fallback_content_rect)
        fallback["start_ms"] = max(0, int(segment.start_ms) - time_pad)
        fallback["end_ms"] = int(segment.end_ms) + time_pad
        if _use_content_fallback():
            fallback = _clamp_mask_box(fallback, rect, config)
        boxes.append(fallback)
    merged = _merge_mask_clusters(boxes)
    if _use_content_fallback() or content_rect is None:
        return [_clamp_mask_box(box, rect, config) for box in merged]
    return merged


def _merge_mask_clusters(
    boxes: list[dict[str, Any]],
    *,
    gap_ms: int = 250,
) -> list[dict[str, Any]]:
    if not boxes:
        return []
    ordered = sorted(
        boxes,
        key=lambda box: (
            box.get("start_ms") is None,
            int(box.get("start_ms") or 0),
            int(box.get("y") or 0),
            int(box.get("x") or 0),
        ),
    )
    merged: list[dict[str, Any]] = []
    for box in ordered:
        current = dict(box)
        if (
            merged
            and merged[-1].get("start_ms") is not None
            and current.get("start_ms") is not None
        ):
            previous = merged[-1]
            gap = int(current["start_ms"]) - int(previous["end_ms"])
            overlap = max(
                0,
                min(int(previous["y"]) + int(previous["h"]), int(current["y"]) + int(current["h"]))
                - max(int(previous["y"]), int(current["y"])),
            )
            min_height = max(1, min(int(previous["h"]), int(current["h"])))
            min_width = max(1, min(int(previous["w"]), int(current["w"])))
            horizontal_overlap = max(
                0,
                min(
                    int(previous["x"]) + int(previous["w"]),
                    int(current["x"]) + int(current["w"]),
                )
                - max(int(previous["x"]), int(current["x"])),
            )
            x0 = min(int(previous["x"]), int(current["x"]))
            y0 = min(int(previous["y"]), int(current["y"]))
            x1 = max(
                int(previous["x"]) + int(previous["w"]),
                int(current["x"]) + int(current["w"]),
            )
            y1 = max(
                int(previous["y"]) + int(previous["h"]),
                int(current["y"]) + int(current["h"]),
            )
            union_height_ratio = (y1 - y0) / max(
                1, max(int(previous["h"]), int(current["h"]))
            )
            union_width_ratio = (x1 - x0) / max(
                1, max(int(previous["w"]), int(current["w"]))
            )
            if (
                gap <= gap_ms
                and overlap / min_height >= 0.6
                and horizontal_overlap / min_width >= 0.5
                and union_height_ratio <= 1.25
                and union_width_ratio <= 1.25
            ):
                merged[-1] = {
                    "x": x0,
                    "y": y0,
                    "w": x1 - x0,
                    "h": y1 - y0,
                    "start_ms": min(int(previous["start_ms"]), int(current["start_ms"])),
                    "end_ms": max(int(previous["end_ms"]), int(current["end_ms"])),
                }
                continue
        merged.append(current)
    return merged


def _drawbox_filter(box: dict[str, Any], config: SubtitlesConfig) -> str:
    value = (
        f"drawbox=x={int(box['x'])}:y={int(box['y'])}:"
        f"w={int(box['w'])}:h={int(box['h'])}:"
        f"color=black@{config.mask_opacity}:t=fill"
    )
    if box.get("start_ms") is not None and box.get("end_ms") is not None:
        start_s = max(0.0, (int(box["start_ms"]) - 30) / 1000.0)
        end_s = max(start_s, (int(box["end_ms"]) + 30) / 1000.0)
        value += f":enable='between(t,{start_s:.3f},{end_s:.3f})'"
    return value


def _sample_box_stats(
    video_path: str | Path,
    boxes: list[dict[str, Any]],
    content_rect: tuple[int, int, int, int] | None,
    logger: logging.Logger,
) -> None:
    """Tinh variance vung xung quanh bbox va mau trung binh (BGR) cho tung box."""
    import cv2
    import numpy as np

    try:
        capture = cv2.VideoCapture(str(video_path))
    except Exception as exc:
        logger.debug("Khong mo duoc video de sample mask color: %s", exc)
        return
    if not capture.isOpened():
        logger.debug("Khong mo duoc video de sample mask color: %s", video_path)
        return
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration_ms = int(frame_count / fps * 1000) if frame_count else 0
    rect = _normalize_rect(width, height, content_rect) if content_rect else (0, 0, width, height)
    for box in boxes:
        moments: list[int] = []
        if box.get("start_ms") is not None and box.get("end_ms") is not None:
            start_ms = int(box["start_ms"])
            end_ms = int(box["end_ms"])
            if end_ms - start_ms >= 300:
                moments = [
                    int(start_ms + (end_ms - start_ms) * 0.35),
                    int(start_ms + (end_ms - start_ms) * 0.65),
                    (start_ms + end_ms) // 2,
                ]
            else:
                moments = [(start_ms + end_ms) // 2]
        else:
            moments = [duration_ms // 2 if duration_ms else 0]
        variances: list[float] = []
        colors: list[list[float]] = []
        for moment in moments:
            target_frame = int(max(0, moment) * fps / 1000.0)
            if frame_count > 0:
                target_frame = max(0, min(frame_count - 1, target_frame))
            capture.set(cv2.CAP_PROP_POS_FRAMES, float(target_frame))
            ok, frame = capture.read()
            if not ok or frame is None:
                continue
            x0 = int(box["x"])
            y0 = int(box["y"])
            x1 = x0 + int(box["w"])
            y1 = y0 + int(box["h"])
            margin = max(14, min(48, max(int(box["w"]), int(box["h"])) // 4))
            ex0 = max(rect[0], x0 - margin)
            ey0 = max(rect[1], y0 - margin)
            ex1 = min(rect[2], x1 + margin)
            ey1 = min(rect[3], y1 + margin)
            if ex1 - ex0 < 4 or ey1 - ey0 < 4:
                continue
            roi = frame[ey0:ey1, ex0:ex1]
            ring = np.ones(roi.shape[:2], dtype=np.uint8)
            ix0 = max(0, x0 - ex0)
            iy0 = max(0, y0 - ey0)
            ix1 = min(roi.shape[1], x1 - ex0)
            iy1 = min(roi.shape[0], y1 - ey0)
            if ix1 > ix0 and iy1 > iy0:
                ring[iy0:iy1, ix0:ix1] = 0
                if int(ring.sum()) < 16:
                    ring[:] = 1
            try:
                mean, std = cv2.meanStdDev(roi, mask=ring)
            except Exception:
                continue
            mean_flat = [float(value) for value in mean.reshape(-1)]
            std_flat = [float(value) for value in std.reshape(-1)]
            variances.append(
                sum(value * value for value in std_flat) / max(1, len(std_flat))
            )
            colors.append(mean_flat)
        if variances:
            box["variance"] = round(sum(variances) / len(variances), 3)
            averages = [
                sum(color[channel] for color in colors) / len(colors)
                for channel in range(3)
            ]
            box["color_bgr"] = [int(round(value)) for value in averages]
        else:
            box.setdefault("variance", None)
            box.setdefault("color_bgr", [64, 64, 64])
    capture.release()


def resolve_mask_box_modes(
    boxes: list[dict[str, Any]],
    config: SubtitlesConfig,
    *,
    video_path: str | Path | None = None,
    content_rect: tuple[int, int, int, int] | None = None,
    logger: logging.Logger | None = None,
) -> list[dict[str, Any]]:
    log = logger or logging.getLogger("cn2yt.subtitles")
    mode = (config.mask_mode or "auto").lower()
    need_stats = mode in ("auto", "color_match") or any(
        (box.get("mode") or "") == "color_match" for box in boxes
    )
    if need_stats and video_path is not None and Path(video_path).is_file():
        _sample_box_stats(video_path, boxes, content_rect, log)
    for box in boxes:
        if mode == "auto":
            variance = box.get("variance")
            if (
                variance is not None
                and float(variance) <= float(config.mask_auto_variance_threshold)
            ):
                box["mode"] = "color_match"
            else:
                box["mode"] = "box_blur_feather"
        else:
            box["mode"] = mode
        if box.get("mode") == "color_match":
            box.setdefault("color_bgr", [64, 64, 64])
        box.setdefault("variance", None)
    return boxes


def mask_aesthetic_warnings(
    boxes: list[dict[str, Any]],
    config: SubtitlesConfig,
    *,
    content_rect: tuple[int, int, int, int] | list[int] | None = None,
) -> list[str]:
    warnings: list[str] = []
    for box in boxes:
        mode = str(box.get("mode") or config.mask_mode or "").lower()
        if mode in ("box_black", "box_blur"):
            warnings.append(
                f"Mask mode '{mode}' tao canh cung (hard edge); nen dung "
                "box_blur_feather hoac color_match de mem hon."
            )
            break
    if any(
        str(box.get("mode") or config.mask_mode or "").lower()
        == "box_blur_feather"
        for box in boxes
    ) and config.mask_feather_px < 8:
        warnings.append(
            f"mask_feather_px={config.mask_feather_px} qua nho (<8px) co the tao canh cung."
        )
    if content_rect is not None and len(content_rect) == 4:
        rx0, ry0, rx1, ry1 = (int(value) for value in content_rect)
        for box in boxes:
            x0 = int(box.get("x", 0))
            y0 = int(box.get("y", 0))
            x1 = x0 + int(box.get("w", 0))
            y1 = y0 + int(box.get("h", 0))
            if x0 < rx0 or y0 < ry0 or x1 > rx1 or y1 > ry1:
                warnings.append(
                    f"Mask box ({x0},{y0},{x1},{y1}) vuot content_rect "
                    f"({rx0},{ry0},{rx1},{ry1})."
                )
                break
    return warnings


def _feather_alpha(height: int, width: int, feather: int) -> Any:
    import numpy as np

    height = max(1, int(height))
    width = max(1, int(width))
    feather = max(0, min(int(feather), width // 2, height // 2))
    if feather <= 0:
        return np.full((height, width), 255, dtype=np.uint8)
    ys = np.arange(height, dtype=np.float32)[:, None]
    xs = np.arange(width, dtype=np.float32)[None, :]
    distance = np.minimum(
        np.minimum(xs, width - 1 - xs),
        np.minimum(ys, height - 1 - ys),
    )
    alpha = np.clip(distance / float(feather), 0.0, 1.0)
    alpha = alpha * alpha * (3.0 - 2.0 * alpha)
    return (alpha * 255.0).astype(np.uint8)


def _write_mask_png(
    path: Path,
    box: dict[str, Any],
    mode: str,
    config: SubtitlesConfig,
) -> None:
    import cv2
    import numpy as np

    height = max(1, int(box["h"]))
    width = max(1, int(box["w"]))
    alpha = _feather_alpha(height, width, config.mask_feather_px)
    opacity = max(0.0, min(1.0, float(config.mask_opacity)))
    if mode == "color_match":
        rgba = np.zeros((height, width, 4), dtype=np.uint8)
        color_bgr = box.get("color_bgr") or [64, 64, 64]
        bgr = [int(max(0, min(255, value))) for value in color_bgr[:3]]
        # cv2.imwrite ghi theo thu tu BGR(A).
        rgba[..., 0] = bgr[0]
        rgba[..., 1] = bgr[1]
        rgba[..., 2] = bgr[2]
        color_opacity = max(
            0.0, min(1.0, float(config.mask_color_match_opacity))
        )
        rgba[..., 3] = (
            alpha.astype(np.float32) * color_opacity * opacity
        ).astype(np.uint8)
        cv2.imwrite(str(path), rgba)
        return
    if mode == "box_blur_feather":
        # alphamerge doc luma cua input thu hai => ghi mask xam feather
        # (khong ghi RGBA, neu khong alpha se bi bo qua).
        mask = (alpha.astype(np.float32) * opacity).astype(np.uint8)
        cv2.imwrite(str(path), mask)
        return
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[..., :3] = 255
    rgba[..., 3] = (alpha.astype(np.float32) * opacity).astype(np.uint8)
    cv2.imwrite(str(path), rgba)


def _enable_suffix(box: dict[str, Any]) -> str:
    if box.get("start_ms") is not None and box.get("end_ms") is not None:
        start_s = max(0.0, (int(box["start_ms"]) - 30) / 1000.0)
        end_s = max(start_s, (int(box["end_ms"]) + 30) / 1000.0)
        return f":enable='between(t,{start_s:.3f},{end_s:.3f})'"
    return ""


def build_mask_filter_graph(
    config: SubtitlesConfig,
    boxes: list[dict[str, Any]],
    ass_name: str,
) -> str:
    """Tao filter_complex cho mask nhieu mode (blur/feather/color/drawbox).

    Cac box co asset PNG phai duoc gan san `_input_index` (index input ffmpeg,
    bat dau tu 1 sau input video chinh).
    """
    needs_src = [
        index
        for index, box in enumerate(boxes)
        if str(box.get("mode") or config.mask_mode).lower()
        in ("box_blur", "box_blur_feather")
    ]
    chains: list[str] = []
    if needs_src:
        labels = "[base0]" + "".join(f"[src{index}]" for index in needs_src)
        chains.append(f"[0:v]split={1 + len(needs_src)}{labels}")
        previous = "base0"
    else:
        chains.append("[0:v]null[base0]")
        previous = "base0"
    sigma = f"{float(config.mask_blur_sigma):g}"
    for index, box in enumerate(boxes):
        mode = str(box.get("mode") or config.mask_mode).lower()
        x = int(box["x"])
        y = int(box["y"])
        w = max(1, int(box["w"]))
        h = max(1, int(box["h"]))
        enable = _enable_suffix(box)
        label = f"m{index}"
        if mode in ("box_blur", "box_blur_feather"):
            chains.append(
                f"[src{index}]crop={w}:{h}:{x}:{y},gblur=sigma={sigma},format=rgba[blur{index}]"
            )
            if mode == "box_blur_feather":
                input_index = box.get("_input_index")
                chains.append(
                    f"[blur{index}][{int(input_index)}:v]alphamerge[fg{index}]"
                )
                chains.append(
                    f"[{previous}][fg{index}]overlay=x={x}:y={y}{enable}:shortest=1[{label}]"
                )
            else:
                chains.append(
                    f"[{previous}][blur{index}]overlay=x={x}:y={y}{enable}:shortest=1[{label}]"
                )
        elif mode == "color_match":
            input_index = box.get("_input_index")
            chains.append(
                f"[{previous}][{int(input_index)}:v]overlay=x={x}:y={y}{enable}:shortest=1[{label}]"
            )
        elif mode == "box_black":
            chains.append(
                f"[{previous}]drawbox=x={x}:y={y}:w={w}:h={h}:"
                f"color=black@{config.mask_opacity}:t=fill{enable}[{label}]"
            )
        else:
            chains.append(f"[{previous}]null[{label}]")
        previous = label
    chains.append(f"[{previous}]ass={ass_name}[v]")
    return ";".join(chains)


def _inpaint_video_frames(
    input_path: Path,
    output_path: Path,
    boxes: list[dict[str, Any]],
    config: SubtitlesConfig,
    logger: logging.Logger,
) -> None:
    import cv2
    import numpy as np

    capture = cv2.VideoCapture(str(input_path))
    if not capture.isOpened():
        raise SubtitleError(f"Khong mo duoc video de inpaint: {input_path}")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    if width <= 0 or height <= 0:
        capture.release()
        raise SubtitleError("Kich thuoc video khong hop le de inpaint.")
    writer = cv2.VideoWriter(
        str(output_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height)
    )
    if not writer.isOpened():
        capture.release()
        raise SubtitleError("Khong tao duoc video tam cho inpaint.")
    radius = max(1, int(config.mask_inpaint_radius))
    frame_index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok or frame is None:
                break
            timestamp_ms = frame_index * 1000.0 / fps
            active = []
            for box in boxes:
                if box.get("start_ms") is None or box.get("end_ms") is None:
                    active.append(box)
                    continue
                if (
                    int(box["start_ms"]) - 30
                    <= timestamp_ms
                    <= int(box["end_ms"]) + 30
                ):
                    active.append(box)
            if active:
                mask = np.zeros((height, width), dtype=np.uint8)
                for box in active:
                    x0 = max(0, int(box["x"]))
                    y0 = max(0, int(box["y"]))
                    x1 = min(width, x0 + int(box["w"]))
                    y1 = min(height, y0 + int(box["h"]))
                    if x1 > x0 and y1 > y0:
                        mask[y0:y1, x0:x1] = 255
                if mask.any():
                    frame = cv2.inpaint(frame, mask, radius, cv2.INPAINT_TELEA)
            writer.write(frame)
            frame_index += 1
    finally:
        writer.release()
        capture.release()
    logger.info("Inpaint xong %s frame -> %s", frame_index, output_path.name)


def build_burn_filter(
    config: SubtitlesConfig,
    width: int,
    height: int,
    ass_name: str,
    *,
    segments: list[SubtitleSegment] | None = None,
    content_rect: tuple[int, int, int, int] | None = None,
    boxes: list[dict[str, Any]] | None = None,
) -> str:
    ass_filter = f"ass={ass_name}"
    if not config.mask_original or config.mask_mode == "none":
        return ass_filter
    if config.mask_mode == "box_black":
        planned = (
            boxes
            if boxes is not None
            else compute_mask_boxes(segments, width, height, config, content_rect=content_rect)
        )
        if not planned:
            return ass_filter
        filters = [_drawbox_filter(box, config) for box in planned]
        filters.append(ass_filter)
        return ",".join(filters)
    return ass_filter


def resolve_subtitle_margin_v(
    config: SubtitlesConfig,
    width: int,
    height: int,
    content_rect: tuple[int, int, int, int] | None = None,
    *,
    has_mask: bool = True,
) -> tuple[int, str]:
    if not content_rect:
        return config.ass_margin_v, "bottom"
    x0, y0, x1, y1 = _normalize_rect(width, height, content_rect)
    bottom_bar = max(0, height - y1)
    placement = (config.subtitle_placement or "auto").lower()
    if placement == "letterbox_bottom":
        min_bar = config.ass_font_size + config.ass_outline * 2 + 12
        if bottom_bar >= min_bar:
            return config.ass_margin_v, "letterbox_bottom"
        placement = "content_bottom"
    if placement in ("content_bottom", "auto"):
        if content_rect:
            inside_margin = max(config.ass_margin_v, int((y1 - y0) * 0.02))
            margin_v = int(bottom_bar + min(inside_margin, max(1, y1 - y0 - 2)))
            max_margin = max(0, height - y0 - config.ass_font_size - 10)
            if max_margin > 0:
                margin_v = min(margin_v, max_margin)
            return margin_v, "content_bottom"
        return config.ass_margin_v, "bottom"
    return config.ass_margin_v, placement


def _video_size(path: Path) -> tuple[int, int]:
    import cv2

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise SubtitleError(f"Khong mo duoc video: {path}")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    capture.release()
    if width <= 0 or height <= 0:
        raise SubtitleError(f"Khong doc duoc kich thuoc video: {path}")
    return width, height


def _video_timing(path: Path) -> tuple[float, float]:
    import cv2

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        return 30.0, 60.0
    fps = float(capture.get(cv2.CAP_PROP_FPS) or 30.0)
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    capture.release()
    if fps <= 0:
        fps = 30.0
    duration = frame_count / fps if frame_count > 0 else 60.0
    return fps, max(0.1, duration)


def _cleanup_path(path: Path | None) -> None:
    if path is None:
        return
    try:
        if path.is_dir():
            import shutil

            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()
    except OSError:
        pass


def _burn_with_opencv_mask(
    input_path: Path,
    output_path: Path,
    subtitles_path: Path,
    boxes: list[dict[str, Any]],
    config: SubtitlesConfig,
    *,
    ffmpeg_path: str,
    crf: int,
    preset: str,
    width: int,
    height: int,
    logger: logging.Logger,
) -> Path:
    import cv2
    import numpy as np

    capture = cv2.VideoCapture(str(input_path))
    if not capture.isOpened():
        raise SubtitleError(f"Khong mo duoc video input: {input_path}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    alpha_cache: dict[tuple[int, int, int], np.ndarray] = {}
    command = [
        ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{width}x{height}", "-r", f"{fps:.3f}", "-i", "-",
        "-i", str(input_path),
        "-vf", f"ass={subtitles_path.name}",
        "-map", "0:v:0", "-map", "1:a:0?",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart",
        str(output_path),
    ]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        cwd=str(subtitles_path.parent),
    )
    assert process.stdin is not None
    sigma = float(config.mask_blur_sigma)
    feather_px = int(config.mask_feather_px)
    frame_index = 0
    next_log = 10
    try:
        while True:
            ok, frame = capture.read()
            if not ok or frame is None:
                break
            timestamp_ms = frame_index * 1000.0 / fps
            for box in boxes:
                start_ms = box.get("start_ms")
                end_ms = box.get("end_ms")
                if start_ms is not None and end_ms is not None:
                    if not (int(start_ms) - 30 <= timestamp_ms <= int(end_ms) + 30):
                        continue
                x = max(0, int(box.get("x", 0)))
                y = max(0, int(box.get("y", 0)))
                w = min(width - x, max(0, int(box.get("w", 0))))
                h = min(height - y, max(0, int(box.get("h", 0))))
                if w <= 0 or h <= 0:
                    continue
                mode = str(box.get("mode") or config.mask_mode).lower()
                roi = frame[y : y + h, x : x + w]
                if mode in ("box_blur", "box_blur_feather"):
                    blurred = cv2.GaussianBlur(roi, (0, 0), sigma)
                    if mode == "box_blur_feather":
                        key = (h, w, feather_px)
                        alpha = alpha_cache.get(key)
                        if alpha is None:
                            alpha = _feather_alpha(h, w, feather_px)
                            alpha_cache[key] = alpha
                        a = (alpha.astype(np.float32) / 255.0)[:, :, None]
                        frame[y : y + h, x : x + w] = (roi.astype(np.float32) * (1.0 - a) + blurred.astype(np.float32) * a).astype(np.uint8)
                    else:
                        frame[y : y + h, x : x + w] = blurred
                elif mode == "color_match":
                    color = box.get("color_bgr")
                    if isinstance(color, (list, tuple)) and len(color) == 3:
                        frame[y : y + h, x : x + w] = np.array(color, dtype=np.uint8)
                    else:
                        frame[y : y + h, x : x + w] = (int(np.mean(roi)), int(np.mean(roi)), int(np.mean(roi)))
                elif mode == "box_black":
                    frame[y : y + h, x : x + w] = 0
            process.stdin.write(frame.tobytes())
            frame_index += 1
            if frame_count > 0:
                pct = min(100, int(frame_index * 100 / frame_count))
                if pct >= next_log:
                    logger.info("Mask+burn (OpenCV) tien do: %s%% (%s/%s frame)", pct, frame_index, frame_count)
                    next_log = (pct // 10 + 1) * 10
    finally:
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            stderr_data = process.stderr.read() if process.stderr else b""
            returncode = process.wait(timeout=60)
        except Exception:
            process.kill()
            returncode = -1
            stderr_data = b""
        capture.release()
    if returncode != 0 or not output_path.is_file():
        tail = (stderr_data or b"").decode("utf-8", errors="replace").strip().splitlines()[-10:]
        raise SubtitleError(f"FFmpeg burn (OpenCV mask) loi: {' | '.join(tail)}")
    logger.info("Da burn phu de (OpenCV mask): %s", output_path)
    return output_path


def mask_original_subtitle_and_burn(
    video_in: str | Path,
    video_out: str | Path,
    ass_path: str | Path,
    config: SubtitlesConfig,
    *,
    ffmpeg_path: str = "ffmpeg",
    crf: int = 20,
    preset: str = "veryfast",
    segments: list[SubtitleSegment] | None = None,
    content_rect: tuple[int, int, int, int] | None = None,
    logger: logging.Logger | None = None,
) -> Path:
    log = (logger or logging.getLogger("cn2yt.subtitles")).getChild("burn")
    input_path = Path(video_in).resolve()
    output_path = Path(video_out).resolve()
    subtitles_path = Path(ass_path).resolve()
    if not input_path.is_file():
        raise SubtitleError(f"Khong thay video input: {input_path}")
    if not subtitles_path.is_file():
        raise SubtitleError(f"Khong thay file ASS: {subtitles_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    width, height = _video_size(input_path)
    mask_active = config.mask_original and config.mask_mode != "none"
    if mask_active and content_rect is None and (
        config.mask_from_ocr_bbox or config.mask_use_content_rect_fallback
    ):
        try:
            content_rect = detect_content_rect(input_path)
        except SubtitleError as exc:
            log.warning("Khong detect duoc content rect: %s", exc)
    boxes = (
        compute_mask_boxes(segments, width, height, config, content_rect=content_rect)
        if mask_active
        else []
    )
    use_box_black = mask_active and (config.mask_mode or "").lower() == "box_black"
    inpaint_temp: Path | None = None
    asset_dir: Path | None = None
    temp_root: Path | None = None
    mask_png_paths: list[Path] = []
    burn_filter_script: Path | None = None
    resolved_mode = config.mask_mode if mask_active else "none"

    def _temp_dir() -> Path:
        nonlocal temp_root
        if temp_root is None:
            temp_root = Path(tempfile.mkdtemp(prefix="cn2yt_burn_"))
        return temp_root

    try:
        if mask_active and boxes and not use_box_black:
            align_rect = (
                _normalize_rect(width, height, content_rect)
                if content_rect
                else (0, 0, width, height)
            )
            boxes = [
                _align_mask_box_even(box, align_rect, config) for box in boxes
            ]
            boxes = resolve_mask_box_modes(
                boxes,
                config,
                video_path=input_path,
                content_rect=content_rect,
                logger=log,
            )
            mode_counts: dict[str, int] = {}
            for box in boxes:
                name = str(box.get("mode") or config.mask_mode)
                mode_counts[name] = mode_counts.get(name, 0) + 1
            resolved_mode = ",".join(f"{key}:{value}" for key, value in sorted(mode_counts.items()))
            for warning in mask_aesthetic_warnings(
                boxes, config, content_rect=content_rect
            ):
                log.warning(warning)
            if any(str(box.get("mode")) == "inpaint" for box in boxes):
                inpaint_temp = _temp_dir() / "inpaint.mp4"
                try:
                    _inpaint_video_frames(input_path, inpaint_temp, boxes, config, log)
                except Exception as exc:
                    log.warning(
                        "Inpaint khong kha dung (%s); fallback sang box_blur_feather.",
                        exc,
                    )
                    _cleanup_path(inpaint_temp)
                    inpaint_temp = None
                    for box in boxes:
                        box["mode"] = "box_blur_feather"
                    resolved_mode = "box_blur_feather"
                else:
                    boxes = []

        actual_output = output_path
        if input_path == output_path:
            actual_output = output_path.with_name(output_path.stem + ".tmp.mp4")
        command = [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
        ]
        if inpaint_temp is not None and not boxes:
            command.extend(
                [
                    "-i",
                    str(inpaint_temp),
                    "-i",
                    str(input_path),
                    "-vf",
                    f"ass={subtitles_path.name}",
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0?",
                ]
            )
        elif mask_active and boxes and not use_box_black:
            if len(boxes) > 8:
                _burn_with_opencv_mask(
                    input_path,
                    actual_output,
                    subtitles_path,
                    boxes,
                    config,
                    ffmpeg_path=ffmpeg_path,
                    crf=crf,
                    preset=preset,
                    width=width,
                    height=height,
                    logger=log,
                )
                if actual_output != output_path:
                    os.replace(actual_output, output_path)
                return output_path
            asset_dir = _temp_dir() / "mask_assets"
            asset_dir.mkdir(parents=True, exist_ok=True)
            input_index = 1
            input_paths: list[str] = []
            for index, box in enumerate(boxes):
                mode = str(box.get("mode") or config.mask_mode).lower()
                if mode in ("box_blur_feather", "color_match"):
                    filename = f"mask_{index}.png"
                    png_path = asset_dir / filename
                    _write_mask_png(png_path, box, mode, config)
                    mask_png_paths.append(png_path)
                    box["_input_index"] = input_index
                    input_index += 1
                    input_paths.append(str(png_path))
            fps, duration = _video_timing(input_path)
            graph = build_mask_filter_graph(config, boxes, subtitles_path.name)
            command.extend(["-i", str(input_path)])
            for relative_path in input_paths:
                command.extend(
                    [
                        "-loop",
                        "1",
                        "-framerate",
                        f"{fps:.3f}",
                        "-t",
                        f"{duration + 0.5:.3f}",
                        "-i",
                        relative_path,
                    ]
                )
            burn_filter_script = subtitles_path.parent / "_cn2yt_burn_filter.txt"
            burn_filter_script.write_text(graph + "\n", encoding="utf-8")
            command.extend(
                [
                    "-/filter_complex",
                    burn_filter_script.name,
                    "-map",
                    "[v]",
                    "-map",
                    "0:a:0?",
                ]
            )
        else:
            command.extend(
                [
                    "-i",
                    str(input_path),
                    "-vf",
                    build_burn_filter(
                        config,
                        width,
                        height,
                        subtitles_path.name,
                        segments=segments,
                        content_rect=content_rect,
                        boxes=boxes,
                    ),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0?",
                ]
            )
        command.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                preset,
                "-crf",
                str(crf),
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(actual_output),
            ]
        )
        box_summary = (
            f"box y={boxes[0]['y']} h={boxes[0]['h']}"
            if len(boxes) == 1
            else f"boxes={len(boxes)}"
        )
        log.info(
            "Burn phu de: %s -> %s (mask=%s, content_rect=%s, %s)",
            input_path.name,
            output_path.name,
            resolved_mode,
            content_rect,
            box_summary,
        )
        result = subprocess.run(
            command,
            cwd=str(subtitles_path.parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1800,
            check=False,
        )
        if result.returncode != 0 or not actual_output.is_file():
            tail = (result.stderr or "").strip().splitlines()[-10:]
            raise SubtitleError(f"FFmpeg burn loi: {' | '.join(tail)}")
        if actual_output != output_path:
            os.replace(actual_output, output_path)
        log.info("Da burn phu de: %s", output_path)
        return output_path
    finally:
        _cleanup_path(asset_dir)
        _cleanup_path(inpaint_temp)
        _cleanup_path(temp_root)
        for png_path in mask_png_paths:
            _cleanup_path(png_path)
        _cleanup_path(burn_filter_script)


def fill_missing_bboxes(
    video_path: str | Path,
    segments: list[SubtitleSegment],
    config: SubtitlesConfig,
    *,
    content_rect: tuple[int, int, int, int] | None = None,
    engine: Any | None = None,
    logger: logging.Logger | None = None,
) -> int:
    import cv2

    log = (logger or logging.getLogger("cn2yt.subtitles")).getChild("bbox")
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise SubtitleError(f"Khong mo duoc video de lay bbox: {video_path}")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    try:
        rect = _normalize_rect(
            width, height, content_rect or detect_content_rect(video_path)
        )
    except SubtitleError:
        rect = (0, 0, width, height)
    x0, y0, x1, y1 = rect
    content_h = max(1, y1 - y0)
    subtitle_only = (config.ocr_mode or "subtitle_only").lower() != "full_frame"
    band = compute_subtitle_band(rect, config.subtitle_band_ratio)
    crop_top = band[1] if subtitle_only else y0
    crop_x0 = band[0] if subtitle_only else x0
    engine = engine or _make_engine(config, log)
    if engine is None:
        capture.release()
        return 0
    max_line_height = max(120, int(content_h * 0.16))
    content_w = max(1, x1 - x0)

    def _entries_at(moment: int) -> list[dict[str, Any]]:
        capture.set(cv2.CAP_PROP_POS_MSEC, float(moment))
        ok, frame = capture.read()
        if not ok or frame is None:
            return []
        raw = engine(frame[crop_top:y1, crop_x0:x1])
        entries = _parse_ocr_entries(
            raw,
            config.ocr_min_confidence,
            offset_x=crop_x0,
            offset_y=crop_top,
            content_rect=rect,
            subtitle_band=band if subtitle_only else None,
            max_line_height=max_line_height,
        )
        valid: list[dict[str, Any]] = []
        for entry in entries:
            bbox = entry.get("bbox")
            if not bbox or not _CJK_RUN_RE.search(str(entry["text"])):
                continue
            line_height = int(bbox[3]) - int(bbox[1])
            line_width = int(bbox[2]) - int(bbox[0])
            if line_height > max_line_height or line_width > content_w * 0.95:
                continue
            valid.append(entry)
        return valid

    probe_segments = list(segments)
    if len(probe_segments) > 12:
        step = max(1, len(probe_segments) // 12)
        probe_segments = probe_segments[::step][:12]
    band_bins: dict[int, float] = {}
    for segment in probe_segments:
        moment = (segment.start_ms + segment.end_ms) // 2
        for entry in _entries_at(moment):
            bbox = entry["bbox"]
            center = (int(bbox[1]) + int(bbox[3])) / 2.0
            width = int(bbox[2]) - int(bbox[0])
            key = int(center // 20) * 20
            band_bins[key] = band_bins.get(key, 0.0) + float(width)
    band_center: float | None = None
    if band_bins:
        band_center = float(max(band_bins, key=band_bins.get)) + 10.0
        log.info("Subtitle band uoc luong: center=%.1fpx", band_center)
    tolerance = max(40, int(content_h * 0.045))

    updated = 0
    for segment in segments:
        if segment.bbox:
            continue
        duration = max(1, segment.end_ms - segment.start_ms)
        times: list[int] = []
        for fraction in (0.5, 0.25, 0.75):
            moment = max(0, segment.start_ms + int(duration * fraction))
            if moment not in times:
                times.append(moment)
        collected_boxes: list[list[int]] = []
        for moment in times:
            valid_entries = _entries_at(moment)
            if band_center is not None:
                valid_entries = [
                    entry
                    for entry in valid_entries
                    if abs(
                        (int(entry["bbox"][1]) + int(entry["bbox"][3])) / 2.0
                        - band_center
                    )
                    <= tolerance
                ]
            if not valid_entries:
                continue
            scored = [
                (_similarity(str(entry["text"]), segment.text_src), entry)
                for entry in valid_entries
            ]
            best_score = max(score for score, _ in scored)
            if band_center is None:
                if best_score < 0.2:
                    continue
                threshold = max(0.2, best_score * 0.6)
                chosen = [
                    entry for score, entry in scored if score >= threshold
                ]
            elif best_score >= 0.15:
                threshold = max(0.15, best_score * 0.6)
                chosen = [
                    entry for score, entry in scored if score >= threshold
                ]
            else:
                chosen = [entry for _, entry in scored]
            for entry in chosen:
                bbox = entry.get("bbox")
                if bbox:
                    box = list(bbox)
                    if box not in collected_boxes:
                        collected_boxes.append(box)
        if collected_boxes:
            segment.bbox = _union_bboxes(collected_boxes)
            segment.line_bboxes = collected_boxes[:64]
            updated += 1
            log.info(
                "BBox segment %.2f-%.2fs -> %s",
                segment.start_ms / 1000,
                segment.end_ms / 1000,
                segment.bbox,
            )
        else:
            log.warning(
                "Khong tim thay bbox cho segment %.2f-%.2fs: %s",
                segment.start_ms / 1000,
                segment.end_ms / 1000,
                segment.text_src[:50],
            )
    capture.release()
    return updated


def verify_burned_subtitles(
    video_path: str | Path,
    segments: list[SubtitleSegment],
    config: SubtitlesConfig,
    *,
    content_rect: tuple[int, int, int, int] | None = None,
    engine: Any | None = None,
    logger: logging.Logger | None = None,
    max_samples: int | None = None,
) -> dict[str, Any]:
    import cv2

    log = (logger or logging.getLogger("cn2yt.subtitles")).getChild("verify")
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        return {"ok": True, "skipped": True, "reason": "Khong mo duoc video kiem tra."}
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    try:
        rect = _normalize_rect(
            width, height, content_rect or detect_content_rect(video_path)
        )
    except SubtitleError:
        rect = (0, 0, width, height)
    engine = engine or _make_engine(config, log)
    if engine is None:
        capture.release()
        return {
            "ok": True,
            "skipped": True,
            "reason": "ocr_engine_unavailable",
            "checked_frames": 0,
            "remaining_cjk": [],
            "content_rect": list(rect),
            "aesthetic_warnings": [],
        }
    count = max(1, int(max_samples or config.verify_sample_frames))
    candidates = [segment for segment in segments if segment.text_src.strip()]
    times: list[int] = []
    if candidates:
        step = max(1, len(candidates) // count)
        chosen = candidates[::step][:count]
        times = [
            max(0, min(segment.end_ms - 1, (segment.start_ms + segment.end_ms) // 2))
            for segment in chosen
        ]
    else:
        duration_ms = int(frame_count / fps * 1000) if frame_count else 0
        times = [int(duration_ms * fraction) for fraction in (0.25, 0.5, 0.75)][:count]
    x0, y0, x1, y1 = rect
    boxes = compute_mask_boxes(segments, width, height, config, content_rect=rect)
    remaining: list[dict[str, Any]] = []
    checked = 0
    for moment in times:
        capture.set(cv2.CAP_PROP_POS_MSEC, float(moment))
        ok, frame = capture.read()
        if not ok or frame is None:
            continue
        active_boxes = [
            box
            for box in boxes
            if box.get("start_ms") is None
            or (
                int(box["start_ms"]) - 30 <= moment <= int(box["end_ms"]) + 30
            )
        ]
        region_texts: list[str] = []
        if active_boxes:
            for box in active_boxes:
                bx0 = max(x0, int(box["x"]))
                by0 = max(y0, int(box["y"]))
                bx1 = min(x1, int(box["x"]) + int(box["w"]))
                by1 = min(y1, int(box["y"]) + int(box["h"]))
                if bx1 <= bx0 or by1 <= by0:
                    continue
                raw = engine(frame[by0:by1, bx0:bx1])
                entries = _parse_ocr_entries(raw, 0.5)
                if entries:
                    region_texts.append(
                        " ".join(str(entry["text"]) for entry in entries)
                    )
        else:
            crop_top = max(y0, y1 - int((y1 - y0) * 0.3))
            raw = engine(frame[crop_top:y1, x0:x1])
            entries = _parse_ocr_entries(raw, 0.5)
            if entries:
                region_texts.append(
                    " ".join(str(entry["text"]) for entry in entries)
                )
        checked += 1
        text = " | ".join(region_texts)
        cjk = _CJK_RUN_RE.findall(text)
        if cjk:
            remaining.append(
                {"time_ms": int(moment), "text": text[:160], "cjk": cjk[:5]}
            )
    capture.release()
    aesthetic_warnings = (
        mask_aesthetic_warnings(boxes, config, content_rect=rect) if boxes else []
    )
    for warning in aesthetic_warnings:
        log.warning(warning)
    result: dict[str, Any] = {
        "ok": not remaining,
        "checked_frames": checked,
        "remaining_cjk": remaining,
        "content_rect": list(rect),
        "aesthetic_warnings": aesthetic_warnings,
    }
    if remaining:
        log.warning(
            "Post-burn OCR van phat hien chu Trung (%s/%s frame): %s",
            len(remaining),
            checked,
            remaining[:3],
        )
    else:
        log.info(
            "Post-burn OCR check OK: %s frame, khong con chu Trung trong vung phu de",
            checked,
        )
    return result


def find_source_srt(workdir: Path) -> Path | None:
    if not workdir.is_dir():
        return None
    candidates = [
        path
        for path in workdir.glob("*.srt")
        if path.is_file() and not path.name.startswith("subs.")
    ]
    return max(candidates, key=lambda path: path.stat().st_size) if candidates else None


def _ocr_cache_info(workdir: Path, video_path: Path, cfg: SubtitlesConfig) -> dict[str, Any] | None:
    path = workdir / "ocr_cache.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        stat = video_path.stat()
    except OSError:
        return None
    sig = payload.get("signature")
    if not isinstance(sig, dict):
        return None
    expected = {
        "video_name": video_path.name,
        "video_size": stat.st_size,
        "video_mtime_ns": stat.st_mtime_ns,
        "ocr_engine": cfg.ocr_engine,
        "ocr_mode": cfg.ocr_mode,
        "subtitle_band_ratio": cfg.subtitle_band_ratio,
        "ocr_min_confidence": cfg.ocr_min_confidence,
        "phrase_merge_enabled": cfg.phrase_merge_enabled,
        "phrase_merge_gap_ms": cfg.phrase_merge_gap_ms,
        "phrase_max_chars": cfg.phrase_max_chars,
        "phrase_merge_max_duration_ms": cfg.phrase_merge_max_duration_ms,
    }
    for key, value in expected.items():
        if sig.get(key) != value:
            return None
    try:
        cached_fps = float(sig.get("ocr_sample_fps") or 0)
        configured_fps = float(cfg.ocr_sample_fps)
    except (TypeError, ValueError):
        return None
    if cached_fps + 1e-6 < configured_fps:
        return None
    return payload


def _load_ocr_cache(workdir: Path, video_path: Path, cfg: SubtitlesConfig) -> list[SubtitleSegment] | None:
    payload = _ocr_cache_info(workdir, video_path, cfg)
    if payload is None:
        return None
    items = payload.get("segments")
    if not isinstance(items, list):
        return None
    segments: list[SubtitleSegment] = []
    for item in items:
        if not isinstance(item, dict):
            return None
        try:
            segments.append(
                SubtitleSegment(
                    start_ms=int(item.get("start_ms") or 0),
                    end_ms=int(item.get("end_ms") or 0),
                    text_src=str(item.get("text_src") or ""),
                    text_translated=str(item.get("text_translated") or ""),
                    confidence=float(item.get("confidence") or 0.0),
                    effective_start_ms=(
                        int(item["effective_start_ms"])
                        if item.get("effective_start_ms") is not None
                        else None
                    ),
                    effective_end_ms=(
                        int(item["effective_end_ms"])
                        if item.get("effective_end_ms") is not None
                        else None
                    ),
                    bbox=item.get("bbox"),
                    line_bboxes=list(item.get("line_bboxes") or []),
                    speaker_id=str(item.get("speaker_id") or ""),
                    speaker_confidence=float(item.get("speaker_confidence") or 0.0),
                    voice_id=str(item.get("voice_id") or ""),
                )
            )
        except (TypeError, ValueError):
            return None
    return segments


def _save_ocr_cache(
    workdir: Path, video_path: Path, cfg: SubtitlesConfig, segments: list[SubtitleSegment]
) -> None:
    try:
        stat = video_path.stat()
        payload = {
            "signature": {
                "video_name": video_path.name,
                "video_size": stat.st_size,
                "video_mtime_ns": stat.st_mtime_ns,
                "ocr_engine": cfg.ocr_engine,
                "ocr_mode": cfg.ocr_mode,
                "ocr_sample_fps": cfg.ocr_sample_fps,
                "subtitle_band_ratio": cfg.subtitle_band_ratio,
                "ocr_min_confidence": cfg.ocr_min_confidence,
                "phrase_merge_enabled": cfg.phrase_merge_enabled,
                "phrase_merge_gap_ms": cfg.phrase_merge_gap_ms,
                "phrase_max_chars": cfg.phrase_max_chars,
                "phrase_merge_max_duration_ms": cfg.phrase_merge_max_duration_ms,
            },
            "segments": [segment.as_dict() for segment in segments],
        }
        path = workdir / "ocr_cache.json"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def process_video_subtitles(
    video_path: Path,
    workdir: Path,
    config: Config,
    localizer: Localizer,
    *,
    source_srt: Path | None = None,
    logger: logging.Logger | None = None,
) -> SubtitleOutcome:
    cfg = config.subtitles
    log = (logger or logging.getLogger("cn2yt.subtitles"))
    if not cfg.enabled:
        return SubtitleOutcome(str(video_path), {"enabled": False})
    workdir.mkdir(parents=True, exist_ok=True)
    srt_path = source_srt or find_source_srt(workdir)
    source_kind = "srt" if srt_path else "ocr"
    if srt_path:
        segments = parse_srt_file(srt_path)
        log.info("Dung phu de co san %s: %s segment", srt_path.name, len(segments))
    else:
        cached_segments = _load_ocr_cache(workdir, video_path, cfg)
        if cached_segments is not None:
            segments = cached_segments
            log.info("Dung OCR cache: %s segment", len(segments))
        else:
            segments = extract_hardsub_segments(
                video_path, config=cfg, logger=log
            )
            if segments:
                _save_ocr_cache(workdir, video_path, cfg, segments)
    if not segments:
        info = {
            "mode": "hardsub_ocr" if source_kind == "ocr" else "hardsub_srt",
            "source_language": "zh",
            "target_language": cfg.target_language,
            "segments_count": 0,
            "translation_provider": "none",
            "translation_status": "no_segments",
            "mask_mode": cfg.mask_mode if cfg.mask_original else "none",
            "source": source_kind,
        }
        log.warning("Khong OCR/parse duoc phu de; giu video goc.")
        return SubtitleOutcome(str(video_path), info, segments)

    translation = translate_segments(
        segments, localizer, cfg.target_language, cache_dir=workdir, logger=log
    )
    source_srt_path = build_srt_file(
        segments, workdir / "subs.zh.srt", use_translation=False
    )
    target_srt_path = build_srt_file(
        segments, workdir / f"subs.{cfg.target_language}.srt"
    )
    segments_json_path = write_segments_json(segments, workdir / "segments.json")
    if translation.status != "ok" and not any(
        segment.text_translated and segment.text_translated != segment.text_src
        for segment in segments
    ):
        info = {
            "mode": "hardsub_ocr" if source_kind == "ocr" else "hardsub_srt",
            "source_language": "zh",
            "target_language": cfg.target_language,
            "segments_count": len(segments),
            "translation_provider": translation.provider_used,
            "translation_status": translation.status,
            "mask_mode": "none",
            "source": source_kind,
            "warnings": translation.warnings,
        }
        log.warning("Dich phu de that bai; khong burn de tranh chong chu.")
        return SubtitleOutcome(str(video_path), info, segments)

    info: dict[str, Any] = {
        "mode": "hardsub_ocr" if source_kind == "ocr" else "hardsub_srt",
        "source_language": "zh",
        "target_language": cfg.target_language,
        "segments_count": len(segments),
        "translation_provider": translation.provider_used,
        "translation_status": translation.status,
        "mask_mode": cfg.mask_mode if cfg.mask_original else "none",
        "ocr_mode": cfg.ocr_mode,
        "subtitle_band_ratio": cfg.subtitle_band_ratio,
        "mask_feather_px": cfg.mask_feather_px,
        "mask_blur_sigma": cfg.mask_blur_sigma,
        "source": source_kind,
        "source_srt": str(source_srt_path),
        "srt": str(target_srt_path),
        "segments_json": str(segments_json_path),
        "warnings": translation.warnings,
    }
    if cfg.mode == "softsub":
        info["mode"] = "softsub_" + source_kind
        return SubtitleOutcome(str(video_path), info, segments)

    width, height = _video_size(video_path)
    content_rect: tuple[int, int, int, int] | None = None
    if cfg.mask_from_ocr_bbox or cfg.mask_use_content_rect_fallback:
        try:
            content_rect = detect_content_rect(video_path)
        except SubtitleError as exc:
            log.warning("Khong detect duoc content rect: %s", exc)
    margin_v, placement = resolve_subtitle_margin_v(
        cfg,
        width,
        height,
        content_rect,
        has_mask=cfg.mask_original and cfg.mask_mode != "none",
    )
    ass_path = build_ass_file(
        segments,
        workdir / "subs_translated.ass",
        cfg,
        play_res=(width, height),
        margin_v=margin_v,
    )
    output = workdir / "edited_translated.mp4"
    burn = mask_original_subtitle_and_burn(
        video_path,
        output,
        ass_path,
        cfg,
        ffmpeg_path=config.editor.ffmpeg_path,
        crf=config.editor.crf,
        preset=config.editor.preset,
        segments=segments,
        content_rect=content_rect,
        logger=log,
    )
    info["ass"] = str(ass_path)
    info["burned_path"] = str(burn)
    info["content_rect"] = list(content_rect) if content_rect else None
    info["subtitle_placement"] = placement
    info["subtitle_margin_v"] = margin_v
    info["segments_with_bbox"] = sum(1 for segment in segments if segment.bbox)
    info["mask_boxes_count"] = len(
        compute_mask_boxes(
            segments, width, height, cfg, content_rect=content_rect
        )
    )
    if cfg.verify_after_burn:
        try:
            verification = verify_burned_subtitles(
                burn,
                segments,
                cfg,
                content_rect=content_rect,
                logger=log,
            )
        except Exception as exc:
            verification = {"ok": True, "skipped": True, "reason": str(exc)}
        info["post_burn_check"] = verification
        if not verification.get("ok", True):
            log.warning(
                "Canh bao: sau burn van con chu Trung trong vung phu de: %s",
                verification.get("remaining_cjk"),
            )
    return SubtitleOutcome(str(burn), info, segments)
