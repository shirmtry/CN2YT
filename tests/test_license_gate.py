from __future__ import annotations

from cn2yt.config import LegalConfig
from cn2yt.license_gate import evaluate_license
from cn2yt.models import Candidate


def candidate(platform: str = "bilibili") -> Candidate:
    return Candidate(
        platform=platform,
        video_id="BV1",
        url="https://www.bilibili.com/video/BV1",
        title="Video demo",
        author="Tac gia",
    )


def test_blocks_when_license_unknown() -> None:
    legal = LegalConfig(require_license=True)
    decision = evaluate_license(candidate(), {"title": "Video demo"}, legal)
    assert decision.allowed is False
    assert "approve" in decision.reason


def test_allows_allowlisted_license() -> None:
    legal = LegalConfig(
        require_license=True,
        allowlisted_licenses=["Creative Commons Attribution license (reuse allowed)"],
    )
    decision = evaluate_license(
        candidate(),
        {"license": "Creative Commons Attribution license (reuse allowed)"},
        legal,
    )
    assert decision.allowed is True
    assert decision.license_label.startswith("Creative Commons")


def test_allows_allowlisted_uploader() -> None:
    legal = LegalConfig(require_license=True, allowlisted_uploaders=["Tac gia"])
    decision = evaluate_license(candidate(), {"uploader": "Tac gia"}, legal)
    assert decision.allowed is True


def test_manual_override_wins() -> None:
    legal = LegalConfig(require_license=True)
    decision = evaluate_license(candidate(), {}, legal, manual_override=True)
    assert decision.allowed is True
    assert decision.manual_override is True


def test_blocked_keyword_and_uploader() -> None:
    legal = LegalConfig(
        require_license=False,
        blocked_keywords=["phim cap 3"],
        blocked_uploaders=["BadChannel"],
    )
    assert evaluate_license(candidate(), {"title": "Phim cap 3"}, legal).allowed is False
    assert evaluate_license(candidate(), {"uploader": "BadChannel"}, legal).allowed is False


def test_license_check_can_be_disabled() -> None:
    legal = LegalConfig(require_license=False)
    decision = evaluate_license(candidate(), {}, legal)
    assert decision.allowed is True
