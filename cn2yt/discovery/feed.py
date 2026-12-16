from __future__ import annotations

import json
import logging
from typing import Any

from ..config import Config
from ..models import Candidate
from ..utils import derive_video_id, detect_platform, read_text_file


class FeedSource:
    """Danh sach URL thu cong (text moi dong 1 URL, hoac JSON array)."""

    def __init__(self, config: Config, logger: logging.Logger) -> None:
        self.config = config
        self.log = logger

    def discover(self) -> list[Candidate]:
        path = self.config.discovery.feed_file
        if path is None or not path.is_file():
            if path is not None:
                self.log.warning("Khong tim thay feed_file: %s", path)
            return []
        text = read_text_file(path)
        urls = self._parse(text)
        found: dict[str, Candidate] = {}
        for url in urls:
            platform = detect_platform(url)
            if platform == "unknown":
                self.log.warning("Bo qua URL khong nhan dien duoc nen tang: %s", url)
                continue
            video_id = derive_video_id(url, platform)
            candidate = Candidate(
                platform=platform,
                video_id=video_id,
                url=url,
                title="",
                raw={"feed": True},
            )
            found.setdefault(candidate.key, candidate)
        self.log.info("Feed: %s URL hop le.", len(found))
        return list(found.values())

    def _parse(self, text: str) -> list[str]:
        stripped = text.strip()
        if not stripped:
            return []
        if stripped.startswith("[") or stripped.startswith("{"):
            try:
                data: Any = json.loads(stripped)
            except ValueError:
                data = None
            if isinstance(data, list):
                return [value for item in data if (value := self._extract(item))]
            if isinstance(data, dict):
                items = data.get("urls") or data.get("videos") or []
                if isinstance(items, list):
                    return [value for item in items if (value := self._extract(item))]

        urls: list[str] = []
        for line in stripped.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            urls.append(line.split()[0])
        return urls

    @staticmethod
    def _extract(item: Any) -> str | None:
        if isinstance(item, str):
            return item.strip() or None
        if isinstance(item, dict):
            for key in ("url", "source_url", "webpage_url"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None
