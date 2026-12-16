from __future__ import annotations

import logging

from ..config import Config
from ..models import Candidate
from .bilibili import BilibiliSearchSource
from .channels import ChannelWatcher
from .feed import FeedSource
from .ytdlp_search import YtDlpSearchSource

__all__ = ["discover_all", "BilibiliSearchSource", "YtDlpSearchSource", "ChannelWatcher", "FeedSource"]


def discover_all(config: Config, logger: logging.Logger) -> list[Candidate]:
    log = logger.getChild("discovery")
    found: dict[str, Candidate] = {}
    keywords = config.discovery.keywords

    if keywords:
        enabled = config.discovery.enabled_sources()
        if not enabled:
            log.warning(
                "Co discovery.keywords nhung khong co source nao duoc bat; "
                "them source (vi du platform: bilibili) trong config."
            )
        for source in enabled:
            if source.platform == "bilibili":
                instance = BilibiliSearchSource(config, source, log)
            elif source.search_prefix:
                instance = YtDlpSearchSource(config, source, log)
            else:
                log.warning(
                    "Nguon '%s' chua ho tro tim kiem theo tu khoa (yt-dlp khong co search extractor). "
                    "Dung discovery.channels hoac feed_file.",
                    source.platform,
                )
                continue
            try:
                candidates = instance.search(keywords, config.discovery.per_source_limit)
            except Exception as exc:
                log.error("Nguon '%s' loi: %s", source.platform, exc)
                continue
            for candidate in candidates:
                found.setdefault(candidate.key, candidate)

    watcher = ChannelWatcher(config, log)
    for candidate in watcher.discover():
        found.setdefault(candidate.key, candidate)

    for candidate in FeedSource(config, log).discover():
        found.setdefault(candidate.key, candidate)

    return list(found.values())
