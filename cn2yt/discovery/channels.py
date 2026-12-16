from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from ..config import Config
from ..models import Candidate
from ..ytdlp import find_ytdlp, parse_json_output, run_ytdlp
from ..utils import detect_platform
from .bilibili import bilibili_space_candidates, bilibili_space_mid
from .common import entry_to_candidate


class ChannelWatcher:
    """Theo doi kenh/space: liet ke video moi nhat bang yt-dlp hoac API Bilibili."""

    def __init__(self, config: Config, logger: logging.Logger) -> None:
        self.config = config
        self.log = logger

    def discover(self) -> list[Candidate]:
        per_channel = max(1, self.config.discovery.per_source_limit)
        found: dict[str, Candidate] = {}
        for channel_url in self.config.discovery.channels:
            try:
                candidates = self._list_channel(channel_url, per_channel)
            except Exception as exc:
                self.log.error("Khong liet ke duoc kenh '%s': %s", channel_url, exc)
                continue
            self.log.info("Kenh %s: %s video.", channel_url, len(candidates))
            for candidate in candidates:
                if candidate.views < self.config.discovery.min_views:
                    continue
                if not self._recent_enough(candidate.published_at):
                    continue
                found.setdefault(candidate.key, candidate)
        return list(found.values())

    def _recent_enough(self, published_at: str | None) -> bool:
        days = self.config.discovery.max_age_days
        if days <= 0 or not published_at:
            return True
        try:
            published = datetime.strptime(published_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return True
        return published >= datetime.now(timezone.utc) - timedelta(days=days)

    def _list_channel(self, channel_url: str, limit: int) -> list[Candidate]:
        mid = bilibili_space_mid(channel_url)
        if mid:
            try:
                return bilibili_space_candidates(self.config, mid, limit, self.log)
            except Exception as exc:
                self.log.warning(
                    "API space Bilibili loi (%s); thu liet ke bang yt-dlp cho %s.", exc, channel_url
                )

        platform = detect_platform(channel_url)
        args = [
            *find_ytdlp(self.config.downloader.ytdlp_path),
            "--flat-playlist",
            "-J",
            "--playlist-end",
            str(limit),
            "--no-warnings",
            "--ignore-errors",
        ]
        cookie = self.config.cookie_for(platform)
        if cookie:
            args.extend(["--cookies", str(cookie)])
        args.append(channel_url)
        result = run_ytdlp(args, timeout=180, logger=self.log)
        data = parse_json_output(result, f"liet ke kenh {channel_url}")

        entries = data.get("entries")
        if not entries:
            entries = [data]
        candidates: list[Candidate] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            candidate = entry_to_candidate(entry, platform)
            if candidate is not None:
                candidates.append(candidate)
        return candidates
