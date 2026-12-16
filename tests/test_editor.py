from __future__ import annotations

from cn2yt.config import DelogoRegion, EditorConfig
from cn2yt.editor import MediaProbe, atempo_chain, build_filter_plan, valid_delogo


def probe() -> MediaProbe:
    return MediaProbe(width=1280, height=720, duration=100.0, fps=25.0, has_video=True, has_audio=True)


def test_pad_plan_and_speed() -> None:
    cfg = EditorConfig(speed=1.5, fps=30, audio_normalize=True)
    plan = build_filter_plan(cfg, probe())
    joined = ",".join(plan.video)
    assert "scale=1920:1080:force_original_aspect_ratio=decrease" in joined
    assert "pad=1920:1080" in joined
    assert "setsar=1" in joined
    assert "fps=30" in joined
    assert "setpts=(PTS/1.500000)" in joined
    assert "format=yuv420p" in joined
    assert plan.audio[0] == "atempo=1.5"
    assert plan.audio[-1].startswith("loudnorm=")


def test_crop_mode() -> None:
    cfg = EditorConfig(mode="crop", speed=1.0, fps=30, audio_normalize=False)
    plan = build_filter_plan(cfg, probe())
    joined = ",".join(plan.video)
    assert "force_original_aspect_ratio=increase" in joined
    assert "crop=1920:1080" in joined
    assert plan.audio == []


def test_delogo_only_valid_regions() -> None:
    cfg = EditorConfig(
        delogo=[DelogoRegion(10, 10, 100, 50), DelogoRegion(5000, 0, 10, 10)],
        audio_normalize=False,
    )
    plan = build_filter_plan(cfg, probe())
    assert plan.video[0] == "delogo=x=10:y=10:w=100:h=50"
    assert len([f for f in plan.video if f.startswith("delogo=")]) == 1


def test_no_filters_when_minimal() -> None:
    cfg = EditorConfig(mode="none", fps=0, speed=1.0, audio_normalize=False)
    plan = build_filter_plan(cfg, probe())
    assert plan.video == []
    assert plan.audio == []
    assert plan.has_filters is False


def test_subtitle_is_last_video_filter() -> None:
    cfg = EditorConfig(fps=30, speed=1.0, audio_normalize=False)
    plan = build_filter_plan(cfg, probe(), subtitle_file="subs.srt")
    assert plan.video[-1] == "subtitles=subs.srt"


def test_audio_normalize_without_audio_stream() -> None:
    cfg = EditorConfig(fps=30, audio_normalize=True)
    silent = MediaProbe(width=1280, height=720, has_video=True, has_audio=False)
    plan = build_filter_plan(cfg, silent)
    assert plan.audio == []


def test_atempo_chain_values() -> None:
    assert atempo_chain(1.05) == ["atempo=1.05"]
    assert atempo_chain(4.0) == ["atempo=2.0", "atempo=2.0"]
    assert atempo_chain(0.25) == ["atempo=0.5", "atempo=0.5"]
    assert atempo_chain(0.75)[0] == "atempo=0.75"


def test_valid_delogo_bounds() -> None:
    assert valid_delogo(DelogoRegion(0, 0, 10, 10), 100, 100)
    assert not valid_delogo(DelogoRegion(95, 0, 10, 10), 100, 100)
    assert not valid_delogo(DelogoRegion(0, 0, 0, 10), 100, 100)
