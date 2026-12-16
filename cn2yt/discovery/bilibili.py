from __future__ import annotations

import hashlib
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

import requests

from ..config import Config, SourceConfig
from ..errors import DiscoveryError
from ..models import Candidate
from ..utils import parse_duration, read_text_file, strip_html, to_int
from .base import Source

SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
SPACE_URL = "https://api.bilibili.com/x/space/wbi/arc/search"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]


def _cookie_header(path: Path) -> str:
    cookies: list[str] = []
    for line in read_text_file(path).splitlines():
        line = line.strip("\n")
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        parts = line.split("\t")
        if len(parts) >= 7:
            cookies.append(f"{parts[5]}={parts[6]}")
    return "; ".join(cookies)


def _mixin_key(img_key: str, sub_key: str) -> str:
    original = img_key + sub_key
    return "".join(original[index] for index in _MIXIN_KEY_ENC_TAB)[:32]


def _signed_query(params: dict[str, Any], mixin_key: str) -> str:
    params = {k: v for k, v in params.items() if v is not None}
    params["wts"] = int(time.time())
    query = urlencode(sorted(params.items()))
    params["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return urlencode(sorted(params.items()))


class BilibiliClient:
    def __init__(
        self,
        cookie_file: Path | None,
        logger: logging.Logger,
        delay: float = 2.0,
        timeout: int = 20,
    ) -> None:
        self.log = logger
        self.delay = max(0.0, delay)
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Referer": "https://www.bilibili.com/",
                "Origin": "https://www.bilibili.com",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            }
        )
        if cookie_file and cookie_file.is_file():
            header = _cookie_header(cookie_file)
            if header:
                self.session.headers["Cookie"] = header
                self.log.debug("Dung cookie Bilibili tu %s", cookie_file)
        self._mixin_key: str | None = None
        self._wbi_expires: float = 0.0
        self._last_request: float = 0.0

    def _throttle(self) -> None:
        if self.delay <= 0:
            return
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_request = time.monotonic()

    def _request(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        allow_codes: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        self._throttle()
        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                response = self.session.get(url, params=params or {}, timeout=self.timeout)
                if response.status_code == 412:
                    raise DiscoveryError(
                        "Bilibili tra ve HTTP 412 (risk control). Hay xuat cookies.txt khi da dang nhap "
                        "va tro discovery.cookies.bilibili toi file do."
                    )
                response.raise_for_status()
                payload = response.json()
            except DiscoveryError:
                raise
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                self.log.warning("Bilibili request loi (lan %s/3): %s", attempt, exc)
                time.sleep(2 * attempt)
                continue
            code = payload.get("code", 0)
            if code != 0 and code not in allow_codes:
                message = payload.get("message") or payload.get("msg") or ""
                raise DiscoveryError(f"Bilibili API loi code={code}: {message}")
            data = payload.get("data")
            return data if isinstance(data, dict) else {"_data": data}
        raise DiscoveryError(f"Khong goi duoc Bilibili API: {last_error}")

    def _ensure_wbi(self) -> str:
        if self._mixin_key and time.time() < self._wbi_expires:
            return self._mixin_key
        data = self._request(NAV_URL, allow_codes=(-101,))
        wbi = data.get("wbi_img") or {}
        img_url = str(wbi.get("img_url") or "")
        sub_url = str(wbi.get("sub_url") or "")
        if not img_url or not sub_url:
            raise DiscoveryError("Bilibili nav khong tra ve wbi_img; khong the ky request.")
        img_key = Path(urlparse(img_url).path).stem
        sub_key = Path(urlparse(sub_url).path).stem
        self._mixin_key = _mixin_key(img_key, sub_key)
        self._wbi_expires = time.time() + 6 * 3600
        return self._mixin_key

    def _signed_get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        mixin = self._ensure_wbi()
        query = _signed_query(params, mixin)
        self._throttle()
        for attempt in range(1, 4):
            try:
                response = self.session.get(f"{url}?{query}", timeout=self.timeout)
                if response.status_code == 412:
                    raise DiscoveryError(
                        "Bilibili tra ve HTTP 412 khi tim kiem. Hay xuat cookies.txt khi da dang nhap "
                        "va cau hinh discovery.cookies.bilibili (hoac bien BILIBILI_COOKIES)."
                    )
                response.raise_for_status()
                payload = response.json()
            except (requests.RequestException, ValueError) as exc:
                self.log.warning("Bilibili signed request loi (lan %s/3): %s", attempt, exc)
                time.sleep(2 * attempt)
                continue
            code = payload.get("code", 0)
            if code != 0:
                message = payload.get("message") or payload.get("msg") or ""
                raise DiscoveryError(f"Bilibili API loi code={code}: {message}")
            data = payload.get("data")
            return data if isinstance(data, dict) else {"_data": data}
        raise DiscoveryError("Khong goi duoc Bilibili API (signed request).")

    def search_videos(self, keyword: str, limit: int, order: str = "pubdate") -> list[dict[str, Any]]:
        params = {
            "search_type": "video",
            "keyword": keyword,
            "page": 1,
            "page_size": max(1, min(limit, 50)),
            "order": order,
        }
        data = self._signed_get(SEARCH_URL, params)
        results = data.get("result") or []
        return [item for item in results if isinstance(item, dict)]

    def space_videos(self, mid: str, limit: int) -> list[dict[str, Any]]:
        params = {
            "mid": mid,
            "ps": max(1, min(limit, 50)),
            "pn": 1,
            "order": "pubdate",
            "platform": "web",
            "web_location": "1550101",
        }
        data = self._signed_get(SPACE_URL, params)
        listing = data.get("list") or {}
        items = listing.get("vlist") or []
        return [item for item in items if isinstance(item, dict)]


class BilibiliSearchSource(Source):
    platform = "bilibili"

    def __init__(self, config: Config, source: SourceConfig, logger: logging.Logger) -> None:
        super().__init__(config, source, logger)
        self.client = BilibiliClient(
            config.cookie_for("bilibili"),
            logger,
            delay=config.discovery.request_delay_seconds,
        )

    def search(self, keywords: list[str], limit: int) -> list[Candidate]:
        per_keyword = max(1, min(limit, self.source.max_results))
        threshold_views = max(self.source.min_views, self.discovery.min_views)
        cutoff: datetime | None = None
        if self.discovery.max_age_days > 0:
            cutoff = datetime.now(timezone.utc) - timedelta(days=self.discovery.max_age_days)

        found: dict[str, Candidate] = {}
        for keyword in keywords:
            try:
                items = self.client.search_videos(keyword, per_keyword, order=self.source.order)
            except DiscoveryError as exc:
                self.log.error("Bilibili search '%s' that bai: %s", keyword, exc)
                continue
            for item in items:
                candidate = self._to_candidate(item)
                if candidate is None:
                    continue
                if candidate.views < threshold_views:
                    continue
                if cutoff is not None and to_int(candidate.raw.get("published_ts")):
                    published = datetime.fromtimestamp(
                        to_int(candidate.raw.get("published_ts")), tz=timezone.utc
                    )
                    if published < cutoff:
                        continue
                found.setdefault(candidate.video_id, candidate)
        result = sorted(found.values(), key=lambda c: c.views, reverse=True)
        self.log.info("Bilibili: tim thay %s video moi (truoc khi doi chieu DB).", len(result))
        return result[:limit]

    def _to_candidate(self, item: dict[str, Any]) -> Candidate | None:
        bvid = str(item.get("bvid") or "").strip()
        if not bvid:
            return None
        published_ts = item.get("pubdate")
        return Candidate(
            platform="bilibili",
            video_id=bvid,
            url=f"https://www.bilibili.com/video/{bvid}",
            title=strip_html(item.get("title")),
            author=strip_html(item.get("author")),
            author_id=str(item.get("mid") or ""),
            views=to_int(item.get("play")),
            duration=parse_duration(item.get("duration")),
            published_at=(
                datetime.fromtimestamp(to_int(published_ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                if to_int(published_ts)
                else None
            ),
            raw={
                "bvid": bvid,
                "description": strip_html(item.get("description")),
                "published_ts": published_ts,
                "pic": item.get("pic"),
                "keyword": item.get("keyword"),
            },
        )


def bilibili_space_candidates(
    config: Config,
    mid: str,
    limit: int,
    logger: logging.Logger,
) -> list[Candidate]:
    client = BilibiliClient(
        config.cookie_for("bilibili"),
        logger,
        delay=config.discovery.request_delay_seconds,
    )
    items = client.space_videos(mid, limit)
    results: list[Candidate] = []
    for item in items:
        bvid = str(item.get("bvid") or "").strip()
        if not bvid:
            continue
        results.append(
            Candidate(
                platform="bilibili",
                video_id=bvid,
                url=f"https://www.bilibili.com/video/{bvid}",
                title=strip_html(item.get("title")),
                author=strip_html(item.get("author")),
                author_id=str(item.get("mid") or mid),
                views=to_int(item.get("play")),
                duration=parse_duration(item.get("length")),
                published_at=(
                    datetime.fromtimestamp(to_int(item.get("created")), tz=timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                    if to_int(item.get("created"))
                    else None
                ),
                raw={"bvid": bvid, "description": strip_html(item.get("description"))},
            )
        )
    return results


_SPACE_RE = re.compile(r"space\.bilibili\.com/(\d+)")


def bilibili_space_mid(url: str) -> str | None:
    match = _SPACE_RE.search(url)
    return match.group(1) if match else None
