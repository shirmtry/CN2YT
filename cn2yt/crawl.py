from __future__ import annotations

import importlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import Config

PROVIDERS: dict[str, tuple[str, ...]] = {
    "douyin_solver": ("get_user_videos", "get_collection_videos", "crawl_user", "crawl_collection"),
    "avd": ("get_user_videos", "get_collection_videos"),
}


@dataclass
class CrawlResult:
    source: str
    kind: str
    input_url: str
    items: list[str] = field(default_factory=list)
    provider: str = ""
    warning: str = ""
    report_path: str = ""


def _extract_video_url(item: Any) -> str | None:
    if isinstance(item, str):
        text = item.strip()
        if not text:
            return None
        if text.startswith(("http://", "https://")):
            return text
        if text.isdigit():
            return f"https://www.douyin.com/video/{text}"
        return None
    if isinstance(item, dict):
        for key in ("url", "share_url", "webpage_url"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for key in ("aweme_id", "video_id", "id"):
            value = item.get(key)
            if value:
                return f"https://www.douyin.com/video/{value}"
    return None


def _normalize_result(result: Any) -> list[str]:
    if isinstance(result, dict):
        for key in ("items", "videos", "aweme_list", "video_list", "data"):
            if isinstance(result.get(key), list):
                result = result[key]
                break
        else:
            result = [result]
    if not isinstance(result, list):
        return []
    urls: list[str] = []
    seen: set[str] = set()
    for item in result:
        url = _extract_video_url(item)
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def _call_provider(function: Callable[..., Any], url: str) -> Any:
    try:
        return function(url)
    except TypeError:
        return function(url=url)


def crawl_douyin(kind: str, url: str) -> CrawlResult:
    result = CrawlResult(source="douyin", kind=kind, input_url=url)
    for module_name, callable_names in PROVIDERS.items():
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        except Exception as exc:
            result.warning = f"Khong import duoc {module_name}: {exc}"
            continue
        for name in callable_names:
            function = getattr(module, name, None)
            if not callable(function):
                continue
            try:
                raw = _call_provider(function, url)
            except Exception as exc:
                result.warning = f"{module_name}.{name} loi: {exc}"
                continue
            urls = _normalize_result(raw)
            if urls:
                result.items = urls
                result.provider = f"{module_name}.{name}"
                result.warning = ""
                return result
            result.warning = f"{module_name}.{name} khong tra ve video nao."
    if not result.warning:
        result.warning = (
            "Khong tim thay DouyinSolver/avd ho tro crawl user/collection. "
            "Pipeline KHONG tu scrape HTML; hay cai plugin/provider hoac dung --urls-file."
        )
    return result


def write_crawl_report(result: CrawlResult, config: Config) -> Path:
    directory = config.state.db_path.parent / "crawl"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = directory / f"{stamp}.json"
    counter = 1
    while path.exists():
        path = directory / f"{stamp}-{counter}.json"
        counter += 1
    payload = {
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": result.source,
        "kind": result.kind,
        "input_url": result.input_url,
        "provider": result.provider,
        "warning": result.warning,
        "count": len(result.items),
        "urls": result.items,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    result.report_path = str(path)
    return path
