from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Callable

from .config import Config


class Scheduler:
    def __init__(self, config: Config, logger: logging.Logger) -> None:
        self.config = config
        self.cfg = config.scheduler
        self.log = logger.getChild("scheduler")

    def next_run(self, now: datetime | None = None) -> datetime:
        now = now or datetime.now()
        if self.cfg.mode == "cron":
            try:
                from croniter import croniter
            except ImportError:
                self.log.warning("Thieu croniter; chuyen sang interval %s phut.", self.cfg.interval_minutes)
                return now + timedelta(minutes=self.cfg.interval_minutes)
            try:
                return croniter(self.cfg.cron, now).get_next(datetime)
            except (ValueError, KeyError) as exc:
                self.log.error("Cron '%s' khong hop le (%s); dung interval.", self.cfg.cron, exc)
        return now + timedelta(minutes=self.cfg.interval_minutes)

    def run_forever(self, job: Callable[[], object]) -> None:
        self.log.info(
            "Daemon bat dau (mode=%s, cron=%s, interval=%s phut).",
            self.cfg.mode,
            self.cfg.cron,
            self.cfg.interval_minutes,
        )
        try:
            while True:
                try:
                    job()
                except KeyboardInterrupt:
                    raise
                except Exception as exc:
                    self.log.error("Lan chay loi: %s", exc, exc_info=self.log.isEnabledFor(logging.DEBUG))
                upcoming = self.next_run()
                self.log.info("Lan chay tiep theo: %s", upcoming.strftime("%Y-%m-%d %H:%M:%S"))
                while True:
                    remaining = (upcoming - datetime.now()).total_seconds()
                    if remaining <= 0:
                        break
                    try:
                        time.sleep(min(30, remaining))
                    except KeyboardInterrupt:
                        raise
        except KeyboardInterrupt:
            self.log.info("Daemon dung theo yeu cau (Ctrl+C).")
