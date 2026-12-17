from __future__ import annotations

import hashlib
import logging
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np


class VoiceAssignmentError(ValueError):
    """Voice khong hop le hoac khong the gan voice nhat quan."""


# Danh muc thuc te tu Edge TTS list_voices (locale vi-VN), kiem tra 2026-12-16.
EDGE_VIETNAMESE_VOICES: list[dict[str, str]] = [
    {
        "voice_id": "vi-VN-HoaiMyNeural",
        "provider": "edge",
        "gender": "female",
        "locale": "vi-VN",
    },
    {
        "voice_id": "vi-VN-NamMinhNeural",
        "provider": "edge",
        "gender": "male",
        "locale": "vi-VN",
    },
    # Verified multilingual Edge voices (ASR transcribed Vietnamese correctly).
    {
        "voice_id": "en-US-AvaMultilingualNeural",
        "provider": "edge",
        "gender": "female",
        "locale": "en-US",
    },
    {
        "voice_id": "en-US-AndrewMultilingualNeural",
        "provider": "edge",
        "gender": "male",
        "locale": "en-US",
    },
    {
        "voice_id": "en-US-EmmaMultilingualNeural",
        "provider": "edge",
        "gender": "female",
        "locale": "en-US",
    },
    {
        "voice_id": "en-US-BrianMultilingualNeural",
        "provider": "edge",
        "gender": "male",
        "locale": "en-US",
    },
]


def available_vietnamese_voices(provider: str = "edge") -> list[dict[str, str]]:
    provider = str(provider or "edge").lower().strip()
    if provider == "edge":
        return [dict(item) for item in EDGE_VIETNAMESE_VOICES]
    return []


def validate_voice_id(voice_id: str, provider: str = "edge") -> bool:
    text = str(voice_id or "").strip()
    if not text:
        return False
    if str(provider or "edge").lower().strip() == "edge":
        return any(item["voice_id"] == text for item in EDGE_VIETNAMESE_VOICES)
    return bool(text)


def _deterministic_index(seed: str, size: int) -> int:
    if size <= 0:
        return 0
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % size


def _extract_wav(video: Path, output_wav: Path, ffmpeg_path: str) -> bool:
    try:
        output_wav.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
                "-c:a", "pcm_s16le", str(output_wav),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )
        return proc.returncode == 0 and output_wav.is_file() and output_wav.stat().st_size > 44
    except (OSError, subprocess.TimeoutExpired):
        return False


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    try:
        with wave.open(str(path), "rb") as handle:
            channels = handle.getnchannels()
            rate = handle.getframerate()
            width = handle.getsampwidth()
            frames = handle.readframes(handle.getnframes())
    except (OSError, wave.Error):
        return np.array([], dtype=np.float32), 0
    if width != 2 or rate <= 0 or not frames:
        return np.array([], dtype=np.float32), rate
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, int(rate)


def estimate_segment_f0(
    samples: np.ndarray,
    rate: int,
    start_ms: int,
    end_ms: int,
    *,
    min_energy: float = 250.0,
) -> dict[str, Any]:
    if rate <= 0 or samples.size == 0:
        return {"f0_hz": 0.0, "voiced_windows": 0, "confidence": 0.0}
    start = max(0, int(rate * max(0, start_ms) / 1000))
    end = min(samples.size, int(rate * max(0, end_ms) / 1000))
    if end - start < int(rate * 0.04):
        return {"f0_hz": 0.0, "voiced_windows": 0, "confidence": 0.0}
    chunk_all = samples[start:end]
    window = max(1, int(rate * 0.04))
    min_lag = max(1, int(rate / 400))
    max_lag = min(window - 1, int(rate / 60))
    if max_lag <= min_lag:
        return {"f0_hz": 0.0, "voiced_windows": 0, "confidence": 0.0}
    pitches: list[float] = []
    total_windows = 0
    for offset in range(0, chunk_all.size - window, window):
        total_windows += 1
        chunk = chunk_all[offset : offset + window]
        energy = float(np.sqrt(np.mean(chunk * chunk)))
        if energy < min_energy:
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
    if len(pitches) < 3:
        return {"f0_hz": 0.0, "voiced_windows": len(pitches), "confidence": 0.0}
    median = float(np.median(pitches))
    confidence = min(1.0, len(pitches) / max(5.0, total_windows * 0.35))
    return {"f0_hz": round(median, 2), "voiced_windows": len(pitches), "confidence": round(confidence, 3)}


def analyze_segment_pitches(
    video_path: str | Path,
    segments: list[Any],
    config: Any,
    workdir: str | Path,
    logger: logging.Logger | None = None,
) -> list[dict[str, Any]]:
    log = logger or logging.getLogger("cn2yt.voice")
    work = Path(workdir)
    wav_path = work / "speaker_source.wav"
    if not _extract_wav(Path(video_path), wav_path, config.editor.ffmpeg_path):
        log.warning("Khong extract duoc audio goc cho speaker analysis; dung 1 narrator.")
        return [
            {
                "segment_id": f"seg_{index:04d}",
                "start_ms": int(getattr(seg, "start_ms", 0)),
                "end_ms": int(getattr(seg, "end_ms", 0)),
                "f0_hz": 0.0,
                "voiced_windows": 0,
                "confidence": 0.0,
            }
            for index, seg in enumerate(segments, start=1)
        ]
    samples, rate = _read_wav(wav_path)
    features: list[dict[str, Any]] = []
    for index, seg in enumerate(segments, start=1):
        start_ms = int(getattr(seg, "effective_start_ms", None) or getattr(seg, "start_ms", 0) or 0)
        end_ms = int(getattr(seg, "effective_end_ms", None) or getattr(seg, "end_ms", 0) or 0)
        pitch = estimate_segment_f0(samples, rate, start_ms, end_ms)
        features.append(
            {
                "segment_id": f"seg_{index:04d}",
                "start_ms": start_ms,
                "end_ms": end_ms,
                **pitch,
            }
        )
    return features


def assign_speakers_from_features(
    features: list[dict[str, Any]],
    *,
    confidence_threshold: float = 0.35,
    min_separation_hz: float = 22.0,
    male_max_hz: float = 165.0,
    female_min_hz: float = 180.0,
) -> dict[str, Any]:
    """Gan speaker_id nhat quan; chi tach 2 speaker khi pitch ro rang luong cuc."""
    count = len(features)
    if count == 0:
        return {
            "speaker_count": 0,
            "detection_method": "none",
            "speakers": {},
            "assignments": [],
            "warnings": [],
        }
    confident = [
        f for f in features
        if float(f.get("f0_hz") or 0) > 0 and float(f.get("confidence") or 0) >= confidence_threshold
    ]
    low = [f for f in confident if float(f["f0_hz"]) <= male_max_hz]
    high = [f for f in confident if float(f["f0_hz"]) >= female_min_hz]
    ambiguity: list[str] = []
    assignments: list[dict[str, Any]] = []

    if low and high:
        low_center = float(np.median([float(f["f0_hz"]) for f in low]))
        high_center = float(np.median([float(f["f0_hz"]) for f in high]))
        separation = high_center - low_center
        if separation >= min_separation_hz:
            speakers: dict[str, dict[str, Any]] = {
                "speaker_01": {
                    "gender": "male",
                    "confidence": round(min(1.0, float(np.mean([float(f["confidence"]) for f in low]))), 3),
                    "detection_method": "pitch_bimodal",
                    "median_f0_hz": round(low_center, 2),
                },
                "speaker_02": {
                    "gender": "female",
                    "confidence": round(min(1.0, float(np.mean([float(f["confidence"]) for f in high]))), 3),
                    "detection_method": "pitch_bimodal",
                    "median_f0_hz": round(high_center, 2),
                },
            }
            for feature in features:
                f0 = float(feature.get("f0_hz") or 0)
                conf = float(feature.get("confidence") or 0)
                uncertain = False
                if conf < confidence_threshold or f0 <= 0:
                    speaker_id = "speaker_01"
                    uncertain = True
                    ambiguity.append(str(feature.get("segment_id") or ""))
                elif f0 <= male_max_hz:
                    speaker_id = "speaker_01"
                elif f0 >= female_min_hz:
                    speaker_id = "speaker_02"
                else:
                    distance_low = abs(f0 - low_center)
                    distance_high = abs(f0 - high_center)
                    if min(distance_low, distance_high) <= min_separation_hz / 2 + 18:
                        speaker_id = "speaker_01" if distance_low <= distance_high else "speaker_02"
                    else:
                        speaker_id = "speaker_01"
                        uncertain = True
                        ambiguity.append(str(feature.get("segment_id") or ""))
                assignments.append(
                    {
                        "segment_id": str(feature.get("segment_id") or ""),
                        "speaker_id": speaker_id,
                        "speaker_confidence": round(conf if not uncertain else min(conf, confidence_threshold * 0.8), 3),
                        "f0_hz": f0,
                        "uncertain": uncertain,
                    }
                )
            warnings: list[str] = []
            if ambiguity:
                warnings.append(
                    "Mot so segment co pitch khong ro rang; gan vao narrator speaker_01: "
                    + ", ".join(a for a in ambiguity if a)
                )
            return {
                "speaker_count": 2,
                "detection_method": "pitch_bimodal",
                "speakers": speakers,
                "assignments": assignments,
                "warnings": warnings,
            }

    # Mot speaker hoac khong du bang chung: dung 1 giong nhat quan.
    confident_any = confident
    gender = "unknown"
    confidence = 0.0
    if confident_any:
        low_count = len(low)
        high_count = len(high)
        if low_count and not high_count:
            gender = "male"
        elif high_count and not low_count:
            gender = "female"
        confidence = round(float(np.mean([float(f["confidence"]) for f in confident_any])), 3)
    for feature in features:
        assignments.append(
            {
                "segment_id": str(feature.get("segment_id") or ""),
                "speaker_id": "speaker_01",
                "speaker_confidence": confidence,
                "f0_hz": float(feature.get("f0_hz") or 0),
                "uncertain": float(feature.get("confidence") or 0) < confidence_threshold,
            }
        )
    return {
        "speaker_count": 1,
        "detection_method": "single_speaker_pitch" if gender != "unknown" else "fallback_narrator",
        "speakers": {
            "speaker_01": {
                "gender": gender,
                "confidence": confidence,
                "detection_method": "single_speaker_pitch" if gender != "unknown" else "fallback_narrator",
                "median_f0_hz": round(
                    float(np.median([float(f["f0_hz"]) for f in confident_any])), 2
                ) if confident_any else 0.0,
            }
        },
        "assignments": assignments,
        "warnings": [] if gender != "unknown" else [
            "Khong du do tin cay pitch de xac dinh giong; dung 1 narrator co dinh."
        ],
    }


def assign_voices_to_speakers(
    video_id: str,
    speaker_info: dict[str, Any],
    config: Any,
    *,
    existing_mapping: dict[str, Any] | None = None,
    remap_voices: bool = False,
) -> dict[str, Any]:
    cfg = config.dubbing
    provider = str(cfg.provider or "edge").lower().strip()
    catalog = available_vietnamese_voices(provider)
    configured_pool = [str(v).strip() for v in (getattr(cfg, "voice_pool", None) or []) if str(v).strip()]
    if configured_pool:
        valid_ids = {item["voice_id"] for item in catalog}
        invalid = [v for v in configured_pool if v not in valid_ids]
        if invalid:
            raise VoiceAssignmentError(
                f"Voice ID khong hop le trong dubbing.voice_pool: {', '.join(invalid)}"
            )
        catalog = [item for item in catalog if item["voice_id"] in configured_pool]
    if not catalog:
        raise VoiceAssignmentError(f"Khong co voice Vietnamese nao cho provider {provider}.")
    voices_by_id = {item["voice_id"]: item for item in catalog}
    speakers = speaker_info.get("speakers") if isinstance(speaker_info.get("speakers"), dict) else {}
    ordered_ids = sorted(speakers.keys()) or ["speaker_01"]
    warnings: list[str] = []

    fixed_voice = str(cfg.voice or "").strip()
    if fixed_voice and not validate_voice_id(fixed_voice, provider):
        raise VoiceAssignmentError(f"Voice ID khong hop le cho provider {provider}: {fixed_voice}")

    previous: dict[str, Any] = {}
    if not remap_voices and isinstance(existing_mapping, dict):
        raw_speakers = existing_mapping.get("speakers")
        if isinstance(raw_speakers, dict):
            for sid, item in raw_speakers.items():
                if isinstance(item, dict):
                    vid = str(item.get("voice_id") or "")
                    if validate_voice_id(vid, provider):
                        previous[str(sid)] = vid
                    else:
                        warnings.append(f"Bo qua voice mapping cu khong hop le cho {sid}: {vid}")

    mapping_speakers: dict[str, dict[str, Any]] = {}
    used: set[str] = set()
    if fixed_voice:
        if len(ordered_ids) > 1:
            warnings.append(
                "dubbing.voice duoc dat co dinh; tat ca speaker dung cung mot voice "
                f"({fixed_voice}), khong the tach giong."
            )
        for sid in ordered_ids:
            info = speakers.get(sid) if isinstance(speakers.get(sid), dict) else {}
            mapping_speakers[sid] = {
                "voice_id": fixed_voice,
                "provider": provider,
                "gender": voices_by_id.get(fixed_voice, {}).get("gender", "unknown"),
                "confidence": float(info.get("confidence") or 0.0),
                "detection_method": str(info.get("detection_method") or ""),
                "detected_gender": str(info.get("gender") or "unknown"),
            }
            used.add(fixed_voice)
    else:
        for sid in ordered_ids:
            info = speakers.get(sid) if isinstance(speakers.get(sid), dict) else {}
            detected_gender = str(info.get("gender") or "unknown").lower()
            chosen = previous.get(sid, "")
            if not chosen:
                candidates = [item for item in catalog if item["voice_id"] not in used]
                if not candidates:
                    candidates = list(catalog)
                    warnings.append(
                        f"Voice pool chi co {len(catalog)} voice Vietnamese; "
                        f"khong du voice khac cho {sid}."
                    )
                preferred = ""
                if detected_gender in ("male", "female"):
                    match = [item for item in candidates if item["gender"] == detected_gender]
                    if match:
                        preferred = match[0]["voice_id"]
                if not preferred:
                    index = _deterministic_index(f"{video_id}:{sid}", len(candidates))
                    preferred = candidates[index]["voice_id"]
                chosen = preferred
            if not validate_voice_id(chosen, provider):
                raise VoiceAssignmentError(f"Voice ID khong hop le: {chosen}")
            used.add(chosen)
            voice_entry = voices_by_id.get(chosen, {})
            mapping_speakers[sid] = {
                "voice_id": chosen,
                "provider": provider,
                "gender": voice_entry.get("gender", "unknown"),
                "confidence": float(info.get("confidence") or 0.0),
                "detection_method": str(info.get("detection_method") or ""),
                "detected_gender": detected_gender,
                "reused_previous_mapping": bool(previous.get(sid) == chosen and not remap_voices),
            }

    unique_voices = {item["voice_id"] for item in mapping_speakers.values()}
    speaker_count = int(speaker_info.get("speaker_count") or len(mapping_speakers))
    if len(mapping_speakers) > len(unique_voices):
        warnings.append(
            f"Can {len(mapping_speakers)} speaker nhung chi co {len(unique_voices)} voice kha dung; "
            "mot so speaker se dung chung voice (khong doi giong trong noi dung cua cung speaker)."
        )
    if len(unique_voices) < min(len(mapping_speakers), len(catalog)):
        warnings.append(
            f"So voice phan biet ({len(unique_voices)}) nho hon so speaker ({len(mapping_speakers)}) "
            f"du voice pool co {len(catalog)} voice."
        )
    return {
        "video_id": video_id,
        "provider": provider,
        "available_voice_count": len(catalog),
        "speaker_count": speaker_count,
        "speakers": mapping_speakers,
        "unique_speech_voice_count": len(unique_voices),
        "unique_speech_speaker_count": len(mapping_speakers),
        "detection_method": str(speaker_info.get("detection_method") or ""),
        "warnings": warnings,
        "remap_applied": bool(remap_voices),
        "reused_existing_mapping": bool(previous and not remap_voices),
    }


def voice_catalog_report() -> dict[str, Any]:
    return {
        "checked_at": "2026-12-16",
        "source": "edge-tts list_voices locale vi-VN",
        "providers": {
            "edge": {
                "configured_primary": True,
                "vietnamese_voices": available_vietnamese_voices("edge"),
                "voice_count": len(available_vietnamese_voices("edge")),
            },
            "openai_compatible": {
                "configured_primary": False,
                "vietnamese_voices": [],
                "note": "Khong co catalog voice Vietnamese xac minh tu provider tra phi; khong dung de tranh thay doi provider khong duoc cau hinh.",
            },
        },
    }
