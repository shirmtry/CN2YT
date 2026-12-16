from __future__ import annotations

import logging

from ..config import Config, SourceConfig
from ..models import Candidate
from ..ytdlp import find_ytdlp, parse_json_output, run_ytdlp
from .base import Source
from .common import entry_to_candidate


class YtDlpSearchSource(Source):
    """Tim kiem qua yt-dlp voi search prefix (vi du: bilisearch, ytsearch)."""

    def __init__(self, config: Config, source: SourceConfig, logger: logging.Logger) -> None:
        super().__init__(config, source, logger)
        self.platform = source.platform

    def search(self, keywords: list[str], limit: int) -> list[Candidate]:
        prefix = self.source.search_prefix
        if not prefix:
            self.log.warning(
                "Nguon '%s' khong co search_prefix; yt-dlp khong ho tro tim kiem cho nen tang nay. "
                "Hay dung discovery.channels hoac feed_file.",
                self.platform,
            )
            return []

        per_keyword = max(1, min(limit, self.source.max_results))
        found: dict[str, Candidate] = {}
        cookie = self.config.cookie_for(self.platform)
        for keyword in keywords:
            target = f"{prefix}{per_keyword}:{keyword}"
            args = [*find_ytdlp(self.config.downloader.ytdlp_path), "--flat-playlist", "-J", "--no-warnings"]
            if cookie:
                args.extend(["--cookies", str(cookie)])
            args.extend(["--ignore-errors", target])
            try:
                result = run_ytdlp(args, timeout=120, logger=self.log)
                data = parse_json_output(result, f"yt-dlp search '{keyword}'")
            except Exception as exc:
                self.log.error("yt-dlp search '%s' that bai: %s", keyword, exc)
                continue
            entries = data.get("entries") or []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                candidate = entry_to_candidate(entry, self.platform)
                if candidate is None:
                    continue
                if candidate.views < max(self.source.min_views, self.discovery.min_views):
                    continue
                found.setdefault(candidate.video_id, candidate)
        self.log.info("yt-dlp search (%s): %s ket qua.", prefix, len(found))
        return list(found.values())[:limit]
