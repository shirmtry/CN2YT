from __future__ import annotations

import logging
from abc import ABC, abstractmethod

from ..config import Config, DiscoveryConfig, SourceConfig
from ..models import Candidate


class Source(ABC):
    platform = "unknown"

    def __init__(self, config: Config, source: SourceConfig, logger: logging.Logger) -> None:
        self.config = config
        self.discovery: DiscoveryConfig = config.discovery
        self.source = source
        self.log = logger

    @abstractmethod
    def search(self, keywords: list[str], limit: int) -> list[Candidate]:
        raise NotImplementedError
