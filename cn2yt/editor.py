from __future__ import annotations

import json
import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config, DelogoRegion, EditorConfig
from .errors import EditError
from .models import EditResult

VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".flv", ".m4v"}
SUBTITLE_SUFFIXES = (".srt", ".ass", ".ssa", ".vtt")


@dataclass
class MediaProbe:
    width: int = 0
    height: int = 0
    duration: float = 0.0
    fps: float = 0.0
    has_video: bool = False
    has_audio: bool = False
    video_codec: str = ""
    audio_codec: str = ""


@dataclass
class FilterPlan:
    video: list[str] = field(default_factory=list)
    audio: list[str] = field(default_factory=list)
    subtitle_file: str | None = None

    @property
    def has_filters(self) -> bool:
        return bool(self.video or self.audio)


def atempo_chain(factor: float) -> list[str]:
    """FFmpeg atempo chi ho tro 0.5-2.0 moi instance; chia nho neu can."""
    if factor <= 0:
        raise ValueError("speed phai > 0")
    filters: list[str] = []
    remaining = factor
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        filters.append("atempo=0.5")
        remaining /= 0.5
    value = f"{remaining:.6f}".rstrip("0").rstrip(".")
    if "." not in value:
        value += ".0"
    filters.append(f"atempo={value}")
    return filters


def valid_delogo(region: DelogoRegion, width: int, height: int) -> bool:
    if region.w <= 0 or region.h <= 0:
        return False
    if region.x < 0 or region.y < 0:
        return False
    return region.x + region.w <= width and region.y + region.h <= height


def format_number(value: float) -> str:
    return f"{value:g}"


def build_filter_plan(
    cfg: EditorConfig,
    probe: MediaProbe,
    subtitle_file: str | None = None,
    logger: logging.Logger | None = None,
) -> FilterPlan:
    log = logger or logging.getLogger("cn2yt.editor")
    plan = FilterPlan(subtitle_file=subtitle_file)

    for region in cfg.delogo:
        if valid_delogo(region, probe.width, probe.height):
            plan.video.append(f"delogo=x={region.x}:y={region.y}:w={region.w}:h={region.h}")
        else:
            log.warning(
                "Bo qua delogo %sx%s+%s+%s vi nam ngoai khung hinh %sx%s.",
                region.w,
                region.h,
                region.x,
                region.y,
                probe.width,
                probe.height,
            )

    if cfg.mode == "pad":
        plan.video.append(
            f"scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=decrease:flags=lanczos"
        )
        plan.video.append(f"pad={cfg.width}:{cfg.height}:(ow-iw)/2:(oh-ih)/2:color=black")
        plan.video.append("setsar=1")
    elif cfg.mode == "crop":
        plan.video.append(
            f"scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase:flags=lanczos"
        )
        plan.video.append(f"crop={cfg.width}:{cfg.height}")
        plan.video.append("setsar=1")

    if cfg.fps and cfg.fps > 0:
        plan.video.append(f"fps={format_number(cfg.fps)}")
    if cfg.speed and abs(cfg.speed - 1.0) > 1e-9:
        plan.video.append(f"setpts=(PTS/{cfg.speed:.6f})")
        if probe.has_audio:
            plan.audio.extend(atempo_chain(cfg.speed))

    plan.video.extend(cfg.extra_filters)
    if plan.video:
        plan.video.append("format=yuv420p")

    if subtitle_file:
        plan.video.append(f"subtitles={subtitle_file}")

    if probe.has_audio and cfg.audio_normalize:
        loudnorm = cfg.loudnorm.strip()
        if loudnorm.lower().startswith("loudnorm="):
            loudnorm = loudnorm[len("loudnorm=") :]
        plan.audio.append(f"loudnorm={loudnorm}")

    return plan


class Editor:
    def __init__(self, config: Config, logger: logging.Logger) -> None:
        self.config = config
        self.cfg = config.editor
        self.log = logger.getChild("editor")

    def probe(self, path: Path) -> MediaProbe:
        command = [
            self.cfg.ffprobe_path,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
        try:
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
        except FileNotFoundError as exc:
            raise EditError(
                f"Khong tim thay ffprobe ('{self.cfg.ffprobe_path}'). Cai FFmpeg va them vao PATH."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise EditError("ffprobe vuot qua thoi gian cho phep.") from exc
        if result.returncode != 0:
            tail = (result.stderr or "").strip().splitlines()[-8:]
            raise EditError(f"ffprobe loi cho {path}: {' | '.join(tail)}")
        try:
            payload = json.loads(result.stdout or "{}")
        except ValueError as exc:
            raise EditError(f"Khong doc duoc JSON tu ffprobe cho {path}.") from exc

        probe = MediaProbe()
        streams: list[dict[str, Any]] = payload.get("streams") or []
        for stream in streams:
            if stream.get("codec_type") == "video" and not probe.has_video:
                probe.has_video = True
                probe.width = int(stream.get("width") or 0)
                probe.height = int(stream.get("height") or 0)
                probe.video_codec = str(stream.get("codec_name") or "")
                probe.fps = self._parse_fps(stream)
                probe.duration = self._parse_float(stream.get("duration")) or probe.duration
            elif stream.get("codec_type") == "audio" and not probe.has_audio:
                probe.has_audio = True
                probe.audio_codec = str(stream.get("codec_name") or "")
        probe.duration = self._parse_float((payload.get("format") or {}).get("duration")) or probe.duration
        if not probe.has_video:
            raise EditError(f"File khong co stream video: {path}")
        return probe

    @staticmethod
    def _parse_float(value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_fps(stream: dict[str, Any]) -> float:
        for key in ("avg_frame_rate", "r_frame_rate"):
            raw = str(stream.get(key) or "")
            if "/" in raw:
                numerator, _, denominator = raw.partition("/")
                try:
                    num = float(numerator)
                    den = float(denominator)
                    if num > 0 and den > 0:
                        return num / den
                except ValueError:
                    continue
            elif raw:
                try:
                    return float(raw)
                except ValueError:
                    continue
        return 0.0

    def edit(self, source: Path, workdir: Path, probe: MediaProbe | None = None) -> EditResult:
        source = Path(source).resolve()
        workdir = Path(workdir).resolve()
        workdir.mkdir(parents=True, exist_ok=True)
        if not self.cfg.enabled:
            self.log.info("Editor dang tat; dung nguyen video goc.")
            return EditResult(path=str(source), duration=probe.duration if probe else None, applied_filters=[])

        probe = probe or self.probe(source)
        subtitle_name = self._stage_subtitles(workdir)
        plan = build_filter_plan(self.cfg, probe, subtitle_name, self.log)
        output = workdir / "edited.mp4"
        if source == output:
            output = workdir / "edited-output.mp4"

        command = [self.cfg.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error"]
        if self.cfg.trim_start > 0:
            command.extend(["-ss", format_number(self.cfg.trim_start)])
        command.extend(["-i", str(source)])
        if self.cfg.max_duration_seconds is not None and self.cfg.max_duration_seconds > 0:
            command.extend(["-t", format_number(self.cfg.max_duration_seconds)])

        if plan.has_filters:
            chains: list[str] = []
            if plan.video:
                chains.append("[0:v]" + ",".join(plan.video) + "[v]")
            if plan.audio and probe.has_audio:
                chains.append("[0:a]" + ",".join(plan.audio) + "[a]")
            command.extend(["-filter_complex", ";".join(chains)])
            if plan.video:
                command.extend(["-map", "[v]"])
                command.extend(
                    [
                        "-c:v",
                        self.cfg.video_codec,
                        "-preset",
                        self.cfg.preset,
                        "-crf",
                        str(self.cfg.crf),
                        "-pix_fmt",
                        "yuv420p",
                    ]
                )
            else:
                command.extend(["-map", "0:v:0", "-c:v", "copy"])
            if probe.has_audio:
                if plan.audio:
                    command.extend(["-map", "[a]"])
                    command.extend(
                        [
                            "-c:a",
                            self.cfg.audio_codec,
                            "-b:a",
                            self.cfg.audio_bitrate,
                            "-ar",
                            "48000",
                        ]
                    )
                else:
                    command.extend(["-map", "0:a:0?", "-c:a", "copy"])
        else:
            command.extend(["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"])

        command.extend(self.cfg.extra_args)
        command.extend(["-movflags", "+faststart", str(output)])

        self.log.info(
            "FFmpeg: %sx%s -> %sx%s | filters=%s | audio=%s",
            probe.width,
            probe.height,
            self.cfg.width,
            self.cfg.height,
            len(plan.video),
            len(plan.audio),
        )
        self.log.debug("Lenh FFmpeg: %s", " ".join(command))
        try:
            result = subprocess.run(
                command,
                cwd=str(workdir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(
                    1800,
                    int((probe.duration or 0.0) * 8) + 600,
                ),
                check=False,
            )
        except FileNotFoundError as exc:
            raise EditError(
                f"Khong tim thay ffmpeg ('{self.cfg.ffmpeg_path}'). Cai FFmpeg va them vao PATH."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise EditError("FFmpeg vuot qua thoi gian cho phep.") from exc
        if result.returncode != 0 or not output.is_file():
            tail = (result.stderr or "").strip().splitlines()[-15:]
            raise EditError(f"FFmpeg loi (exit={result.returncode}): {' | '.join(tail)}")

        try:
            out_probe = self.probe(output)
            duration = out_probe.duration or None
        except EditError as exc:
            self.log.warning("Khong probe duoc output: %s", exc)
            duration = None

        self.log.info("Da xu ly video: %s", output)
        return EditResult(path=str(output), duration=duration, applied_filters=[*plan.video, *plan.audio])

    def _stage_subtitles(self, workdir: Path) -> str | None:
        setting = (self.cfg.subtitles or "").strip()
        if not setting:
            return None
        if setting.lower() == "auto":
            candidates = [
                p
                for p in sorted(workdir.iterdir())
                if p.is_file() and p.suffix.lower() in SUBTITLE_SUFFIXES and p.name != "subs.srt"
            ]
            if not candidates:
                return None
            candidates.sort(key=lambda p: (p.suffix.lower() != ".srt", p.stat().st_size * -1))
            source = candidates[0]
        else:
            source = Path(setting)
            if not source.is_file():
                self.log.warning("Khong thay file phu de: %s", source)
                return None
        destination = workdir / f"subs{source.suffix.lower()}"
        if source.resolve() != destination.resolve():
            shutil.copyfile(source, destination)
        self.log.info("Burn phu de: %s", source.name)
        return destination.name

    def first_media(self, workdir: Path) -> Path | None:
        files = [
            p
            for p in workdir.iterdir()
            if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES and not p.name.startswith("edited")
        ]
        if not files:
            return None
        return max(files, key=lambda p: p.stat().st_size)
