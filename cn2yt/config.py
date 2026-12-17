from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .runtime_paths import project_root, resource_root

PROJECT_ROOT = project_root()
RESOURCE_ROOT = resource_root()
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "config.yaml"
EXAMPLE_CONFIG_PATH = RESOURCE_ROOT / "config" / "config.example.yaml"
ENV_FILE = PROJECT_ROOT / ".env"

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_COOKIE_ENV = {
    "bilibili": "BILIBILI_COOKIES",
    "douyin": "DOUYIN_COOKIES",
    "xiaohongshu": "XIAOHONGSHU_COOKIES",
    "kuaishou": "KUAISHOU_COOKIES",
    "youtube": "YOUTUBE_COOKIES",
}


class ConfigError(ValueError):
    pass


def load_env_file(path: Path = ENV_FILE) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _interpolate(value: Any) -> Any:
    if isinstance(value, str):
        if "${" not in value:
            return value

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            default = match.group(2)
            found = os.environ.get(name)
            if found is not None:
                return found
            return default if default is not None else ""

        return _ENV_PATTERN.sub(replace, value)
    if isinstance(value, dict):
        return {k: _interpolate(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate(v) for v in value]
    return value


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"Muc '{name}' trong config phai la object/mapping.")
    return value


def _as_int(value: Any, where: str, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where} phai la so nguyen, nhan duoc: {value!r}") from exc


def _as_float(value: Any, where: str, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where} phai la so, nhan duoc: {value!r}") from exc


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    return text in ("1", "true", "yes", "y", "on")


def _as_list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def resolve_path(value: str | os.PathLike[str] | None) -> Path | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    expanded = Path(os.path.expandvars(text)).expanduser()
    if not expanded.is_absolute():
        expanded = PROJECT_ROOT / expanded
    return expanded


@dataclass
class SourceConfig:
    platform: str
    enabled: bool = True
    max_results: int = 10
    min_views: int = 0
    options: dict[str, Any] = field(default_factory=dict)

    def option(self, name: str, default: Any = None) -> Any:
        return self.options.get(name, default)

    @property
    def search_prefix(self) -> str:
        return str(self.option("search_prefix", "") or "").strip()

    @property
    def order(self) -> str:
        return str(self.option("order", "pubdate") or "pubdate").strip()


@dataclass
class AppConfig:
    workdir: Path
    library_dir: Path
    log_level: str = "INFO"
    language: str = "vi"
    timezone: str = "Asia/Ho_Chi_Minh"
    max_videos_per_run: int = 5
    cleanup_after_upload: bool = True
    keep_source: bool = False

    @property
    def log_dir(self) -> Path:
        return PROJECT_ROOT / "data" / "logs"


@dataclass
class DiscoveryConfig:
    keywords: list[str] = field(default_factory=list)
    channels: list[str] = field(default_factory=list)
    feed_file: Path | None = None
    min_views: int = 0
    max_age_days: int = 30
    per_source_limit: int = 10
    request_delay_seconds: float = 2.0
    cookies: dict[str, Path] = field(default_factory=dict)
    sources: list[SourceConfig] = field(default_factory=list)

    def enabled_sources(self) -> list[SourceConfig]:
        return [s for s in self.sources if s.enabled]


@dataclass
class DownloaderConfig:
    format: str = "bestvideo[height<=1080]+bestaudio/best"
    merge_output_format: str = "mp4"
    cookies_file: Path | None = None
    cookies_from_browser: str = ""
    retries: int = 3
    fragment_retries: int = 3
    socket_timeout: int = 30
    timeout_seconds: int = 1800
    max_filesize_mb: int = 0
    write_thumbnail: bool = True
    write_subs: bool = False
    sub_langs: str = "zh.*,en.*"
    ytdlp_path: str = ""
    extra_args: list[str] = field(default_factory=list)


@dataclass
class DelogoRegion:
    x: int
    y: int
    w: int
    h: int


@dataclass
class DouyinConfig:
    enabled: bool = True
    cookies_from_browser: str = ""
    cookies_file: Path | None = None
    prefer_mp4: bool = True
    allow_low_quality_fallback: bool = True
    timeout_seconds: int = 120


@dataclass
class SubtitlesConfig:
    enabled: bool = False
    mode: str = "hardsub"
    ocr_engine: str = "rapidocr"
    ocr_mode: str = "subtitle_only"
    ocr_sample_fps: float = 3.0
    ocr_region: str = "bottom"
    ocr_bottom_ratio: float = 0.42
    subtitle_band_ratio: float = 0.42
    ocr_band_mode: str = "ratio"
    ocr_preprocess: str = "clahe"
    ocr_min_confidence: float = 0.7
    ocr_temporal_min_frames: int = 2
    ocr_max_line_height_ratio: float = 0.14
    ocr_upscale_min_height_px: int = 20
    ocr_upscale_factor: float = 1.5
    ocr_debug: bool = True
    merge_gap_ms: int = 180
    phrase_merge_enabled: bool = True
    phrase_merge_gap_ms: int = 400
    phrase_max_chars: int = 60
    phrase_merge_max_duration_ms: int = 3000
    target_language: str = "vi"
    mask_original: bool = True
    mask_mode: str = "box_blur_feather"
    mask_box_height_ratio: float = 0.16
    mask_box_bottom_margin_ratio: float = 0.02
    mask_opacity: float = 1.0
    mask_from_ocr_bbox: bool = True
    mask_bbox_padding_px: int = 12
    mask_time_padding_ms: int = 0
    mask_feather_px: int = 12
    mask_blur_sigma: float = 12.0
    mask_clamp_max_height_ratio: float = 0.4
    mask_color_match_opacity: float = 0.95
    mask_auto_variance_threshold: float = 240.0
    mask_inpaint_radius: int = 3
    mask_use_content_rect_fallback: bool = True
    subtitle_placement: str = "auto"
    verify_after_burn: bool = True
    verify_sample_frames: int = 4
    ass_font: str = "Arial"
    ass_font_size: int = 48
    ass_primary_color: str = "&H00FFFFFF"
    ass_outline_color: str = "&H00000000"
    ass_outline: int = 3
    ass_shadow: int = 0
    ass_margin_v: int = 40


@dataclass
class OpenAICompatibleTTSConfig:
    api_key: str = ""
    base_url: str = "https://api.tokenrouter.com/v1"
    model: str = "tts-1"
    voice: str = "alloy"
    timeout_seconds: int = 60

    @property
    def effective_api_key(self) -> str:
        if self.api_key.strip():
            return self.api_key.strip()
        return (
            os.environ.get("TOKENROUTER_API_KEY", "").strip()
            or os.environ.get("OPENAI_API_KEY", "").strip()
        )


@dataclass
class RVCConfig:
    enabled: bool = False
    model_male: str = ""
    model_female: str = ""
    index_male: str = ""
    index_female: str = ""
    pitch: int = 0
    index_rate: float = 0.5
    f0_method: str = "rmvpe"


@dataclass
class XTTSConfig:
    enabled: bool = False
    model_path: str = ""
    speaker_wav: str = ""
    language: str = "vi"


@dataclass
class PhraseMergeConfig:
    enabled: bool = True
    max_gap_ms: int = 350
    max_duration_ms: int = 7000
    max_chars: int = 120
    cascade_max_shift_ms: int = 1500


@dataclass
class DubbingConfig:
    enabled: bool = False
    provider: str = "edge"
    fallback_providers: list[str] = field(
        default_factory=lambda: ["openai_compatible", "edge"]
    )
    voice: str = ""
    voice_map: dict[str, str] = field(
        default_factory=lambda: {
            "male": "vi-VN-NamMinhNeural",
            "female": "vi-VN-HoaiMyNeural",
            "unknown": "vi-VN-NamMinhNeural",
        }
    )
    rate: str = "+0%"
    pitch: str = "+0Hz"
    audio_mode: str = "duck"
    duck_original_volume: float = 0.06
    tts_volume: float = 1.0
    max_speedup: float = 1.15
    min_speedup: float = 0.95
    allow_overflow: bool = True
    overflow_max_ms: int = 400
    trim_fade_ms: int = 200
    silence_pad_ms: int = 120
    segment_rebalance: bool = True
    phrase_merge: PhraseMergeConfig = field(default_factory=PhraseMergeConfig)
    tts_retry_attempts: int = 5
    tts_retry_base_ms: int = 2000
    tts_retry_max_ms: int = 30000
    tts_final_retry_delay_ms: int = 60000
    tts_voice_fallback: bool = True
    tts_fallback_voice_attempts: int = 3
    tts_cache_enabled: bool = True
    voice_pool: list[str] = field(default_factory=list)
    tts_request_delay_ms: int = 0
    tts_cooldown_seconds: int = 0
    tts_normalize_lufs: float = -16.0
    tts_true_peak: float = -1.5
    tts_lra: float = 11.0
    tts_compressor: bool = True
    edge_ssml_breaks: bool = True
    demucs_model: str = "htdemucs"
    demucs_device: str = "cpu"
    output_suffix: str = "_dubbed_vi"
    openai_compatible: OpenAICompatibleTTSConfig = field(
        default_factory=OpenAICompatibleTTSConfig
    )
    rvc: RVCConfig = field(default_factory=RVCConfig)
    xtts: XTTSConfig = field(default_factory=XTTSConfig)


@dataclass
class EditorConfig:
    enabled: bool = True
    mode: str = "pad"
    width: int = 1920
    height: int = 1080
    fps: float = 30.0
    speed: float = 1.0
    audio_normalize: bool = True
    loudnorm: str = "I=-16:TP=-1.5:LRA=11"
    delogo: list[DelogoRegion] = field(default_factory=list)
    subtitles: str = "auto"
    crf: int = 20
    preset: str = "veryfast"
    video_codec: str = "libx264"
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    trim_start: float = 0.0
    max_duration_seconds: float | None = 0.0
    extra_filters: list[str] = field(default_factory=list)
    extra_args: list[str] = field(default_factory=list)
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"

    @property
    def changes_fingerprint(self) -> bool:
        return (
            self.speed != 1.0
            or self.fps > 0
            or bool(self.delogo)
            or self.mode != "none"
            or bool(self.subtitles)
        )


WATERMARK_POSITIONS = (
    "top_left",
    "top_center",
    "top_right",
    "center",
    "bottom_left",
    "bottom_center",
    "bottom_right",
)


@dataclass
class WatermarkConfig:
    enabled: bool = False
    type: str = "image"
    image_path: Path | None = None
    position: str = "bottom_right"
    opacity: float = 0.75
    scale: float = 0.12
    margin_percent: float = 3.0
    start_seconds: float = 0.0
    end_seconds: float | None = None
    text: str = "cn2yt"
    font_path: Path | None = None
    text_color: str = "#FFFFFF"
    crf: int = 18
    preset: str = "veryfast"

    def validate(self) -> None:
        if self.type not in ("image", "svg", "text"):
            raise ConfigError("watermark.type phai la image|svg|text.")
        if self.position not in WATERMARK_POSITIONS:
            raise ConfigError(
                "watermark.position phai la top_left|top_center|top_right|center|bottom_left|bottom_center|bottom_right."
            )
        if not 0.0 <= self.opacity <= 1.0:
            raise ConfigError("watermark.opacity phai trong khoang 0..1.")
        if not 0.01 <= self.scale <= 1.0:
            raise ConfigError("watermark.scale phai trong khoang 0.01..1.")
        if not 0.0 <= self.margin_percent <= 45.0:
            raise ConfigError("watermark.margin_percent phai trong khoang 0..45.")
        if self.start_seconds < 0:
            raise ConfigError("watermark.start_seconds phai >= 0.")
        if self.end_seconds is not None and self.end_seconds <= self.start_seconds:
            raise ConfigError("watermark.end_seconds phai > start_seconds hoac null.")
        if not 0 <= self.crf <= 51:
            raise ConfigError("watermark.crf phai trong khoang 0..51.")
        if not self.preset.strip():
            raise ConfigError("watermark.preset khong duoc rong.")


@dataclass
class OpenAIConfig:
    api_key_env: str = "OPENAI_API_KEY"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    timeout_seconds: int = 60

    @property
    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "").strip()

    @property
    def available(self) -> bool:
        return bool(self.api_key)


@dataclass
class TokenRouterConfig:
    api_key: str = ""
    api_key_env: str = "TOKENROUTER_API_KEY"
    base_url: str = "https://api.tokenrouter.com/v1"
    model: str = "deepseek/deepseek-v4.1-flash-1017-free"
    temperature: float = 0.3
    timeout_seconds: int = 60
    max_retries: int = 4
    requests_per_minute: int = 25
    batch_size: int = 15
    batch_char_limit: int = 4000
    max_title_chars: int = 100
    max_description_chars: int = 5000
    max_tags: int = 15
    max_tag_chars: int = 30

    @property
    def effective_api_key(self) -> str:
        env_key = os.environ.get(self.api_key_env, "").strip()
        return env_key or self.api_key.strip()

    @property
    def available(self) -> bool:
        return bool(self.effective_api_key)


@dataclass
class HashtagConfig:
    mode: str = "hybrid"
    count: int = 12
    always_include: list[str] = field(default_factory=list)
    blocklist: list[str] = field(default_factory=list)


@dataclass
class LocalizerConfig:
    target_language: str = "vi"
    translator: str = "auto"
    fallback_providers: list[str] = field(default_factory=list)
    openai: OpenAIConfig = field(default_factory=OpenAIConfig)
    tokenrouter: TokenRouterConfig = field(default_factory=TokenRouterConfig)
    hashtags: HashtagConfig = field(default_factory=HashtagConfig)
    title_suffix: str = ""
    max_title_length: int = 100
    max_description_length: int = 5000
    max_tags: int = 15
    max_tag_chars: int = 30
    include_source_credit: bool = True
    description_template: str = ""


@dataclass
class YouTubeConfig:
    enabled: bool = True
    cookies_file: Path | None = None
    po_token_provider: str = ""
    allow_bot_check_retry: bool = False
    max_probe_retries: int = 1
    client_secret_file: Path | None = None
    token_file: Path | None = None
    privacy_status: str = "private"
    category_id: str = "22"
    made_for_kids: bool = False
    default_language: str = "vi"
    default_audio_language: str = "zh"
    dry_run: bool = True
    upload_thumbnail: bool = True
    retries: int = 3
    daily_upload_limit: int = 6


@dataclass
class LegalConfig:
    require_license: bool = True
    allow_platform_default_license: bool = False
    allowlisted_licenses: list[str] = field(default_factory=list)
    allowlisted_uploaders: list[str] = field(default_factory=list)
    allowlisted_platforms: list[str] = field(default_factory=list)
    blocked_keywords: list[str] = field(default_factory=list)
    blocked_uploaders: list[str] = field(default_factory=list)


@dataclass
class StateConfig:
    db_path: Path = PROJECT_ROOT / "data" / "state.sqlite3"


@dataclass
class CleanupConfig:
    enabled: bool = False
    mode: str = "after_success"
    keep_final_in: Path = PROJECT_ROOT / "data" / "final"
    work_root: Path = PROJECT_ROOT / "data" / "work"
    delete_raw_video: bool = True
    delete_subtitles: bool = True
    delete_raw_metadata: bool = True
    delete_thumbnail_source: bool = False
    delete_work_dir: bool = True
    delete_temp_files: bool = True
    keep_audit_log: bool = True
    keep_upload_manifests: bool = True
    keep_debug_files: bool = True
    numbered_final: bool = False
    retention_days: int = 0
    category_id: str = "22"
    target_language: str = "vi"
    configured: bool = False


@dataclass
class DashboardConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8765
    refresh_seconds: int = 5


@dataclass
class SchedulerConfig:
    mode: str = "interval"
    cron: str = "0 */6 * * *"
    interval_minutes: int = 360


@dataclass
class Config:
    path: Path
    raw: dict[str, Any]
    app: AppConfig
    discovery: DiscoveryConfig
    downloader: DownloaderConfig
    editor: EditorConfig
    localizer: LocalizerConfig
    youtube: YouTubeConfig
    legal: LegalConfig
    state: StateConfig
    scheduler: SchedulerConfig
    cleanup: CleanupConfig
    douyin: DouyinConfig
    subtitles: SubtitlesConfig
    dubbing: DubbingConfig
    dashboard: DashboardConfig
    watermark: WatermarkConfig = field(default_factory=WatermarkConfig)

    @classmethod
    def load(cls, path: str | os.PathLike[str] | None = None) -> "Config":
        load_env_file()
        config_path = resolve_path(path) if path else DEFAULT_CONFIG_PATH
        if config_path is None or not config_path.is_file():
            hint = f"Khong tim thay file config: {config_path}"
            if EXAMPLE_CONFIG_PATH.is_file():
                try:
                    example_display = EXAMPLE_CONFIG_PATH.relative_to(PROJECT_ROOT).as_posix()
                except ValueError:
                    example_display = "config/config.example.yaml"
                hint += (
                    f"\nGoi y: copy '{example_display}' "
                    "thanh 'config/config.yaml' hoac chay: python -m cn2yt init"
                )
            raise ConfigError(hint)
        try:
            raw_loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"YAML khong hop le trong {config_path}: {exc}") from exc
        if raw_loaded is None:
            raw_loaded = {}
        if not isinstance(raw_loaded, dict):
            raise ConfigError(f"Noi dung {config_path} phai la object/mapping YAML.")
        raw = _interpolate(raw_loaded)
        config = cls._build(raw, config_path)
        config.validate()
        return config

    @classmethod
    def from_dict(cls, raw: dict[str, Any], path: Path | None = None) -> "Config":
        config = cls._build(_interpolate(raw), path or DEFAULT_CONFIG_PATH)
        config.validate()
        return config

    @classmethod
    def _build(cls, raw: dict[str, Any], path: Path) -> "Config":
        app_raw = _section(raw, "app")
        workdir = resolve_path(app_raw.get("workdir", "data/work")) or (PROJECT_ROOT / "data" / "work")
        library_dir = resolve_path(app_raw.get("library_dir", "data/library")) or (
            PROJECT_ROOT / "data" / "library"
        )
        app = AppConfig(
            workdir=workdir,
            library_dir=library_dir,
            log_level=str(app_raw.get("log_level", "INFO")).upper(),
            language=str(app_raw.get("language", "vi")),
            timezone=str(app_raw.get("timezone", "Asia/Ho_Chi_Minh")),
            max_videos_per_run=max(1, _as_int(app_raw.get("max_videos_per_run"), "app.max_videos_per_run", 5)),
            cleanup_after_upload=_as_bool(app_raw.get("cleanup_after_upload"), True),
            keep_source=_as_bool(app_raw.get("keep_source"), False),
        )

        disc_raw = _section(raw, "discovery")
        default_min_views = _as_int(disc_raw.get("min_views"), "discovery.min_views", 0)
        cookies: dict[str, Path] = {}
        for platform, env_name in _COOKIE_ENV.items():
            raw_cookie = _section(disc_raw, "cookies").get(platform)
            cookie_path = resolve_path(raw_cookie) if raw_cookie else resolve_path(os.environ.get(env_name, ""))
            if cookie_path is not None:
                cookies[platform] = cookie_path
        sources: list[SourceConfig] = []
        for index, item in enumerate(_as_list(disc_raw.get("sources"))):
            if isinstance(item, str):
                item = {"platform": item}
            if not isinstance(item, dict):
                raise ConfigError(f"discovery.sources[{index}] phai la mapping hoac ten platform.")
            platform = str(item.get("platform", "")).strip()
            if not platform:
                raise ConfigError(f"discovery.sources[{index}] thieu 'platform'.")
            options = {k: v for k, v in item.items() if k not in ("platform", "enabled", "max_results", "min_views")}
            sources.append(
                SourceConfig(
                    platform=platform,
                    enabled=_as_bool(item.get("enabled"), True),
                    max_results=max(1, _as_int(item.get("max_results"), f"discovery.sources[{index}].max_results", 10)),
                    min_views=_as_int(
                        item.get("min_views"), f"discovery.sources[{index}].min_views", default_min_views
                    ),
                    options=options,
                )
            )
        discovery = DiscoveryConfig(
            keywords=[str(k).strip() for k in _as_list(disc_raw.get("keywords")) if str(k).strip()],
            channels=[str(c).strip() for c in _as_list(disc_raw.get("channels")) if str(c).strip()],
            feed_file=resolve_path(disc_raw.get("feed_file")),
            min_views=default_min_views,
            max_age_days=_as_int(disc_raw.get("max_age_days"), "discovery.max_age_days", 30),
            per_source_limit=max(1, _as_int(disc_raw.get("per_source_limit"), "discovery.per_source_limit", 10)),
            request_delay_seconds=max(0.0, _as_float(disc_raw.get("request_delay_seconds"), "discovery.request_delay_seconds", 2.0)),
            cookies=cookies,
            sources=sources,
        )

        dl_raw = _section(raw, "downloader")
        downloader = DownloaderConfig(
            format=str(dl_raw.get("format", "bestvideo[height<=1080]+bestaudio/best")),
            merge_output_format=str(dl_raw.get("merge_output_format", "mp4")),
            cookies_file=resolve_path(dl_raw.get("cookies_file")),
            cookies_from_browser=str(dl_raw.get("cookies_from_browser", "") or "").strip(),
            retries=_as_int(dl_raw.get("retries"), "downloader.retries", 3),
            fragment_retries=_as_int(dl_raw.get("fragment_retries"), "downloader.fragment_retries", 3),
            socket_timeout=_as_int(dl_raw.get("socket_timeout"), "downloader.socket_timeout", 30),
            timeout_seconds=_as_int(dl_raw.get("timeout_seconds"), "downloader.timeout_seconds", 1800),
            max_filesize_mb=_as_int(dl_raw.get("max_filesize_mb"), "downloader.max_filesize_mb", 0),
            write_thumbnail=_as_bool(dl_raw.get("write_thumbnail"), True),
            write_subs=_as_bool(dl_raw.get("write_subs"), False),
            sub_langs=str(dl_raw.get("sub_langs", "zh.*,en.*")),
            ytdlp_path=str(dl_raw.get("ytdlp_path", "") or ""),
            extra_args=[str(a) for a in _as_list(dl_raw.get("extra_args"))],
        )

        dy_raw = _section(raw, "douyin")
        douyin = DouyinConfig(
            enabled=_as_bool(dy_raw.get("enabled"), True),
            cookies_from_browser=str(dy_raw.get("cookies_from_browser", "") or "").strip(),
            cookies_file=resolve_path(dy_raw.get("cookies_file")),
            prefer_mp4=_as_bool(dy_raw.get("prefer_mp4"), True),
            allow_low_quality_fallback=_as_bool(dy_raw.get("allow_low_quality_fallback"), True),
            timeout_seconds=max(
                10, _as_int(dy_raw.get("timeout_seconds"), "douyin.timeout_seconds", 120)
            ),
        )

        ed_raw = _section(raw, "editor")
        delogo: list[DelogoRegion] = []
        for index, region in enumerate(_as_list(ed_raw.get("delogo"))):
            if isinstance(region, dict):
                delogo.append(
                    DelogoRegion(
                        x=_as_int(region.get("x"), f"editor.delogo[{index}].x"),
                        y=_as_int(region.get("y"), f"editor.delogo[{index}].y"),
                        w=_as_int(region.get("w"), f"editor.delogo[{index}].w"),
                        h=_as_int(region.get("h"), f"editor.delogo[{index}].h"),
                    )
                )
            elif isinstance(region, (list, tuple)) and len(region) == 4:
                delogo.append(DelogoRegion(*(_as_int(v, f"editor.delogo[{index}]") for v in region)))
            else:
                raise ConfigError(
                    f"editor.delogo[{index}] phai la dict {{x,y,w,h}} hoac mang [x,y,w,h]."
                )
        editor = EditorConfig(
            enabled=_as_bool(ed_raw.get("enabled"), True),
            mode=str(ed_raw.get("mode", "pad")).lower(),
            width=_as_int(ed_raw.get("width"), "editor.width", 1920),
            height=_as_int(ed_raw.get("height"), "editor.height", 1080),
            fps=_as_float(ed_raw.get("fps"), "editor.fps", 30.0),
            speed=_as_float(ed_raw.get("speed"), "editor.speed", 1.0),
            audio_normalize=_as_bool(ed_raw.get("audio_normalize"), True),
            loudnorm=str(ed_raw.get("loudnorm", "I=-16:TP=-1.5:LRA=11")),
            delogo=delogo,
            subtitles=str(ed_raw.get("subtitles", "auto") or ""),
            crf=_as_int(ed_raw.get("crf"), "editor.crf", 20),
            preset=str(ed_raw.get("preset", "veryfast")),
            video_codec=str(ed_raw.get("video_codec", "libx264")),
            audio_codec=str(ed_raw.get("audio_codec", "aac")),
            audio_bitrate=str(ed_raw.get("audio_bitrate", "192k")),
            trim_start=max(0.0, _as_float(ed_raw.get("trim_start"), "editor.trim_start", 0.0)),
            max_duration_seconds=max(0.0, _as_float(ed_raw.get("max_duration_seconds"), "editor.max_duration_seconds", 0.0)),
            extra_filters=[str(f) for f in _as_list(ed_raw.get("extra_filters"))],
            extra_args=[str(a) for a in _as_list(ed_raw.get("extra_args"))],
            ffmpeg_path=str(ed_raw.get("ffmpeg_path", "ffmpeg") or "ffmpeg"),
            ffprobe_path=str(ed_raw.get("ffprobe_path", "ffprobe") or "ffprobe"),
        )

        wm_raw = _section(raw, "watermark")
        watermark = WatermarkConfig(
            enabled=_as_bool(wm_raw.get("enabled"), False),
            type=str(wm_raw.get("type", "image") or "image").lower().strip(),
            image_path=resolve_path(wm_raw.get("image_path", "assets/watermark.png")),
            position=str(wm_raw.get("position", "bottom_right") or "bottom_right").lower().strip(),
            opacity=_as_float(wm_raw.get("opacity"), "watermark.opacity", 0.75),
            scale=_as_float(wm_raw.get("scale"), "watermark.scale", 0.12),
            margin_percent=_as_float(wm_raw.get("margin_percent"), "watermark.margin_percent", 3.0),
            start_seconds=_as_float(wm_raw.get("start_seconds"), "watermark.start_seconds", 0.0),
            end_seconds=(
                None
                if wm_raw.get("end_seconds") in (None, "")
                else _as_float(wm_raw.get("end_seconds"), "watermark.end_seconds", 0.0)
            ),
            text=str(wm_raw.get("text", "cn2yt") if wm_raw.get("text") is not None else "cn2yt"),
            font_path=resolve_path(wm_raw.get("font_path")),
            text_color=str(wm_raw.get("text_color", "#FFFFFF") or "#FFFFFF"),
            crf=_as_int(wm_raw.get("crf"), "watermark.crf", 18),
            preset=str(wm_raw.get("preset", "veryfast") or "veryfast"),
        )

        loc_raw = dict(_section(raw, "localizer"))
        if isinstance(raw.get("localize"), dict):
            loc_raw.update(raw["localize"])
        oa_raw = _section(loc_raw, "openai")
        tr_raw = _section(loc_raw, "tokenrouter")
        tag_raw = _section(loc_raw, "hashtags")
        translator = str(loc_raw.get("provider") or loc_raw.get("translator") or "auto").lower()
        tokenrouter = TokenRouterConfig(
            api_key=str(tr_raw.get("api_key", "") or "").strip(),
            api_key_env=str(tr_raw.get("api_key_env", "TOKENROUTER_API_KEY")),
            base_url=str(tr_raw.get("base_url", "https://api.tokenrouter.com/v1")),
            model=str(tr_raw.get("model", "deepseek/deepseek-v4.1-flash-1017-free")),
            temperature=_as_float(tr_raw.get("temperature"), "localize.tokenrouter.temperature", 0.3),
            timeout_seconds=_as_int(tr_raw.get("timeout_seconds"), "localize.tokenrouter.timeout_seconds", 60),
            max_retries=max(0, _as_int(tr_raw.get("max_retries"), "localize.tokenrouter.max_retries", 4)),
            requests_per_minute=max(
                1, _as_int(tr_raw.get("requests_per_minute"), "localize.tokenrouter.requests_per_minute", 25)
            ),
            batch_size=max(1, _as_int(tr_raw.get("batch_size"), "localize.tokenrouter.batch_size", 15)),
            batch_char_limit=max(
                500, _as_int(tr_raw.get("batch_char_limit"), "localize.tokenrouter.batch_char_limit", 4000)
            ),
            max_title_chars=max(
                10, _as_int(tr_raw.get("max_title_chars"), "localize.tokenrouter.max_title_chars", 100)
            ),
            max_description_chars=max(
                100,
                _as_int(tr_raw.get("max_description_chars"), "localize.tokenrouter.max_description_chars", 5000),
            ),
            max_tags=max(1, _as_int(tr_raw.get("max_tags"), "localize.tokenrouter.max_tags", 15)),
            max_tag_chars=max(
                1, _as_int(tr_raw.get("max_tag_chars"), "localize.tokenrouter.max_tag_chars", 30)
            ),
        )
        fallback_providers = [
            str(value).strip().lower()
            for value in _as_list(loc_raw.get("fallback_providers"))
            if str(value).strip()
        ]
        if not fallback_providers:
            fallback_providers = ["google", "none"] if translator in ("tokenrouter", "openai", "auto") else ["none"]
        if "none" not in fallback_providers:
            fallback_providers.append("none")
        localizer = LocalizerConfig(
            target_language=str(loc_raw.get("target_language", "vi")),
            translator=translator,
            fallback_providers=fallback_providers,
            openai=OpenAIConfig(
                api_key_env=str(oa_raw.get("api_key_env", "OPENAI_API_KEY")),
                base_url=str(oa_raw.get("base_url", os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"))),
                model=str(oa_raw.get("model", "gpt-4o-mini")),
                timeout_seconds=_as_int(oa_raw.get("timeout_seconds"), "localizer.openai.timeout_seconds", 60),
            ),
            tokenrouter=tokenrouter,
            hashtags=HashtagConfig(
                mode=str(tag_raw.get("mode", "hybrid")).lower(),
                count=max(0, _as_int(tag_raw.get("count"), "localizer.hashtags.count", 12)),
                always_include=[str(t) for t in _as_list(tag_raw.get("always_include"))],
                blocklist=[str(t).lower() for t in _as_list(tag_raw.get("blocklist"))],
            ),
            title_suffix=str(loc_raw.get("title_suffix", "") or ""),
            max_title_length=min(
                100,
                max(
                    10,
                    _as_int(
                        loc_raw.get("max_title_length"),
                        "localizer.max_title_length",
                        tokenrouter.max_title_chars,
                    ),
                ),
            ),
            max_description_length=min(
                5000,
                max(
                    100,
                    _as_int(
                        loc_raw.get("max_description_length"),
                        "localizer.max_description_length",
                        tokenrouter.max_description_chars,
                    ),
                ),
            ),
            max_tags=max(
                1,
                _as_int(loc_raw.get("max_tags"), "localizer.max_tags", tokenrouter.max_tags),
            ),
            max_tag_chars=max(
                1,
                _as_int(loc_raw.get("max_tag_chars"), "localizer.max_tag_chars", tokenrouter.max_tag_chars),
            ),
            include_source_credit=_as_bool(loc_raw.get("include_source_credit"), True),
            description_template=str(loc_raw.get("description_template", "") or ""),
        )

        yt_raw = _section(raw, "youtube")
        youtube = YouTubeConfig(
            enabled=_as_bool(yt_raw.get("enabled"), True),
            cookies_file=resolve_path(yt_raw.get("cookies_file")),
            po_token_provider=str(yt_raw.get("po_token_provider", "") or "").strip(),
            allow_bot_check_retry=_as_bool(yt_raw.get("allow_bot_check_retry"), False),
            max_probe_retries=max(
                0, _as_int(yt_raw.get("max_probe_retries"), "youtube.max_probe_retries", 1)
            ),
            client_secret_file=resolve_path(yt_raw.get("client_secret_file", "secrets/client_secret.json")),
            token_file=resolve_path(yt_raw.get("token_file", "data/token.json")),
            privacy_status=str(yt_raw.get("privacy_status", "private")).lower(),
            category_id=str(yt_raw.get("category_id", "22")),
            made_for_kids=_as_bool(yt_raw.get("made_for_kids"), False),
            default_language=str(yt_raw.get("default_language", "vi")),
            default_audio_language=str(yt_raw.get("default_audio_language", "zh")),
            dry_run=_as_bool(yt_raw.get("dry_run"), True),
            upload_thumbnail=_as_bool(yt_raw.get("upload_thumbnail"), True),
            retries=_as_int(yt_raw.get("retries"), "youtube.retries", 3),
            daily_upload_limit=_as_int(yt_raw.get("daily_upload_limit"), "youtube.daily_upload_limit", 6),
        )

        legal_raw = _section(raw, "legal")
        legal = LegalConfig(
            require_license=_as_bool(legal_raw.get("require_license"), True),
            allow_platform_default_license=_as_bool(legal_raw.get("allow_platform_default_license"), False),
            allowlisted_licenses=[str(v).strip() for v in _as_list(legal_raw.get("allowlisted_licenses")) if str(v).strip()],
            allowlisted_uploaders=[str(v).strip() for v in _as_list(legal_raw.get("allowlisted_uploaders")) if str(v).strip()],
            allowlisted_platforms=[str(v).strip().lower() for v in _as_list(legal_raw.get("allowlisted_platforms")) if str(v).strip()],
            blocked_keywords=[str(v).strip().lower() for v in _as_list(legal_raw.get("blocked_keywords")) if str(v).strip()],
            blocked_uploaders=[str(v).strip().lower() for v in _as_list(legal_raw.get("blocked_uploaders")) if str(v).strip()],
        )

        state_raw = _section(raw, "state")
        db_path = resolve_path(state_raw.get("db_path", "data/state.sqlite3")) or (PROJECT_ROOT / "data" / "state.sqlite3")

        cleanup_raw_present = isinstance(raw.get("cleanup"), dict)
        cl_raw = _section(raw, "cleanup")
        keep_final = resolve_path(cl_raw.get("keep_final_in", "data/final")) or (PROJECT_ROOT / "data" / "final")
        cleanup = CleanupConfig(
            enabled=_as_bool(cl_raw.get("enabled"), True) if cleanup_raw_present else False,
            mode=str(cl_raw.get("mode", "after_success")).lower(),
            keep_final_in=keep_final,
            work_root=workdir,
            delete_raw_video=_as_bool(cl_raw.get("delete_raw_video"), True),
            delete_subtitles=_as_bool(cl_raw.get("delete_subtitles"), True),
            delete_raw_metadata=_as_bool(cl_raw.get("delete_raw_metadata"), True),
            delete_thumbnail_source=_as_bool(cl_raw.get("delete_thumbnail_source"), False),
            delete_work_dir=_as_bool(cl_raw.get("delete_work_dir"), True),
            delete_temp_files=_as_bool(cl_raw.get("delete_temp_files"), True),
            keep_audit_log=_as_bool(cl_raw.get("keep_audit_log"), True),
            keep_upload_manifests=_as_bool(cl_raw.get("keep_upload_manifests"), True),
            keep_debug_files=_as_bool(cl_raw.get("keep_debug_files"), True),
            numbered_final=_as_bool(cl_raw.get("numbered_final"), False),
            retention_days=max(0, _as_int(cl_raw.get("retention_days"), "cleanup.retention_days", 0)),
            category_id=youtube.category_id,
            target_language=localizer.target_language,
            configured=cleanup_raw_present,
        )

        sched_raw = _section(raw, "scheduler")
        scheduler = SchedulerConfig(
            mode=str(sched_raw.get("mode", "interval")).lower(),
            cron=str(sched_raw.get("cron", "0 */6 * * *")),
            interval_minutes=max(1, _as_int(sched_raw.get("interval_minutes"), "scheduler.interval_minutes", 360)),
        )

        sub_raw_present = isinstance(raw.get("subtitles"), dict)
        sub_raw = _section(raw, "subtitles")
        ocr_bottom_ratio = min(
            0.9,
            max(
                0.05,
                _as_float(sub_raw.get("ocr_bottom_ratio"), "subtitles.ocr_bottom_ratio", 0.42),
            ),
        )
        subtitle_band_ratio = min(
            0.9,
            max(
                0.05,
                _as_float(
                    sub_raw.get("subtitle_band_ratio"),
                    "subtitles.subtitle_band_ratio",
                    ocr_bottom_ratio,
                ),
            ),
        )
        subtitles = SubtitlesConfig(
            enabled=_as_bool(sub_raw.get("enabled"), True) if sub_raw_present else False,
            mode=str(sub_raw.get("mode", "hardsub")).lower(),
            ocr_engine=str(sub_raw.get("ocr_engine", "rapidocr")).lower(),
            ocr_mode=str(sub_raw.get("ocr_mode", "subtitle_only")).lower(),
            ocr_sample_fps=max(
                0.5, _as_float(sub_raw.get("ocr_sample_fps"), "subtitles.ocr_sample_fps", 3.0)
            ),
            ocr_region=str(sub_raw.get("ocr_region", "bottom")).lower(),
            ocr_bottom_ratio=ocr_bottom_ratio,
            subtitle_band_ratio=subtitle_band_ratio,
            ocr_band_mode=str(sub_raw.get("ocr_band_mode", "ratio")).lower(),
            ocr_preprocess=str(sub_raw.get("ocr_preprocess", "clahe")).lower(),
            ocr_min_confidence=min(
                1.0,
                max(
                    0.0,
                    _as_float(
                        sub_raw.get("ocr_min_confidence"),
                        "subtitles.ocr_min_confidence",
                        0.7,
                    ),
                ),
            ),
            ocr_temporal_min_frames=max(
                1,
                _as_int(
                    sub_raw.get("ocr_temporal_min_frames"),
                    "subtitles.ocr_temporal_min_frames",
                    2,
                ),
            ),
            ocr_max_line_height_ratio=min(
                0.6,
                max(
                    0.02,
                    _as_float(
                        sub_raw.get("ocr_max_line_height_ratio"),
                        "subtitles.ocr_max_line_height_ratio",
                        0.14,
                    ),
                ),
            ),
            ocr_upscale_min_height_px=max(
                0,
                _as_int(
                    sub_raw.get("ocr_upscale_min_height_px"),
                    "subtitles.ocr_upscale_min_height_px",
                    20,
                ),
            ),
            ocr_upscale_factor=min(
                3.0,
                max(
                    1.0,
                    _as_float(
                        sub_raw.get("ocr_upscale_factor"),
                        "subtitles.ocr_upscale_factor",
                        1.5,
                    ),
                ),
            ),
            ocr_debug=_as_bool(sub_raw.get("ocr_debug"), True),
            merge_gap_ms=max(
                0, _as_int(sub_raw.get("merge_gap_ms"), "subtitles.merge_gap_ms", 180)
            ),
            phrase_merge_enabled=_as_bool(
                sub_raw.get("phrase_merge_enabled"), True
            ),
            phrase_merge_gap_ms=max(
                0,
                _as_int(
                    sub_raw.get("phrase_merge_gap_ms"),
                    "subtitles.phrase_merge_gap_ms",
                    400,
                ),
            ),
            phrase_max_chars=max(
                2,
                _as_int(
                    sub_raw.get("phrase_max_chars"),
                    "subtitles.phrase_max_chars",
                    60,
                ),
            ),
            phrase_merge_max_duration_ms=max(
                0,
                _as_int(
                    sub_raw.get("phrase_merge_max_duration_ms"),
                    "subtitles.phrase_merge_max_duration_ms",
                    3000,
                ),
            ),
            target_language=str(sub_raw.get("target_language", localizer.target_language)),
            mask_original=_as_bool(sub_raw.get("mask_original"), True),
            mask_mode=str(sub_raw.get("mask_mode", "box_blur_feather")).lower(),
            mask_box_height_ratio=min(
                0.9,
                max(
                    0.02,
                    _as_float(
                        sub_raw.get("mask_box_height_ratio"),
                        "subtitles.mask_box_height_ratio",
                        0.16,
                    ),
                ),
            ),
            mask_box_bottom_margin_ratio=min(
                0.5,
                max(
                    0.0,
                    _as_float(
                        sub_raw.get("mask_box_bottom_margin_ratio"),
                        "subtitles.mask_box_bottom_margin_ratio",
                        0.02,
                    ),
                ),
            ),
            mask_opacity=min(
                1.0,
                max(
                    0.0,
                    _as_float(sub_raw.get("mask_opacity"), "subtitles.mask_opacity", 1.0),
                ),
            ),
            mask_from_ocr_bbox=_as_bool(sub_raw.get("mask_from_ocr_bbox"), True),
            mask_bbox_padding_px=max(
                0,
                _as_int(
                    sub_raw.get("mask_bbox_padding_px"),
                    "subtitles.mask_bbox_padding_px",
                    12,
                ),
            ),
            mask_time_padding_ms=max(
                0,
                _as_int(
                    sub_raw.get("mask_time_padding_ms"),
                    "subtitles.mask_time_padding_ms",
                    0,
                ),
            ),
            mask_feather_px=max(
                0,
                _as_int(
                    sub_raw.get("mask_feather_px"),
                    "subtitles.mask_feather_px",
                    12,
                ),
            ),
            mask_blur_sigma=max(
                1.0,
                _as_float(
                    sub_raw.get("mask_blur_sigma"),
                    "subtitles.mask_blur_sigma",
                    12.0,
                ),
            ),
            mask_clamp_max_height_ratio=min(
                0.4,
                max(
                    0.05,
                    _as_float(
                        sub_raw.get(
                            "mask_clamp_max_height_ratio",
                            sub_raw.get("mask_max_height_ratio"),
                        ),
                        "subtitles.mask_clamp_max_height_ratio",
                        0.4,
                    ),
                ),
            ),
            mask_color_match_opacity=min(
                1.0,
                max(
                    0.0,
                    _as_float(
                        sub_raw.get("mask_color_match_opacity"),
                        "subtitles.mask_color_match_opacity",
                        0.95,
                    ),
                ),
            ),
            mask_auto_variance_threshold=max(
                0.0,
                _as_float(
                    sub_raw.get("mask_auto_variance_threshold"),
                    "subtitles.mask_auto_variance_threshold",
                    240.0,
                ),
            ),
            mask_inpaint_radius=max(
                1,
                _as_int(
                    sub_raw.get("mask_inpaint_radius"),
                    "subtitles.mask_inpaint_radius",
                    3,
                ),
            ),
            mask_use_content_rect_fallback=_as_bool(
                sub_raw.get("mask_use_content_rect_fallback"), True
            ),
            subtitle_placement=str(sub_raw.get("subtitle_placement", "auto")).lower(),
            verify_after_burn=_as_bool(sub_raw.get("verify_after_burn"), True),
            verify_sample_frames=max(
                1,
                _as_int(
                    sub_raw.get("verify_sample_frames"),
                    "subtitles.verify_sample_frames",
                    4,
                ),
            ),
            ass_font=str(sub_raw.get("ass_font", "Arial")),
            ass_font_size=max(10, _as_int(sub_raw.get("ass_font_size"), "subtitles.ass_font_size", 48)),
            ass_primary_color=str(sub_raw.get("ass_primary_color", "&H00FFFFFF")),
            ass_outline_color=str(sub_raw.get("ass_outline_color", "&H00000000")),
            ass_outline=max(0, _as_int(sub_raw.get("ass_outline"), "subtitles.ass_outline", 3)),
            ass_shadow=max(0, _as_int(sub_raw.get("ass_shadow"), "subtitles.ass_shadow", 0)),
            ass_margin_v=max(0, _as_int(sub_raw.get("ass_margin_v"), "subtitles.ass_margin_v", 40)),
        )

        dash_raw = _section(raw, "dashboard")
        dashboard = DashboardConfig(
            enabled=_as_bool(dash_raw.get("enabled"), True),
            host=str(dash_raw.get("host", "127.0.0.1")),
            port=max(1, _as_int(dash_raw.get("port"), "dashboard.port", 8765)),
            refresh_seconds=max(
                1, _as_int(dash_raw.get("refresh_seconds"), "dashboard.refresh_seconds", 5)
            ),
        )

        dub_raw_present = isinstance(raw.get("dubbing"), dict)
        dub_raw = _section(raw, "dubbing")
        tts_raw = _section(dub_raw, "openai_compatible")
        phrase_merge_raw = _section(dub_raw, "phrase_merge")
        dubbing = DubbingConfig(
            enabled=_as_bool(dub_raw.get("enabled"), True) if dub_raw_present else False,
            provider=str(dub_raw.get("provider", "edge")).lower(),
            fallback_providers=[
                str(value).strip().lower()
                for value in _as_list(dub_raw.get("fallback_providers"))
                if str(value).strip()
            ]
            or ["openai_compatible", "edge"],
            voice=str(dub_raw.get("voice", "") or "").strip(),
            voice_map={
                str(key): str(value)
                for key, value in _section(dub_raw, "voice_map").items()
            }
            or {
                "male": "vi-VN-NamMinhNeural",
                "female": "vi-VN-HoaiMyNeural",
                "unknown": "vi-VN-NamMinhNeural",
            },
            rate=str(dub_raw.get("rate", "+0%")),
            pitch=str(dub_raw.get("pitch", "+0Hz")),
            audio_mode=str(dub_raw.get("audio_mode", "duck")).lower(),
            allow_overflow=_as_bool(dub_raw.get("allow_overflow"), True),
            overflow_max_ms=max(
                0, _as_int(dub_raw.get("overflow_max_ms"), "dubbing.overflow_max_ms", 400)
            ),
            trim_fade_ms=max(
                0, _as_int(dub_raw.get("trim_fade_ms"), "dubbing.trim_fade_ms", 200)
            ),
            segment_rebalance=_as_bool(dub_raw.get("segment_rebalance"), True),
            tts_normalize_lufs=_as_float(
                dub_raw.get("tts_normalize_lufs"), "dubbing.tts_normalize_lufs", -16.0
            ),
            tts_true_peak=_as_float(
                dub_raw.get("tts_true_peak"), "dubbing.tts_true_peak", -1.5
            ),
            tts_lra=_as_float(dub_raw.get("tts_lra"), "dubbing.tts_lra", 11.0),
            tts_compressor=_as_bool(dub_raw.get("tts_compressor"), True),
            edge_ssml_breaks=_as_bool(dub_raw.get("edge_ssml_breaks"), True),
            demucs_model=str(dub_raw.get("demucs_model", "htdemucs")),
            demucs_device=str(dub_raw.get("demucs_device", "cpu")),
            duck_original_volume=min(
                1.0,
                max(
                    0.0,
                    _as_float(
                        dub_raw.get("duck_original_volume"),
                        "dubbing.duck_original_volume",
                        0.06,
                    ),
                ),
            ),
            tts_volume=min(
                2.0,
                max(
                    0.0,
                    _as_float(dub_raw.get("tts_volume"), "dubbing.tts_volume", 1.0),
                ),
            ),
            max_speedup=min(
                3.0,
                max(1.0, _as_float(dub_raw.get("max_speedup"), "dubbing.max_speedup", 1.15)),
            ),
            min_speedup=min(
                1.0,
                max(0.5, _as_float(dub_raw.get("min_speedup"), "dubbing.min_speedup", 0.95)),
            ),
            silence_pad_ms=max(
                0, _as_int(dub_raw.get("silence_pad_ms"), "dubbing.silence_pad_ms", 120)
            ),
            phrase_merge=PhraseMergeConfig(
                enabled=_as_bool(
                    phrase_merge_raw.get("enabled"),
                    _as_bool(dub_raw.get("phrase_merge_enabled"), True),
                ),
                max_gap_ms=max(
                    0,
                    _as_int(
                        phrase_merge_raw.get("max_gap_ms"),
                        "dubbing.phrase_merge.max_gap_ms",
                        350,
                    ),
                ),
                max_duration_ms=max(
                    500,
                    _as_int(
                        phrase_merge_raw.get("max_duration_ms"),
                        "dubbing.phrase_merge.max_duration_ms",
                        7000,
                    ),
                ),
                max_chars=max(
                    10,
                    _as_int(
                        phrase_merge_raw.get("max_chars"),
                        "dubbing.phrase_merge.max_chars",
                        120,
                    ),
                ),
                cascade_max_shift_ms=max(
                    0,
                    _as_int(
                        phrase_merge_raw.get("cascade_max_shift_ms"),
                        "dubbing.phrase_merge.cascade_max_shift_ms",
                        1500,
                    ),
                ),
            ),
            tts_retry_attempts=min(
                10,
                max(
                    1,
                    _as_int(
                        dub_raw.get("tts_retry_attempts"),
                        "dubbing.tts_retry_attempts",
                        5,
                    ),
                ),
            ),
            tts_retry_base_ms=max(
                100,
                _as_int(
                    dub_raw.get("tts_retry_base_ms"),
                    "dubbing.tts_retry_base_ms",
                    2000,
                ),
            ),
            tts_retry_max_ms=max(
                500,
                _as_int(
                    dub_raw.get("tts_retry_max_ms"),
                    "dubbing.tts_retry_max_ms",
                    30000,
                ),
            ),
            tts_final_retry_delay_ms=max(
                0,
                _as_int(
                    dub_raw.get("tts_final_retry_delay_ms"),
                    "dubbing.tts_final_retry_delay_ms",
                    60000,
                ),
            ),
            tts_voice_fallback=_as_bool(dub_raw.get("tts_voice_fallback"), True),
            tts_fallback_voice_attempts=min(
                10,
                max(
                    1,
                    _as_int(
                        dub_raw.get("tts_fallback_voice_attempts"),
                        "dubbing.tts_fallback_voice_attempts",
                        3,
                    ),
                ),
            ),
            tts_cache_enabled=_as_bool(dub_raw.get("tts_cache_enabled"), True),
            voice_pool=[
                str(item).strip()
                for item in (dub_raw.get("voice_pool") or [])
                if str(item).strip()
            ]
            if isinstance(dub_raw.get("voice_pool"), list)
            else [],
            tts_request_delay_ms=max(
                0,
                _as_int(
                    dub_raw.get("tts_request_delay_ms"),
                    "dubbing.tts_request_delay_ms",
                    0,
                ),
            ),
            tts_cooldown_seconds=max(
                0,
                _as_int(
                    dub_raw.get("tts_cooldown_seconds"),
                    "dubbing.tts_cooldown_seconds",
                    0,
                ),
            ),
            output_suffix=str(dub_raw.get("output_suffix", "_dubbed_vi")),
            openai_compatible=OpenAICompatibleTTSConfig(
                api_key=str(tts_raw.get("api_key", "") or "").strip(),
                base_url=str(tts_raw.get("base_url", "https://api.tokenrouter.com/v1")),
                model=str(tts_raw.get("model", "tts-1")),
                voice=str(tts_raw.get("voice", "alloy")),
                timeout_seconds=max(
                    10,
                    _as_int(
                        tts_raw.get("timeout_seconds"),
                        "dubbing.openai_compatible.timeout_seconds",
                        60,
                    ),
                ),
            ),
        )

        return cls(
            path=path,
            raw=raw,
            app=app,
            discovery=discovery,
            downloader=downloader,
            editor=editor,
            localizer=localizer,
            youtube=youtube,
            legal=legal,
            state=StateConfig(db_path=db_path),
            scheduler=scheduler,
            cleanup=cleanup,
            douyin=douyin,
            subtitles=subtitles,
            dubbing=dubbing,
            dashboard=dashboard,
            watermark=watermark,
        )

    def validate(self) -> None:
        if self.editor.mode not in ("pad", "crop", "none"):
            raise ConfigError("editor.mode phai la 'pad', 'crop' hoac 'none'.")
        if self.editor.width <= 0 or self.editor.height <= 0:
            raise ConfigError("editor.width/height phai > 0.")
        if self.editor.width % 2 or self.editor.height % 2:
            raise ConfigError("editor.width/height phai la so chan (yeu cau cua H.264).")
        if not 0.1 <= self.editor.speed <= 10:
            raise ConfigError("editor.speed phai trong khoang 0.1 - 10.")
        if self.editor.fps < 0:
            raise ConfigError("editor.fps khong duoc am.")
        if self.localizer.translator not in ("auto", "google", "openai", "tokenrouter", "none"):
            raise ConfigError(
                "localizer.translator/provider phai la auto|google|openai|tokenrouter|none."
            )
        if any(
            provider not in ("google", "openai", "tokenrouter", "none")
            for provider in self.localizer.fallback_providers
        ):
            raise ConfigError("localizer.fallback_providers chi ho tro google|openai|tokenrouter|none.")
        if self.localizer.hashtags.mode not in ("local", "llm", "hybrid", "none"):
            raise ConfigError("localizer.hashtags.mode phai la local|llm|hybrid|none.")
        if self.youtube.privacy_status not in ("private", "unlisted", "public"):
            raise ConfigError("youtube.privacy_status phai la private|unlisted|public.")
        if self.youtube.max_probe_retries < 0:
            raise ConfigError("youtube.max_probe_retries phai >= 0.")
        if self.cleanup.mode not in ("never", "after_dry_run", "after_success", "manual_only"):
            raise ConfigError(
                "cleanup.mode phai la never|after_dry_run|after_success|manual_only."
            )
        self.watermark.validate()
        if self.subtitles.mode not in ("hardsub", "softsub", "both", "auto"):
            raise ConfigError("subtitles.mode phai la hardsub|softsub|both|auto.")
        if self.subtitles.mask_mode not in (
            "box_black",
            "box_blur",
            "box_blur_feather",
            "color_match",
            "inpaint",
            "auto",
            "none",
        ):
            raise ConfigError(
                "subtitles.mask_mode phai la box_black|box_blur|box_blur_feather|color_match|inpaint|auto|none."
            )
        if self.subtitles.ocr_engine not in ("rapidocr", "paddleocr"):
            raise ConfigError("subtitles.ocr_engine phai la rapidocr|paddleocr.")
        if self.subtitles.ocr_mode not in ("subtitle_only", "full_frame"):
            raise ConfigError("subtitles.ocr_mode phai la subtitle_only|full_frame.")
        if self.subtitles.ocr_band_mode not in ("ratio", "auto"):
            raise ConfigError("subtitles.ocr_band_mode phai la ratio|auto.")
        if self.subtitles.ocr_preprocess not in ("clahe", "adaptive", "none"):
            raise ConfigError("subtitles.ocr_preprocess phai la clahe|adaptive|none.")
        if self.dubbing.provider not in ("edge", "openai_compatible", "rvc", "xtts"):
            raise ConfigError("dubbing.provider phai la edge|openai_compatible|rvc|xtts.")
        if any(
            provider not in ("edge", "openai_compatible", "rvc", "xtts")
            for provider in self.dubbing.fallback_providers
        ):
            raise ConfigError("dubbing.fallback_providers chi ho tro edge|openai_compatible.")
        if self.dubbing.audio_mode not in ("duck", "replace", "demucs"):
            raise ConfigError("dubbing.audio_mode phai la duck|replace|demucs.")
        if not self.dubbing.voice.strip() and not self.dubbing.voice_map:
            raise ConfigError("dubbing.voice khong duoc rong neu khong co voice_map.")
        if self.scheduler.mode not in ("cron", "interval"):
            raise ConfigError("scheduler.mode phai la 'cron' hoac 'interval'.")
        if not (self.discovery.keywords or self.discovery.channels or self.discovery.feed_file):
            raise ConfigError(
                "Can cau hinh it nhat mot nguon: discovery.keywords, discovery.channels hoac discovery.feed_file."
            )

    def ensure_directories(self) -> None:
        for directory in (
            self.app.workdir,
            self.app.library_dir,
            self.app.log_dir,
            self.state.db_path.parent,
            self.cleanup.keep_final_in,
            self.youtube.token_file.parent if self.youtube.token_file else None,
        ):
            if directory is not None:
                directory.mkdir(parents=True, exist_ok=True)

    def youtube_cookie_file(self) -> Path | None:
        if self.youtube.cookies_file is not None:
            return self.youtube.cookies_file
        path = self.discovery.cookies.get("youtube")
        if path is not None and path.is_file():
            return path
        if self.downloader.cookies_file and self.downloader.cookies_file.is_file():
            return self.downloader.cookies_file
        return None

    def cookie_for(self, platform: str) -> Path | None:
        if platform == "youtube":
            return self.youtube_cookie_file()
        if platform == "douyin" and self.douyin.cookies_file is not None:
            if self.douyin.cookies_file.is_file():
                return self.douyin.cookies_file
        path = self.discovery.cookies.get(platform)
        if path is not None and path.is_file():
            return path
        if self.downloader.cookies_file and self.downloader.cookies_file.is_file():
            return self.downloader.cookies_file
        return None

    def browser_for(self, platform: str) -> str:
        if platform == "douyin" and self.douyin.cookies_from_browser:
            return self.douyin.cookies_from_browser
        return self.downloader.cookies_from_browser

    def douyin_cookie_configured(self) -> bool:
        return bool(self.cookie_for("douyin") or self.browser_for("douyin"))
