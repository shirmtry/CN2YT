from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from .config import Config, DubbingConfig, OpenAICompatibleTTSConfig
from .errors import PipelineError
from .subtitles import SubtitleSegment
from .voice_engine import (
    VoiceAssignmentError,
    analyze_segment_pitches,
    assign_speakers_from_features,
    assign_voices_to_speakers,
    validate_voice_id,
)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class DubbingError(PipelineError):
    pass


@dataclass
class DubbingSegmentInfo:
    index: int
    start_ms: int
    end_ms: int
    text: str
    provider: str
    tts_duration_ms: int
    target_ms: int
    speed: float
    audio_path: str
    effective_start_ms: int | None = None
    effective_end_ms: int | None = None
    overflow_ms: int = 0
    cascade_shift_ms: int = 0
    trimmed: bool = False
    voice_used: str = ""
    cached: bool = False
    speaker_id: str = ""
    speaker_confidence: float = 0.0
    segment_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "segment_id": self.segment_id or f"seg_{self.index:04d}",
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
            "text_vi": self.text,
            "provider": self.provider,
            "tts_provider": self.provider,
            "tts_duration_ms": self.tts_duration_ms,
            "target_ms": self.target_ms,
            "speed": round(self.speed, 4),
            "audio_path": self.audio_path,
            "effective_start_ms": self.effective_start_ms,
            "effective_end_ms": self.effective_end_ms,
            "overflow_ms": self.overflow_ms,
            "cascade_shift_ms": self.cascade_shift_ms,
            "trimmed": self.trimmed,
            "voice_used": self.voice_used,
            "voice_id": self.voice_used,
            "speaker_id": self.speaker_id,
            "speaker_confidence": round(self.speaker_confidence, 4),
            "cached": self.cached,
        }


@dataclass
class DubbingPhraseFailure:
    phrase_index: int
    text: str
    error_code: str = "tts_error"
    retries: int = 0
    providers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "phrase_index": self.phrase_index,
            "text": self.text,
            "error_code": self.error_code,
            "retries": self.retries,
            "providers": self.providers,
            "errors": self.errors,
        }


@dataclass
class DubbingReport:
    provider_used: str = "none"
    status: str = "failed"
    audio_mode: str = "duck"
    voice: str = ""
    segments_count: int = 0
    segments_before_merge: int = 0
    phrases_merged: int = 0
    cascade_shift_ms: int = 0
    trimmed_count: int = 0
    output: str = ""
    duration_ms: int = 0
    source_gender: str = "unknown"
    voice_fallback_used: bool = False
    warnings: list[str] = field(default_factory=list)
    segments: list[DubbingSegmentInfo] = field(default_factory=list)
    failed_phrases: list[DubbingPhraseFailure] = field(default_factory=list)
    speaker_count: int = 0
    speakers: dict[str, dict[str, Any]] = field(default_factory=dict)
    voice_mapping: dict[str, Any] = field(default_factory=dict)
    unique_speech_speaker_count: int = 0
    unique_speech_voice_count: int = 0
    detection_method: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "provider": self.provider_used,
            "voice": self.voice,
            "voice_used": self.voice,
            "source_gender": self.source_gender,
            "audio_mode": self.audio_mode,
            "segments_count": self.segments_count,
            "phrases_count": self.segments_count,
            "segments_before_merge": self.segments_before_merge,
            "phrases_merged": self.phrases_merged,
            "trimmed_count": self.trimmed_count,
            "failed_count": len(self.failed_phrases),
            "failed_phrases": [item.as_dict() for item in self.failed_phrases],
            "cascade_shift_ms": self.cascade_shift_ms,
            "voice_fallback_used": self.voice_fallback_used,
            "speaker_count": self.speaker_count,
            "speakers": self.speakers,
            "voice_mapping": self.voice_mapping,
            "speaker_voice_mapping": self.voice_mapping,
            "unique_speech_speaker_count": self.unique_speech_speaker_count,
            "unique_speech_voice_count": self.unique_speech_voice_count,
            "detection_method": self.detection_method,
            "status": self.status,
            "warnings": self.warnings,
        }

    def as_report_dict(self) -> dict[str, Any]:
        payload = self.as_dict()
        payload["segments"] = [segment.as_dict() for segment in self.segments]
        payload["output"] = self.output
        payload["duration_ms"] = self.duration_ms
        return payload


class TTSProvider(ABC):
    name = "base"

    @abstractmethod
    def synthesize(self, text: str, voice: str, out_path: Path) -> Path:
        raise NotImplementedError


def edge_effective_rate(text: str, config: DubbingConfig) -> str:
    rate = (config.rate or "+0%").strip()
    if rate in ("+0%", "0%", ""):
        if len(text) > 70:
            return "+12%"
        if len(text) > 35:
            return "+8%"
    return rate


def _tts_error_code(exc: BaseException | None) -> str:
    if exc is None:
        return "tts_error"
    code = getattr(exc, "error_code", "")
    if code:
        return str(code)
    text = str(exc)
    match = re.search(r"close code\s+(\d+)", text, re.IGNORECASE)
    if match:
        return f"edge_close_{match.group(1)}"
    match = re.search(r"HTTP\s+(\d{3})", text)
    if match:
        return f"http_{match.group(1)}"
    lowered = text.lower()
    if "timeout" in lowered or "timed out" in lowered:
        return "timeout"
    if "thieu edge-tts" in lowered:
        return "edge_missing"
    return "tts_error"


class EdgeTTSProvider(TTSProvider):
    name = "edge"

    def __init__(self, config: DubbingConfig, logger: logging.Logger) -> None:
        self.config = config
        self.log = logger
        self._cooldown_until = 0.0

    def synthesize(
        self,
        text: str,
        voice: str,
        out_path: Path,
        *,
        max_attempts: int | None = None,
    ) -> Path:
        if self._cooldown_until and time.monotonic() < self._cooldown_until:
            remaining = self._cooldown_until - time.monotonic()
            error = DubbingError(f"edge-tts dang tam nghi cooldown con {remaining:.1f}s")
            error.error_code = "edge_cooldown"
            error.retries = 0
            raise error
        try:
            import edge_tts
        except ImportError as exc:
            error = DubbingError("Thieu edge-tts. Chay: pip install edge-tts")
            error.error_code = "edge_missing"
            error.retries = 0
            raise error from exc

        rate = edge_effective_rate(text, self.config)

        async def _save() -> None:
            communicate = edge_tts.Communicate(
                text,
                voice=voice,
                rate=rate,
                pitch=self.config.pitch,
                connect_timeout=8,
                receive_timeout=45,
                max_retries=0,
            )
            await communicate.save(str(out_path))

        out_path.parent.mkdir(parents=True, exist_ok=True)
        request_delay_ms = max(0, int(getattr(self.config, "tts_request_delay_ms", 0) or 0))
        if request_delay_ms > 0:
            time.sleep((request_delay_ms + random.uniform(0, request_delay_ms * 0.25)) / 1000.0)
        attempts = max(
            1,
            int(max_attempts)
            if max_attempts is not None
            else int(self.config.tts_retry_attempts),
        )
        base_ms = max(100, int(self.config.tts_retry_base_ms))
        max_ms = max(base_ms, int(self.config.tts_retry_max_ms))
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                try:
                    asyncio.run(_save())
                except RuntimeError as loop_error:
                    if "cannot be called from a running event loop" not in str(loop_error):
                        raise
                    loop = asyncio.new_event_loop()
                    try:
                        loop.run_until_complete(_save())
                    finally:
                        loop.close()
                if out_path.is_file() and out_path.stat().st_size > 0:
                    return out_path
                raise DubbingError("edge-tts khong tao duoc audio.")
            except Exception as exc:
                last_error = exc
                delay_ms = min(max_ms, base_ms * (2 ** (attempt - 1)))
                jitter_ms = random.uniform(0, delay_ms * 0.25)
                wait_seconds = (delay_ms + jitter_ms) / 1000.0
                code = _tts_error_code(exc)
                self.log.warning(
                    "edge-tts loi lan %s/%s | code=%s | backoff=%.1fs: %s",
                    attempt,
                    attempts,
                    code,
                    wait_seconds if attempt < attempts else 0.0,
                    exc,
                )
                if attempt < attempts:
                    time.sleep(wait_seconds)
        cooldown = max(0, int(getattr(self.config, "tts_cooldown_seconds", 0) or 0))
        if cooldown > 0:
            self._cooldown_until = time.monotonic() + cooldown
        error = DubbingError(f"edge-tts that bai sau {attempts} lan: {last_error}")
        error.error_code = _tts_error_code(last_error)
        error.retries = attempts
        raise error


class OpenAICompatibleTTSProvider(TTSProvider):
    name = "openai_compatible"

    def __init__(self, config: OpenAICompatibleTTSConfig, logger: logging.Logger) -> None:
        self.config = config
        self.log = logger

    @property
    def api_key(self) -> str:
        return self.config.effective_api_key

    def _redact(self, value: object) -> str:
        text = str(value or "")
        key = self.api_key
        if key:
            text = text.replace(key, "<redacted>")
        text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-]+", "Bearer <redacted>", text)
        return _ANSI.sub("", text)[:500]

    def synthesize(self, text: str, voice: str, out_path: Path) -> Path:
        key = self.api_key
        if not key:
            raise DubbingError("Thieu TOKENROUTER_API_KEY/OPENAI_API_KEY cho TTS.")
        url = self.config.base_url.rstrip("/") + "/audio/speech"
        payload = {
            "model": self.config.model,
            "input": text,
            "voice": voice or self.config.voice,
            "response_format": "mp3",
        }
        try:
            response = requests.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                timeout=self.config.timeout_seconds,
            )
        except requests.RequestException as exc:
            error = DubbingError(f"TTS network error: {self._redact(exc)}")
            error.error_code = "network_error"
            error.retries = 1
            raise error from exc
        if response.status_code >= 400:
            error = DubbingError(
                f"TTS HTTP {response.status_code}: {self._redact(response.text)}"
            )
            error.error_code = f"http_{response.status_code}"
            error.retries = 1
            raise error
        if not response.content:
            error = DubbingError("TTS tra ve audio rong.")
            error.error_code = "empty_audio"
            error.retries = 1
            raise error
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(response.content)
        return out_path


def _provider_chain(config: DubbingConfig) -> list[str]:
    chain = [config.provider, *config.fallback_providers]
    result: list[str] = []
    for provider in chain:
        provider = provider.lower().strip()
        if provider in ("edge", "openai_compatible") and provider not in result:
            result.append(provider)
    return result


def make_provider(name: str, config: DubbingConfig, logger: logging.Logger) -> TTSProvider:
    if name == "openai_compatible":
        return OpenAICompatibleTTSProvider(config.openai_compatible, logger)
    return EdgeTTSProvider(config, logger)


def synthesize_segment(
    text: str,
    voice: str,
    out_mp3: str | Path,
    *,
    provider: TTSProvider | None = None,
    config: DubbingConfig | None = None,
    logger: logging.Logger | None = None,
) -> Path:
    output = Path(out_mp3)
    if provider is None:
        cfg = config or DubbingConfig(enabled=True)
        provider = make_provider(cfg.provider, cfg, logger or logging.getLogger("cn2yt.dubbing"))
    return provider.synthesize(text, voice, output)


def tts_cache_path(
    config: Config,
    provider_name: str,
    text: str,
    voice: str,
    rate: str,
    *,
    video_id: str = "",
    segment_id: str = "",
    speaker_id: str = "",
) -> Path:
    key_parts = [video_id, segment_id, speaker_id, provider_name, voice, text, rate]
    digest = hashlib.sha256("\0".join(key_parts).encode("utf-8")).hexdigest()
    return Path(config.app.workdir) / "_tts_cache" / provider_name / f"{digest}.mp3"


def _tts_rate_for_provider(config: Config, provider_name: str, text: str) -> str:
    if provider_name == "edge":
        return edge_effective_rate(text, config.dubbing)
    return (config.dubbing.rate or "+0%").strip()


def _fallback_voice(config: DubbingConfig, voice: str) -> str:
    male = str(config.voice_map.get("male") or "").strip()
    female = str(config.voice_map.get("female") or "").strip()
    if not male or not female or male == female:
        return ""
    if voice == male:
        return female
    if voice == female:
        return male
    return female


def _synthesize_with_cache(
    provider: TTSProvider,
    provider_name: str,
    text: str,
    voice: str,
    out_path: Path,
    config: Config,
    logger: logging.Logger,
    *,
    max_attempts: int | None = None,
    video_id: str = "",
    segment_id: str = "",
    speaker_id: str = "",
) -> tuple[int, bool]:
    cfg = config.dubbing
    rate = _tts_rate_for_provider(config, provider_name, text)
    cache_path = tts_cache_path(
        config,
        provider_name,
        text,
        voice,
        rate,
        video_id=video_id,
        segment_id=segment_id,
        speaker_id=speaker_id,
    )
    if (
        cfg.tts_cache_enabled
        and cache_path.is_file()
        and cache_path.stat().st_size > 0
    ):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cache_path, out_path)
        logger.info("TTS cache hit | provider=%s voice=%s key=%s", provider_name, voice, cache_path.stem[:12])
        return 0, True
    if max_attempts is not None and isinstance(provider, EdgeTTSProvider):
        provider.synthesize(text, voice, out_path, max_attempts=max_attempts)
    else:
        provider.synthesize(text, voice, out_path)
    if cfg.tts_cache_enabled and out_path.is_file() and out_path.stat().st_size > 0:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out_path, cache_path)
        except OSError as exc:
            logger.warning("Khong ghi duoc TTS cache: %s", exc)
    return 0, False


def _write_dubbing_report(report: DubbingReport, directory: Path) -> Path:
    path = Path(directory) / "dubbing_report.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(report.as_report_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if report.voice_mapping:
            mapping_path = Path(directory) / "speaker_voice_mappings.json"
            mapping_path.write_text(
                json.dumps(report.voice_mapping, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    except OSError as exc:
        logging.getLogger("cn2yt.dubbing").warning(
            "Khong ghi duoc dubbing_report.json: %s", exc
        )
    return path


def probe_duration_ms(path: str | Path, ffprobe_path: str = "ffprobe") -> int:
    try:
        result = subprocess.run(
            [
                ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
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
        if result.returncode == 0:
            return int(float((result.stdout or "").strip()) * 1000)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return 0


def compute_speedup(
    tts_duration_ms: int,
    target_duration_ms: int,
    max_speedup: float = 1.15,
    min_speedup: float = 0.95,
) -> float:
    if target_duration_ms <= 0 or tts_duration_ms <= 0:
        return 1.0
    ratio = tts_duration_ms / target_duration_ms
    if ratio <= 1.05:
        return 1.0
    return max(min_speedup, min(max_speedup, ratio))


def align_segments(
    segments: list[SubtitleSegment],
    config: DubbingConfig,
    total_duration_ms: int = 0,
) -> list[SubtitleSegment]:
    ordered = sorted(segments, key=lambda segment: segment.start_ms)
    for index, segment in enumerate(ordered):
        segment.effective_start_ms = segment.start_ms
        segment.effective_end_ms = segment.end_ms
    if not config.segment_rebalance:
        return ordered
    pad = max(0, config.silence_pad_ms)
    for index, segment in enumerate(ordered):
        text_length = max(2, len((segment.text_translated or segment.text_src).strip()))
        min_needed = max(300, int(text_length * 80))
        current_end = segment.effective_end_ms or segment.end_ms
        next_start = (
            (ordered[index + 1].effective_start_ms or ordered[index + 1].start_ms)
            if index + 1 < len(ordered)
            else (total_duration_ms or current_end + min_needed)
        )
        max_end = max(segment.start_ms, next_start - pad)
        if current_end - segment.start_ms < min_needed:
            current_end = min(max_end, segment.start_ms + min_needed)
        gap = next_start - current_end
        if gap > 500:
            current_end = min(max_end, current_end + min(300, gap - 200))
        if total_duration_ms:
            current_end = min(current_end, total_duration_ms)
        segment.effective_end_ms = max(segment.start_ms + 100, current_end)
    return ordered


def _join_phrase(left: str, right: str) -> str:
    left = (left or "").strip()
    right = (right or "").strip()
    if not left:
        return right
    if not right:
        return left
    return f"{left} {right}"


def merge_phrase_segments(
    segments: list[SubtitleSegment],
    config: DubbingConfig,
) -> list[SubtitleSegment]:
    ordered = sorted(segments, key=lambda segment: segment.start_ms)
    options = config.phrase_merge
    def clone(segment: SubtitleSegment) -> SubtitleSegment:
        return SubtitleSegment(
            segment.start_ms,
            segment.end_ms,
            segment.text_src,
            segment.text_translated,
            segment.confidence,
            segment.effective_start_ms,
            segment.effective_end_ms,
            list(segment.bbox) if segment.bbox else None,
            [list(box) for box in segment.line_bboxes],
            segment.speaker_id,
            segment.speaker_confidence,
            segment.voice_id,
        )

    if not options.enabled or len(ordered) < 2:
        return [clone(segment) for segment in ordered]

    merged: list[SubtitleSegment] = []
    for segment in ordered:
        candidate = clone(segment)
        if not merged:
            merged.append(candidate)
            continue
        previous = merged[-1]
        gap_ms = candidate.start_ms - previous.end_ms
        combined_text = _join_phrase(previous.text_translated, candidate.text_translated)
        combined_duration = candidate.end_ms - previous.start_ms
        same_speaker = (
            not previous.speaker_id
            or not candidate.speaker_id
            or previous.speaker_id == candidate.speaker_id
        )
        if (
            same_speaker
            and gap_ms <= options.max_gap_ms
            and combined_duration <= options.max_duration_ms
            and len(combined_text) <= options.max_chars
            and candidate.start_ms >= previous.start_ms
        ):
            previous.end_ms = max(previous.end_ms, candidate.end_ms)
            previous.text_translated = combined_text
            previous.text_src = _join_phrase(previous.text_src, candidate.text_src)
            previous.confidence = min(previous.confidence, candidate.confidence)
            previous.speaker_confidence = min(
                previous.speaker_confidence or candidate.speaker_confidence,
                candidate.speaker_confidence or previous.speaker_confidence,
            )
            if not previous.speaker_id:
                previous.speaker_id = candidate.speaker_id
                previous.voice_id = candidate.voice_id
            continue
        merged.append(candidate)
    return merged


def prepare_segment_audio(
    tts_path: Path,
    output_wav: Path,
    target_ms: int,
    speed: float,
    *,
    padding_ms: int,
    ffmpeg_path: str = "ffmpeg",
    normalize_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
    compressor: bool = True,
    fade_ms: int = 200,
    logger: logging.Logger | None = None,
) -> Path:
    log = logger or logging.getLogger("cn2yt.dubbing")
    voice_ms = max(200, target_ms - 2 * max(0, padding_ms))
    target_seconds = voice_ms / 1000.0
    filters: list[str] = []
    if speed > 1.001:
        filters.append(f"atempo={min(2.0, speed):.4f}")
    if compressor:
        filters.append("acompressor=threshold=-18dB:ratio=2:attack=20:release=200:makeup=1")
    filters.append(f"loudnorm=I={normalize_lufs}:TP={true_peak}:LRA={lra}")
    filters.append(f"apad=pad_dur={target_seconds:.3f}")
    filters.append(f"atrim=0:{target_seconds:.3f}")
    fade_seconds = max(0.0, fade_ms / 1000.0)
    fade_start = max(0.0, target_seconds - fade_seconds)
    if fade_seconds > 0:
        filters.append(f"afade=t=out:st={fade_start:.3f}:d={fade_seconds:.3f}")
    command = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(tts_path),
        "-filter:a",
        ",".join(filters),
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(output_wav),
    ]
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if result.returncode != 0 or not output_wav.is_file():
        tail = (result.stderr or "").strip().splitlines()[-6:]
        raise DubbingError(f"FFmpeg prepare audio loi: {' | '.join(tail)}")
    log.debug("Prepare %s speed=%.3f target=%.2fs", tts_path.name, speed, target_seconds)
    return output_wav


def build_dub_track(
    segment_wavs: list[tuple[Path, int]],
    output_wav: Path,
    total_duration_ms: int,
    tts_volume: float,
    *,
    ffmpeg_path: str = "ffmpeg",
    logger: logging.Logger | None = None,
    max_batch_segments: int = 20,
) -> Path:
    if not segment_wavs:
        raise DubbingError("Khong co segment TTS de ghep.")
    log = logger or logging.getLogger("cn2yt.dubbing")
    total_seconds = max(0.1, total_duration_ms / 1000.0)
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    batch_size = max(1, int(max_batch_segments))

    def run_filter_command(command: list[str], timeout_s: int) -> None:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(300, timeout_s),
            check=False,
        )
        if result.returncode != 0:
            tail = (result.stderr or "").strip().splitlines()[-10:]
            raise DubbingError(f"FFmpeg mix dub loi: {' | '.join(tail)}")

    # Small mixes keep the historical single-command path.
    if len(segment_wavs) <= batch_size:
        command = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error"]
        for path, _ in segment_wavs:
            command.extend(["-i", str(path)])
        filters: list[str] = []
        labels: list[str] = []
        for index, (_, start_ms) in enumerate(segment_wavs):
            label = f"a{index}"
            filters.append(f"[{index}:a]adelay={start_ms}|{start_ms}[{label}]")
            labels.append(f"[{label}]")
        if len(labels) == 1:
            tail = (
                f"{labels[0]}volume={tts_volume},apad=whole_dur={total_seconds:.3f},"
                f"loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95[out]"
            )
        else:
            tail = (
                f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:normalize=0,"
                f"volume={tts_volume},apad=whole_dur={total_seconds:.3f},"
                f"loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95[out]"
            )
        filters.append(tail)
        command.extend(
            [
                "-filter_complex",
                ";".join(filters),
                "-map",
                "[out]",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(output_wav),
            ]
        )
        run_filter_command(command, int(total_seconds * 3) + 300)
        if not output_wav.is_file():
            raise DubbingError("FFmpeg khong tao duoc file dub.")
        log.info("Da tao dub track: %s", output_wav)
        return output_wav

    # Long videos: mix batches of <=20 inputs via filter_complex_script to keep
    # the Windows command line safely below the 8191-char limit, then combine.
    batch_files: list[Path] = []
    script_files: list[Path] = []
    try:
        for batch_index, offset in enumerate(range(0, len(segment_wavs), batch_size)):
            chunk = segment_wavs[offset : offset + batch_size]
            batch_wav = output_wav.with_name(f".{output_wav.stem}.batch{batch_index}.wav")
            batch_files.append(batch_wav)
            command = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error"]
            for path, _ in chunk:
                command.extend(["-i", str(path)])
            filters: list[str] = []
            labels: list[str] = []
            for local_index, (_, start_ms) in enumerate(chunk):
                label = f"a{local_index}"
                filters.append(f"[{local_index}:a]adelay={start_ms}|{start_ms}[{label}]")
                labels.append(f"[{label}]")
            if len(labels) == 1:
                tail = (
                    f"{labels[0]}apad=whole_dur={total_seconds:.3f}[out]"
                )
            else:
                tail = (
                    f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:normalize=0,"
                    f"apad=whole_dur={total_seconds:.3f}[out]"
                )
            script_path = output_wav.with_name(f".{output_wav.stem}.batch{batch_index}.filter.txt")
            script_path.write_text(";\n".join([*filters, tail]) + "\n", encoding="utf-8")
            script_files.append(script_path)
            command.extend(
                [
                    "-/filter_complex",
                    str(script_path),
                    "-map",
                    "[out]",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    str(batch_wav),
                ]
            )
            log.info(
                "Mix dub batch %s/%s: %s phrase (offset %s)",
                batch_index + 1,
                (len(segment_wavs) + batch_size - 1) // batch_size,
                len(chunk),
                offset + 1,
            )
            run_filter_command(command, int(total_seconds * 3) + 300)
            if not batch_wav.is_file() or batch_wav.stat().st_size <= 0:
                raise DubbingError(f"FFmpeg khong tao duoc batch dub {batch_index}.")
        final_cmd = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error"]
        for path in batch_files:
            final_cmd.extend(["-i", str(path)])
        if len(batch_files) == 1:
            graph = (
                f"[0:a]volume={tts_volume},apad=whole_dur={total_seconds:.3f},"
                "loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95[out]"
            )
        else:
            labels = "".join(f"[{idx}:a]" for idx in range(len(batch_files)))
            graph = (
                f"{labels}amix=inputs={len(batch_files)}:duration=longest:normalize=0,"
                f"volume={tts_volume},apad=whole_dur={total_seconds:.3f},"
                "loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95[out]"
            )
        final_script = output_wav.with_name(f".{output_wav.stem}.final.filter.txt")
        final_script.write_text(graph + "\n", encoding="utf-8")
        script_files.append(final_script)
        final_cmd.extend(
            [
                "-/filter_complex",
                str(final_script),
                "-map",
                "[out]",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(output_wav),
            ]
        )
        run_filter_command(final_cmd, int(total_seconds * 3) + 300)
        if not output_wav.is_file():
            raise DubbingError("FFmpeg khong tao duoc file dub cuoi.")
        log.info("Da tao dub track (batched): %s (%s phrase)", output_wav, len(segment_wavs))
        return output_wav
    finally:
        for path in [*batch_files, *script_files]:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass

def _has_audio(video_path: Path, ffprobe_path: str) -> bool:
    try:
        result = subprocess.run(
            [
                ffprobe_path,
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                str(video_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        return result.returncode == 0 and bool((result.stdout or "").strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


def mix_audio(
    video_path: Path,
    dub_wav: Path,
    output_wav: Path,
    config: DubbingConfig,
    *,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
    workdir: Path,
    logger: logging.Logger | None = None,
) -> tuple[Path, str, list[str]]:
    log = logger or logging.getLogger("cn2yt.dubbing")
    warnings: list[str] = []
    mode = config.audio_mode
    if mode == "replace" or not _has_audio(video_path, ffprobe_path):
        shutil.copyfile(dub_wav, output_wav)
        return output_wav, "replace" if mode == "replace" else "replace_no_source", warnings

    if mode == "demucs":
        has_demucs = shutil.which("demucs") is not None or importlib.util.find_spec("demucs") is not None
        if not has_demucs:
            warnings.append("demucs khong co san; fallback duck.")
            mode = "duck"
        else:
            try:
                original_wav = workdir / "original.wav"
                extract = subprocess.run(
                    [
                        ffmpeg_path,
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-i",
                        str(video_path),
                        "-vn",
                        "-ar",
                        "48000",
                        "-ac",
                        "2",
                        "-c:a",
                        "pcm_s16le",
                        str(original_wav),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=1800,
                    check=False,
                )
                if extract.returncode != 0:
                    raise DubbingError("Khong extract duoc audio goc cho demucs.")
                separated = workdir / "demucs"
                command = [
                    sys.executable,
                    "-m",
                    "demucs",
                    "--two-stems=vocals",
                    "-n",
                    config.demucs_model,
                    "--device",
                    config.demucs_device,
                    "-o",
                    str(separated),
                    str(original_wav),
                ]
                result = subprocess.run(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=1800,
                    check=False,
                )
                if result.returncode != 0:
                    raise DubbingError("demucs that bai.")
                stems = list(separated.rglob("no_vocals.wav"))
                if not stems:
                    raise DubbingError("demucs khong tao no_vocals.wav.")
                graph = (
                    f"[1:a]volume=0.9[bg];[0:a]volume={config.tts_volume}[dub];"
                    f"[bg][dub]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95[a]"
                )
                cmd = [
                    ffmpeg_path,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(dub_wav),
                    "-i",
                    str(stems[0]),
                    "-filter_complex",
                    graph,
                    "-map",
                    "[a]",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    str(output_wav),
                ]
                mixed = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=1800,
                    check=False,
                )
                if mixed.returncode == 0 and output_wav.is_file():
                    return output_wav, "demucs", warnings
                raise DubbingError("Mix demucs that bai.")
            except Exception as exc:
                warnings.append(f"demucs fail: {exc}; fallback duck.")
                mode = "duck"

    graph = (
        f"[0:a]volume={config.duck_original_volume},highpass=f=150,lowpass=f=5000[orig];"
        f"[1:a]volume={config.tts_volume}[dub];"
        f"[orig][dub]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95[a]"
    )
    command = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-i",
        str(dub_wav),
        "-filter_complex",
        graph,
        "-map",
        "[a]",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(output_wav),
    ]
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=1800,
        check=False,
    )
    if result.returncode != 0 or not output_wav.is_file():
        tail = (result.stderr or "").strip().splitlines()[-10:]
        raise DubbingError(f"FFmpeg mix audio loi: {' | '.join(tail)}")
    log.info("Da mix audio mode=%s", mode)
    return output_wav, mode, warnings


def _mux_video(
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    *,
    ffmpeg_path: str = "ffmpeg",
) -> Path:
    actual = output_path
    if video_path.resolve() == output_path.resolve():
        actual = output_path.with_name(output_path.stem + ".dubtmp.mp4")
    command = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        "-movflags",
        "+faststart",
        str(actual),
    ]
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        check=False,
    )
    if result.returncode != 0 or not actual.is_file():
        tail = (result.stderr or "").strip().splitlines()[-10:]
        raise DubbingError(f"FFmpeg mux video loi: {' | '.join(tail)}")
    if actual != output_path:
        os.replace(actual, output_path)
    return output_path


def _extract_audio_for_gender(video: Path, output_wav: Path, ffmpeg_path: str) -> bool:
    try:
        result = subprocess.run(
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
            timeout=1800,
            check=False,
        )
        return result.returncode == 0 and output_wav.is_file()
    except (OSError, subprocess.TimeoutExpired):
        return False


def dub_video(
    video_path: str | Path,
    segments: list[SubtitleSegment],
    config: Config,
    *,
    output_path: str | Path | None = None,
    workdir: str | Path | None = None,
    source_gender: str | None = None,
    logger: logging.Logger | None = None,
    video_id: str = "",
    existing_voice_mapping: dict[str, Any] | None = None,
    remap_voices: bool = False,
) -> DubbingReport:
    log = (logger or logging.getLogger("cn2yt.dubbing")).getChild("dub")
    cfg = config.dubbing
    video = Path(video_path).resolve()
    if not video.is_file():
        raise DubbingError(f"Khong thay video: {video}")
    output = Path(output_path) if output_path else video.with_name(
        video.stem + cfg.output_suffix + ".mp4"
    )
    video_ms = probe_duration_ms(video, config.editor.ffprobe_path)
    base_workdir = Path(workdir) if workdir else config.app.workdir / "dubbing" / video.stem
    base_workdir.mkdir(parents=True, exist_ok=True)
    video_key_id = str(video_id or video.stem)
    raw_participants = [
        segment for segment in segments if (segment.text_translated or "").strip()
    ]

    speaker_info: dict[str, Any] = {
        "speaker_count": 0,
        "detection_method": "none",
        "speakers": {},
        "assignments": [],
        "warnings": [],
    }
    if raw_participants:
        features = analyze_segment_pitches(
            video, raw_participants, config, base_workdir, log
        )
        speaker_info = assign_speakers_from_features(features)
        for segment, assignment in zip(raw_participants, speaker_info.get("assignments", [])):
            segment.speaker_id = str(assignment.get("speaker_id") or "speaker_01")
            segment.speaker_confidence = float(assignment.get("speaker_confidence") or 0.0)
    participants = merge_phrase_segments(raw_participants, cfg)
    phrases_merged = max(0, len(raw_participants) - len(participants))
    participants = align_segments(participants, cfg, video_ms)
    try:
        voice_mapping = assign_voices_to_speakers(
            video_key_id,
            speaker_info,
            config,
            existing_mapping=existing_voice_mapping,
            remap_voices=remap_voices,
        )
    except VoiceAssignmentError as exc:
        raise DubbingError(str(exc)) from exc
    speaker_map = voice_mapping.get("speakers") if isinstance(voice_mapping.get("speakers"), dict) else {}
    primary_voice = ""
    if speaker_map:
        primary_voice = str(next(iter(speaker_map.values())).get("voice_id") or "")
    if not primary_voice:
        primary_voice = str(cfg.voice or cfg.voice_map.get("unknown") or "vi-VN-NamMinhNeural")
    for segment in participants:
        sid = segment.speaker_id or "speaker_01"
        segment.speaker_id = sid
        entry = speaker_map.get(sid) if isinstance(speaker_map.get(sid), dict) else {}
        segment.voice_id = str(entry.get("voice_id") or primary_voice)
    detected_gender = "unknown"
    speaker_one = speaker_map.get("speaker_01") if isinstance(speaker_map.get("speaker_01"), dict) else {}
    if speaker_one:
        detected_gender = str(speaker_one.get("detected_gender") or speaker_one.get("gender") or "unknown")
    if source_gender is None:
        source_gender = detected_gender if detected_gender in ("male", "female") else "unknown"
    provider_cache: dict[str, TTSProvider] = {}
    report = DubbingReport(
        voice=primary_voice,
        source_gender=source_gender or "unknown",
        audio_mode=cfg.audio_mode,
        segments_count=len(participants),
        segments_before_merge=len(raw_participants),
        phrases_merged=phrases_merged,
        speaker_count=int(voice_mapping.get("speaker_count") or 0),
        speakers=dict(speaker_map),
        voice_mapping=dict(voice_mapping),
        detection_method=str(voice_mapping.get("detection_method") or ""),
    )
    for warning in [*speaker_info.get("warnings", []), *voice_mapping.get("warnings", [])]:
        if warning and warning not in report.warnings:
            report.warnings.append(str(warning))
    if not participants:
        report.status = "no_segments"
        report.warnings.append("Khong co segment da dich de long tieng.")
        log.warning("Dubbing bo qua: khong co segment.")
        _write_dubbing_report(report, base_workdir)
        return report
    if cfg.tts_voice_fallback:
        report.warnings.append(
            "Bo qua tts_voice_fallback (doi giong nu/nu) de bao dam moi speaker giu "
            "mot voice nhat quan trong suot video."
        )

    tts_dir = base_workdir / "tts"
    tts_dir.mkdir(parents=True, exist_ok=True)
    providers = _provider_chain(cfg)
    provider_used: list[str] = []
    segment_wavs: list[tuple[Path, int]] = []
    warnings: list[str] = report.warnings
    cascade_cursor_ms = 0
    total_shift_ms = 0
    cascade_cap_ms = max(0, cfg.phrase_merge.cascade_max_shift_ms)

    for index, segment in enumerate(participants, start=1):
        text = segment.text_translated.strip()
        effective_start = segment.effective_start_ms or segment.start_ms
        effective_end = segment.effective_end_ms or segment.end_ms
        target_ms = max(0, effective_end - effective_start)
        if target_ms <= 0:
            continue
        padding_ms = max(0, cfg.silence_pad_ms)
        original_start = max(0, effective_start + padding_ms)
        cascade_room = max(0, cascade_cap_ms - total_shift_ms)
        shift_ms = min(max(0, cascade_cursor_ms - original_start), cascade_room)
        placement_start = original_start + shift_ms
        total_shift_ms += shift_ms
        next_start = (
            (participants[index].effective_start_ms or participants[index].start_ms)
            if index < len(participants)
            else (video_ms or effective_end + cfg.overflow_max_ms)
        )
        gap_ms = max(0, next_start - effective_end - padding_ms)
        allowed_overflow = (
            min(cfg.overflow_max_ms, gap_ms + cascade_room)
            if cfg.allow_overflow
            else 0
        )
        segment_id = f"seg_{index:04d}"
        text_key = hashlib.sha256(
            f"{segment_id}|{segment.speaker_id or 'speaker_01'}|{segment.voice_id or ''}|{text}".encode("utf-8")
        ).hexdigest()[:12]
        mp3_path = tts_dir / f"{segment_id}_{text_key}.mp3"
        wav_path = tts_dir / f"{segment_id}_{text_key}.wav"
        chosen = ""
        last_error = ""
        last_code = "tts_error"
        retries_total = 0
        providers_tried: list[str] = []
        error_details: list[str] = []
        cached = False
        speaker_id = segment.speaker_id or "speaker_01"
        segment_voice = (
            segment.voice_id
            or (speaker_map.get(speaker_id).get("voice_id") if isinstance(speaker_map.get(speaker_id), dict) else "")
            or primary_voice
        )
        if not validate_voice_id(segment_voice, cfg.provider):
            raise DubbingError(
                f"Voice ID khong hop le cho speaker {speaker_id}: {segment_voice}"
            )
        voice_used = segment_voice
        phrase_ready = False
        if mp3_path.is_file() and mp3_path.stat().st_size > 0:
            chosen = cfg.provider
            phrase_ready = True
        else:
            for provider_name in providers:
                provider_voice = (
                    segment_voice if provider_name == "edge" else cfg.openai_compatible.voice
                )
                providers_tried.append(provider_name)
                try:
                    provider = provider_cache.get(provider_name)
                    if provider is None:
                        provider = make_provider(provider_name, cfg, log)
                        provider_cache[provider_name] = provider
                    _retries_used, cached = _synthesize_with_cache(
                        provider,
                        provider_name,
                        text,
                        provider_voice,
                        mp3_path,
                        config,
                        log,
                        video_id=video_key_id,
                        segment_id=segment_id,
                        speaker_id=speaker_id,
                    )
                    chosen = provider_name
                    voice_used = provider_voice
                    phrase_ready = True
                    break
                except Exception as exc:
                    code = _tts_error_code(exc)
                    retries_used = int(getattr(exc, "retries", 1) or 1)
                    retries_total += retries_used
                    last_code = code
                    last_error = str(exc)
                    error_details.append(f"{provider_name}/{code}: {last_error[:240]}")
                    warnings.append(
                        f"phrase {index} {provider_name} ({code}): {last_error[:300]}"
                    )
                    if code == "edge_cooldown":
                        break
                    if code == "http_404":
                        log.warning(
                            "TTS phrase %s provider %s tra HTTP 404 -> log ro va bo qua "
                            "provider nay (khong coi la fail vinh vien).",
                            index,
                            provider_name,
                        )
                    else:
                        log.warning(
                            "TTS phrase %s provider %s loi code=%s retries=%s: %s",
                            index,
                            provider_name,
                            code,
                            retries_used,
                            last_error,
                        )
        if not phrase_ready and cfg.tts_voice_fallback:
            log.warning(
                "TTS phrase %s fail; KHONG doi voice du phong de giu nhat quan speaker %s (%s).",
                index,
                speaker_id,
                segment_voice,
            )
        if not phrase_ready and cfg.tts_final_retry_delay_ms > 0 and last_code != "edge_cooldown":
            delay_seconds = cfg.tts_final_retry_delay_ms / 1000.0
            log.warning(
                "TTS phrase %s van fail; cho %.0fs va thu lai lan cuoi (voice=%s)",
                index,
                delay_seconds,
                segment_voice,
            )
            time.sleep(delay_seconds)
            providers_tried.append("edge_final_retry")
            try:
                provider = provider_cache.get("edge")
                if provider is None:
                    provider = make_provider("edge", cfg, log)
                    provider_cache["edge"] = provider
                _retries_used, cached = _synthesize_with_cache(
                    provider,
                    "edge",
                    text,
                    segment_voice,
                    mp3_path,
                    config,
                    log,
                    max_attempts=1,
                    video_id=video_key_id,
                    segment_id=segment_id,
                    speaker_id=speaker_id,
                )
                chosen = "edge"
                voice_used = segment_voice
                phrase_ready = True
                log.info("TTS phrase %s thanh cong sau lan thu lai cuoi", index)
            except Exception as exc:
                code = _tts_error_code(exc)
                retries_used = int(getattr(exc, "retries", 1) or 1)
                retries_total += retries_used
                last_code = code
                last_error = str(exc)
                error_details.append(f"edge_final_retry/{code}: {last_error[:240]}")
                warnings.append(f"phrase {index} final retry ({code}): {last_error[:300]}")
                log.warning(
                    "TTS phrase %s lan thu lai cuoi loi code=%s: %s",
                    index,
                    code,
                    last_error,
                )
        if not phrase_ready:
            report.failed_phrases.append(
                DubbingPhraseFailure(
                    phrase_index=index,
                    text=text,
                    error_code=last_code,
                    retries=retries_total,
                    providers=providers_tried,
                    errors=error_details,
                )
            )
            warnings.append(
                f"phrase {index}: that bai hoan toan | code={last_code} | retries={retries_total}"
            )
            log.warning(
                "TTS phrase %s that bai hoan toan | code=%s | retries=%s | text=%s",
                index,
                last_code,
                retries_total,
                text[:80],
            )
            continue
        tts_ms = probe_duration_ms(mp3_path, config.editor.ffprobe_path)
        speed = compute_speedup(tts_ms, target_ms, cfg.max_speedup, cfg.min_speedup)
        required_ms = int(tts_ms / speed) if speed > 0 else tts_ms
        overflow_ms = 0
        if required_ms > target_ms and allowed_overflow > 0:
            overflow_ms = min(allowed_overflow, required_ms - target_ms)
        render_target_ms = target_ms + overflow_ms
        if video_ms:
            max_render_ms = max(100, video_ms - placement_start)
            render_target_ms = min(render_target_ms, max_render_ms)
        trimmed = required_ms > render_target_ms
        if trimmed:
            report.trimmed_count += 1
        try:
            prepare_segment_audio(
                mp3_path,
                wav_path,
                render_target_ms,
                speed,
                padding_ms=cfg.silence_pad_ms,
                ffmpeg_path=config.editor.ffmpeg_path,
                normalize_lufs=cfg.tts_normalize_lufs,
                true_peak=cfg.tts_true_peak,
                lra=cfg.tts_lra,
                compressor=cfg.tts_compressor,
                fade_ms=cfg.trim_fade_ms,
                logger=log,
            )
        except DubbingError as exc:
            warnings.append(f"segment {index}: prepare loi: {exc}")
            continue
        provider_used.append(chosen)
        start_with_pad = placement_start
        segment_wavs.append((wav_path, start_with_pad))
        cascade_cursor_ms = max(0, placement_start + render_target_ms - padding_ms)
        report.segments.append(
            DubbingSegmentInfo(
                index=index,
                start_ms=segment.start_ms,
                end_ms=segment.end_ms,
                text=text,
                provider=chosen,
                tts_duration_ms=tts_ms,
                target_ms=target_ms,
                speed=speed,
                audio_path=str(wav_path),
                effective_start_ms=effective_start,
                effective_end_ms=effective_end,
                overflow_ms=overflow_ms,
                cascade_shift_ms=shift_ms,
                trimmed=trimmed,
                voice_used=voice_used,
                cached=cached,
                speaker_id=speaker_id,
                speaker_confidence=segment.speaker_confidence,
                segment_id=segment_id,
            )
        )
        log.info(
            "TTS %s/%s | %s | speaker=%s voice=%s | tts=%.2fs target=%.2fs speed=%.2f "
            "overflow=%sms shift=%sms trimmed=%s cached=%s",
            index,
            len(participants),
            chosen,
            speaker_id,
            voice_used,
            tts_ms / 1000,
            target_ms / 1000,
            speed,
            overflow_ms,
            shift_ms,
            trimmed,
            cached,
        )

    report.unique_speech_speaker_count = len(
        {seg.speaker_id for seg in report.segments if seg.speaker_id}
    )
    report.unique_speech_voice_count = len(
        {seg.voice_used for seg in report.segments if seg.voice_used}
    )
    if not segment_wavs:
        report.status = "failed"
        report.provider_used = "none"
        report.cascade_shift_ms = total_shift_ms
        report.warnings = warnings
        log.warning("Dubbing that bai: khong tao duoc audio nao.")
        _write_dubbing_report(report, base_workdir)
        return report

    try:
        video_ms = probe_duration_ms(video, config.editor.ffprobe_path)
        dub_wav = build_dub_track(
            segment_wavs,
            base_workdir / "dub_full.wav",
            video_ms,
            cfg.tts_volume,
            ffmpeg_path=config.editor.ffmpeg_path,
            logger=log,
        )
        mixed_wav, actual_mode, mix_warnings = mix_audio(
            video,
            dub_wav,
            base_workdir / "mixed_audio.wav",
            cfg,
            ffmpeg_path=config.editor.ffmpeg_path,
            ffprobe_path=config.editor.ffprobe_path,
            workdir=base_workdir,
            logger=log,
        )
        warnings.extend(mix_warnings)
        output.parent.mkdir(parents=True, exist_ok=True)
        _mux_video(
            video,
            mixed_wav,
            output,
            ffmpeg_path=config.editor.ffmpeg_path,
        )
    except Exception:
        report.status = "failed"
        report.cascade_shift_ms = total_shift_ms
        report.warnings = warnings
        _write_dubbing_report(report, base_workdir)
        raise
    report.output = str(output)
    report.duration_ms = probe_duration_ms(output, config.editor.ffprobe_path) or video_ms
    report.audio_mode = actual_mode
    report.provider_used = provider_used[0] if len(set(provider_used)) == 1 else "+".join(
        sorted(set(provider_used))
    )
    report.status = (
        "ok" if len(segment_wavs) == len(participants) else "partial"
    )
    report.cascade_shift_ms = total_shift_ms
    report.warnings = warnings
    _write_dubbing_report(report, base_workdir)
    log.info(
        "Dubbing xong: %s | mode=%s | %s/%s segment | %s | trimmed=%s/%s | failed=%s",
        output,
        actual_mode,
        len(segment_wavs),
        len(participants),
        report.status,
        report.trimmed_count,
        len(participants),
        len(report.failed_phrases),
    )
    return report
