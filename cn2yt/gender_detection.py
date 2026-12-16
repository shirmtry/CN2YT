from __future__ import annotations

import logging
import wave
from pathlib import Path

import numpy as np


def _detect_with_ina(audio_path: Path, logger: logging.Logger) -> str | None:
    try:
        from inaSpeechSegmenter import Segmenter
    except ImportError:
        return None
    try:
        segmenter = Segmenter()
        segments = segmenter(str(audio_path))
        totals = {"male": 0.0, "female": 0.0}
        for label, start, end in segments:
            if label in totals:
                totals[label] += max(0.0, float(end) - float(start))
        if totals["male"] == 0 and totals["female"] == 0:
            return None
        return "male" if totals["male"] >= totals["female"] else "female"
    except Exception as exc:
        logger.warning("inaSpeechSegmenter loi: %s", exc)
        return None


def _pitch_fallback(audio_path: Path, logger: logging.Logger) -> str:
    try:
        with wave.open(str(audio_path), "rb") as handle:
            channels = handle.getnchannels()
            rate = handle.getframerate()
            width = handle.getsampwidth()
            frames = handle.readframes(handle.getnframes())
    except (OSError, wave.Error) as exc:
        logger.warning("Khong doc duoc WAV cho gender detection: %s", exc)
        return "unknown"
    if width != 2:
        return "unknown"
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if rate <= 0 or samples.size == 0:
        return "unknown"
    window = max(1, int(rate * 0.04))
    min_lag = max(1, int(rate / 400))
    max_lag = min(window - 1, int(rate / 60))
    pitches: list[float] = []
    for start in range(0, samples.size - window, window):
        chunk = samples[start : start + window]
        energy = float(np.sqrt(np.mean(chunk * chunk)))
        if energy < 250:
            continue
        centered = chunk - float(np.mean(chunk))
        corr = np.correlate(centered, centered, mode="full")[window - 1 :]
        if corr.size <= max_lag:
            continue
        region = corr[min_lag : max_lag + 1]
        if region.size == 0:
            continue
        lag = int(np.argmax(region)) + min_lag
        if lag > 0 and corr[lag] > 0:
            pitches.append(rate / lag)
    if len(pitches) < 5:
        return "unknown"
    median = float(np.median(pitches))
    logger.info("Pitch fallback: median f0=%.1f Hz (%s windows)", median, len(pitches))
    if median < 165:
        return "male"
    if median > 180:
        return "female"
    return "unknown"


def detect_gender(audio_path: str | Path, logger: logging.Logger | None = None) -> str:
    path = Path(audio_path)
    log = (logger or logging.getLogger("cn2yt.gender")).getChild("gender")
    if not path.is_file():
        log.warning("Khong thay audio: %s", path)
        return "unknown"
    result = _detect_with_ina(path, log)
    if result:
        return result
    result = _pitch_fallback(path, log)
    if result == "unknown":
        log.warning("Khong xac dinh duoc gioi tinh giong; dung voice unknown.")
    return result
