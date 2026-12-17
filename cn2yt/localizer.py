from __future__ import annotations

from pathlib import Path

import json
import logging
import random
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import requests

from .config import Config, LocalizerConfig, TokenRouterConfig
from .errors import LocalizationError
from .models import Candidate, Localization
from .utils import strip_html, truncate

try:  # pragma: no cover - optional dependency
    from deep_translator import GoogleTranslator
except ImportError:  # pragma: no cover
    GoogleTranslator = None  # type: ignore[assignment]

_STOPWORDS = {
    "the", "and", "for", "you", "your", "with", "this", "that", "from", "have",
    "are", "was", "were", "will", "what", "when", "how", "why", "who", "not",
    "but", "all", "can", "our", "out", "get", "has", "had", "his", "her", "its",
    "they", "them", "then", "than", "into", "over", "just", "also", "more",
    "very", "about", "after", "before", "some", "such", "only", "other", "been",
    "va", "la", "cua", "cho", "voi", "nhu", "nhung", "duoc", "trong", "khi",
    "nay", "do", "thi", "mot", "cac", "nhieu", "rat", "hay", "de", "tu", "den",
    "và", "là", "của", "cho", "với", "như", "những", "được", "trong", "khi",
    "này", "đó", "thì", "một", "các", "nhiều", "rất", "hay", "để", "từ", "đến",
    "video", "shorts", "short", "official", "clip",
}
_HASHTAG_RE = re.compile(r"[^\w\u00C0-\u1EF9\u4e00-\u9fff]+", re.UNICODE)
_TOKEN_RE = re.compile(r"[0-9A-Za-z\u00C0-\u024F\u3400-\u4DBF\u4e00-\u9fff]+", re.UNICODE)
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_INVALID_TEXT_RE = re.compile(r"[<>\x00-\x08\x0b\x0c\x0e-\x1f]")


def sanitize_youtube_text(value: str) -> str:
    return _INVALID_TEXT_RE.sub("", value or "").strip()


@dataclass
class TranslationResult:
    title: str
    description: str
    provider: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class TextTranslation:
    text: str
    provider_used: str
    status: str
    target_language: str
    warnings: list[str] = field(default_factory=list)


class RateLimiter:
    def __init__(
        self,
        max_calls: int,
        period: float = 60.0,
        *,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        self.max_calls = max(1, int(max_calls))
        self.period = max(0.001, float(period))
        self._clock = clock
        self._sleep = sleep
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            while True:
                now = self._clock()
                cutoff = now - self.period
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()
                if len(self._timestamps) < self.max_calls:
                    self._timestamps.append(now)
                    return
                wait = self.period - (now - self._timestamps[0]) + 0.001
                self._sleep(max(0.001, wait))


class TokenRouterClient:
    def __init__(self, config: TokenRouterConfig, logger: logging.Logger) -> None:
        self.config = config
        self.log = logger.getChild("tokenrouter")
        self.limiter = RateLimiter(config.requests_per_minute)

    @property
    def api_key(self) -> str:
        return self.config.effective_api_key

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def redact(self, value: object) -> str:
        text = str(value or "")
        key = self.api_key
        if key:
            text = text.replace(key, "<redacted>")
        text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-]+", "Bearer <redacted>", text)
        text = re.sub(r"sk-[A-Za-z0-9._\-]{8,}", "<redacted>", text)
        return text[:800]

    def chat(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 2000,
        temperature: float | None = None,
    ) -> str:
        if not self.api_key:
            raise LocalizationError("Thieu TOKENROUTER_API_KEY (hoac localize.tokenrouter.api_key).")
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.config.temperature if temperature is None else temperature,
            "max_tokens": max_tokens,
        }
        attempts = self.config.max_retries + 1
        last_error = "TokenRouter request failed."
        for attempt in range(attempts):
            self.limiter.acquire()
            try:
                response = requests.post(
                    url,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    timeout=self.config.timeout_seconds,
                )
            except requests.RequestException as exc:
                last_error = f"TokenRouter network error: {self.redact(exc)}"
                if attempt + 1 >= attempts:
                    raise LocalizationError(last_error) from exc
                self._sleep_backoff(attempt)
                continue

            if response.status_code in (401, 402, 403):
                raise LocalizationError(
                    f"TokenRouter auth/payment error HTTP {response.status_code}: "
                    f"{self.redact(response.text)}"
                )
            if response.status_code == 429 or response.status_code >= 500:
                last_error = f"TokenRouter HTTP {response.status_code}: {self.redact(response.text)}"
                if attempt + 1 >= attempts:
                    raise LocalizationError(last_error)
                self.log.warning(
                    "TokenRouter HTTP %s, retry %s/%s",
                    response.status_code,
                    attempt + 1,
                    self.config.max_retries,
                )
                self._sleep_backoff(attempt)
                continue
            if response.status_code >= 400:
                raise LocalizationError(
                    f"TokenRouter HTTP {response.status_code}: {self.redact(response.text)}"
                )
            try:
                data = response.json()
                content_raw = data["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise LocalizationError("TokenRouter tra ve response khong hop le.") from exc
            if content_raw is None:
                raise LocalizationError("TokenRouter tra ve noi dung rong.")
            content = str(content_raw).strip()
            if not content:
                raise LocalizationError("TokenRouter tra ve noi dung rong.")
            return content
        raise LocalizationError(last_error)

    def _sleep_backoff(self, attempt: int) -> None:
        delay = min(60.0, 2.0 * (2**attempt))
        jitter = random.uniform(0, delay * 0.25)
        time.sleep(delay + jitter)

    def ping(self) -> str:
        return self.chat(
            "You are a health check. Reply with exactly: pong",
            "ping",
            max_tokens=128,
            temperature=0.0,
        )


def normalize_hashtag(value: str, max_length: int = 30) -> str | None:
    tag = str(value or "").strip().lstrip("#").strip()
    tag = _HASHTAG_RE.sub("", tag)
    if not tag:
        return None
    if tag.isdigit():
        return None
    return tag[:max_length]


def sanitize_hashtags(
    tags: list[str],
    *,
    count: int,
    blocklist: list[str],
    always_include: list[str] | None = None,
) -> list[str]:
    blocked = [item.lower().lstrip("#") for item in blocklist if item]
    result: list[str] = []
    seen: set[str] = set()

    def add(tag: str) -> None:
        normalized = normalize_hashtag(tag)
        if normalized is None:
            return
        lowered = normalized.lower()
        if lowered in seen:
            return
        if any(word and word in lowered for word in blocked):
            return
        seen.add(lowered)
        result.append(normalized)

    for tag in always_include or []:
        add(tag)
    for tag in tags:
        add(tag)
    return result[:count] if count > 0 else []


def extract_local_hashtags(text: str, limit: int = 20) -> list[str]:
    tokens = [token.lower() for token in _TOKEN_RE.findall(text or "")]
    counts: dict[str, int] = {}
    for token in tokens:
        if token in _STOPWORDS:
            continue
        if len(token) < 2 and not _CJK_RE.search(token):
            continue
        counts[token] = counts.get(token, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (item[1] * (1 + len(item[0]) / 12), item[0]), reverse=True)
    tags: list[str] = []
    for token, _ in ranked:
        if _CJK_RE.search(token):
            tags.append(token)
        else:
            tags.append(token[:1].upper() + token[1:])
        if len(tags) >= limit:
            break
    return tags


def _chunk_text(text: str, size: int = 4000) -> list[str]:
    if len(text) <= size:
        return [text]
    chunks: list[str] = []
    current = ""
    for piece in re.split(r"(?<=[.!?。！？\n])", text):
        if not piece:
            continue
        if len(current) + len(piece) > size and current:
            chunks.append(current)
            current = ""
        current += piece
    if current:
        chunks.append(current)
    return chunks or [text[:size]]


def _extract_json_payload(text: str) -> Any:
    stripped = text.strip()
    stripped = re.sub(r"^```(?:json)?|```$", "", stripped, flags=re.MULTILINE).strip()
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    for opener, closer in (("[", "]"), ("{", "}")):
        start = stripped.find(opener)
        end = stripped.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(stripped[start : end + 1])
            except ValueError:
                continue
    return None


class Localizer:
    def __init__(self, config: Config, logger: logging.Logger) -> None:
        self.config = config
        self.cfg: LocalizerConfig = config.localizer
        self.log = logger.getChild("localizer")
        self.tokenrouter = TokenRouterClient(self.cfg.tokenrouter, self.log)
        self._tokenrouter_cooldown_until = 0.0

    def localize(
        self,
        candidate: Candidate,
        info: dict[str, Any],
        license_label: str = "",
    ) -> Localization:
        source_title = strip_html(info.get("title") or candidate.title)
        source_description = strip_html(info.get("description") or "")
        author = strip_html(info.get("uploader") or candidate.author)
        source_url = str(info.get("webpage_url") or candidate.url)

        translated = self._translate_document(source_title, source_description)
        title = translated.title or source_title or f"Video {candidate.video_id}"

        suffix = self.cfg.title_suffix.strip()
        if suffix and suffix.lower() not in title.lower():
            title = f"{title} {suffix}"
        title = truncate(re.sub(r"\s+", " ", title).strip(), self.cfg.max_title_length, "")
        title = sanitize_youtube_text(title)

        hashtags = self._build_hashtags(title, translated.description, source_title, source_description)
        description = self._build_description(
            translated.description or source_description,
            source_url=source_url,
            author=author,
            license_label=license_label,
            hashtags=hashtags,
        )
        tags = self._limit_tags(self._build_tags(hashtags))
        provider = translated.provider or "none"
        status = "ok" if provider != "none" else "fallback_original"

        return Localization(
            title=title,
            description=description,
            tags=tags,
            hashtags=hashtags,
            language=self.cfg.target_language,
            translation_provider=provider,
            translation_status=status,
            translation_target_language=self.cfg.target_language,
            translation_warnings=list(translated.warnings),
        )

    def _limit_tags(self, tags: list[str]) -> list[str]:
        limited: list[str] = []
        seen: set[str] = set()
        for raw in tags:
            tag = str(raw or "").strip().lstrip("#")[: self.cfg.max_tag_chars]
            if not tag or tag.lower() in seen:
                continue
            seen.add(tag.lower())
            limited.append(tag)
            if len(limited) >= self.cfg.max_tags:
                break
        return limited

    # ---------------------------------------------------------------- translate

    def _provider_chain(self) -> list[str]:
        primary = (self.cfg.translator or "auto").lower()
        chain: list[str] = []
        if primary == "auto":
            if self.cfg.tokenrouter.available:
                chain.append("tokenrouter")
            if self.cfg.openai.available:
                chain.append("openai")
            chain.append("google")
        elif primary == "none":
            return ["none"]
        else:
            chain.append(primary)
        chain.extend(self.cfg.fallback_providers)
        result: list[str] = []
        for provider in chain:
            provider = provider.lower()
            if provider not in ("tokenrouter", "openai", "google", "none"):
                continue
            if provider not in result:
                result.append(provider)
        if "none" in result:
            result.remove("none")
        result.append("none")
        return result

    def _translate_document(self, title: str, description: str) -> TranslationResult:
        warnings: list[str] = []
        if not title and not description:
            return TranslationResult(title, description, "none", warnings)

        for provider in self._provider_chain():
            if provider == "none":
                break
            try:
                if provider == "tokenrouter":
                    result = self._translate_tokenrouter_document(title, description)
                elif provider == "openai":
                    result = self._translate_openai(title, description)
                elif provider == "google":
                    result = self._translate_google(title, description)
                else:
                    continue
                if result.title.strip() or result.description.strip():
                    result.warnings = [*warnings, *result.warnings]
                    self.log.info("Da dich bang %s -> %s", provider, self.cfg.target_language)
                    return result
            except Exception as exc:
                warning = f"{provider}: {self._redact_warning(exc)}"
                warnings.append(warning)
                self.log.warning("Dich bang %s that bai: %s", provider, warning)
        return TranslationResult(title, description, "none", warnings)

    def _translate_tokenrouter_document(self, title: str, description: str) -> TranslationResult:
        translated_title = self._tokenrouter_translate_text(title, self.cfg.target_language)
        pieces: list[str] = []
        for chunk in _chunk_text(description, self.cfg.tokenrouter.batch_char_limit):
            if chunk.strip():
                pieces.append(self._tokenrouter_translate_text(chunk, self.cfg.target_language))
        return TranslationResult(
            translated_title,
            "\n".join(pieces),
            "tokenrouter",
            [],
        )

    def _tokenrouter_translate_text(self, text: str, target_language: str) -> str:
        system = (
            f"You are a translator. Translate to {target_language}. Keep brand names; transliterate proper nouns into Latin script. "
            "Never leave Chinese characters in the translation. Return only the translation, no explanation."
        )
        return self.tokenrouter.chat(
            system,
            text,
            max_tokens=2000,
            temperature=self.cfg.tokenrouter.temperature,
        )

    def localize_text(
        self,
        text: str,
        target_language: str | None = None,
    ) -> TextTranslation:
        target = target_language or self.cfg.target_language
        original = text or ""
        warnings: list[str] = []
        if not original.strip():
            return TextTranslation(original, "none", "fallback_original", target, warnings)

        chain = self._provider_chain()
        if time.monotonic() < self._tokenrouter_cooldown_until:
            chain = [provider for provider in chain if provider != "tokenrouter"]
        for provider in chain:
            if provider == "none":
                break
            try:
                if provider == "tokenrouter":
                    translated = self._tokenrouter_translate_text(original, target)
                elif provider == "openai":
                    translated = self._openai_translate_text(original, target)
                elif provider == "google":
                    translated = self._google_translate_text(original, target)
                else:
                    continue
                if translated.strip():
                    return TextTranslation(translated.strip(), provider, "ok", target, warnings)
            except Exception as exc:
                warning = f"{provider}: {self._redact_warning(exc)}"
                warnings.append(warning)
                self.log.warning("Dich text bang %s that bai: %s", provider, warning)
        return TextTranslation(original, "none", "fallback_original", target, warnings)

    def translate_lines(
        self,
        lines: list[str],
        target_language: str | None = None,
        *,
        cache_dir: Path | None = None,
    ) -> list[TextTranslation]:
        target = target_language or self.cfg.target_language
        cache_path = Path(cache_dir) / "translation_cache.json" if cache_dir else None
        cache: dict[str, str] = {}
        if cache_path is not None and cache_path.is_file():
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cache = {str(k): str(v) for k, v in loaded.items() if isinstance(v, str)}
            except (OSError, ValueError):
                cache = {}
        results: list[TextTranslation | None] = [None] * len(lines)
        missing_indices: list[int] = []
        missing_lines: list[str] = []
        for idx, line in enumerate(lines):
            key = f"{target}\0{line}"
            if cache_path is not None and line.strip() and key in cache:
                results[idx] = TextTranslation(cache[key], "cache", "ok", target, [])
            else:
                missing_indices.append(idx)
                missing_lines.append(line)
        if not missing_lines:
            self.log.info("Dung translation cache: %s/%s cau.", len(lines), len(lines))
            return [item or TextTranslation("", "none", "ok", target, []) for item in results]

        batches = self._make_batches(missing_lines)
        total_batches = len(batches)
        cursor = 0

        def save_cache() -> None:
            if cache_path is None:
                return
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache_path.with_name(cache_path.name + ".tmp")
                tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(cache_path)
            except OSError as exc:
                self.log.warning("Khong ghi duoc translation cache: %s", exc)

        for batch_number, batch in enumerate(batches, start=1):
            if not batch:
                continue
            self.log.info(
                "Dich batch %s/%s: %s cau, %s ky tu...",
                batch_number,
                total_batches,
                len(batch),
                sum(len(str(x or "")) for x in batch),
            )
            batch_results: list[TextTranslation] = []
            try:
                translated = self._tokenrouter_translate_batch(batch, target)
                if len(translated) != len(batch):
                    raise LocalizationError("Batch delimiter count mismatch.")
                for source, text in zip(batch, translated):
                    batch_results.append(TextTranslation(text, "tokenrouter", "ok", target, []))
            except Exception as exc:
                warning = f"tokenrouter batch: {self._redact_warning(exc)}"
                self._tokenrouter_cooldown_until = time.monotonic() + 120.0
                self.log.warning(
                    "Batch dich that bai, fallback tung cau (tam bo qua tokenrouter): %s",
                    warning,
                )
                for line in batch:
                    item = self.localize_text(line, target)
                    item.warnings = [warning, *item.warnings]
                    batch_results.append(item)
            for source, item in zip(batch, batch_results):
                results[missing_indices[cursor]] = item
                cursor += 1
                if cache_path is not None and source.strip() and item.text.strip():
                    cache[f"{target}\0{source}"] = item.text.strip()
            save_cache()
            self.log.info(
                "Dich tien do: %s/%s batch (%s/%s cau)",
                batch_number,
                total_batches,
                cursor,
                len(missing_lines),
            )
        return [item or TextTranslation("", "none", "ok", target, []) for item in results]

    def _make_batches(self, lines: list[str]) -> list[list[str]]:
        batches: list[list[str]] = []
        current: list[str] = []
        current_chars = 0
        delimiter_chars = len("\n---\n")
        for line in lines:
            text = str(line or "")
            addition = len(text) + (delimiter_chars if current else 0)
            if current and (
                len(current) >= self.cfg.tokenrouter.batch_size
                or current_chars + addition > self.cfg.tokenrouter.batch_char_limit
            ):
                batches.append(current)
                current = []
                current_chars = 0
                addition = len(text)
            current.append(text)
            current_chars += addition
        if current:
            batches.append(current)
        return batches

    def _tokenrouter_translate_batch(self, lines: list[str], target_language: str) -> list[str]:
        delimiter = "\n---\n"
        system = (
            f"You are a translator. Translate to {target_language}. Keep brand names; transliterate proper names into Latin script. "
            "Never leave Chinese characters in the translation. "
            f"Translations are separated by the delimiter {delimiter!r}. Keep exactly the same number "
            "of segments and the delimiter. Return only the translated segments."
        )
        user = delimiter.join(lines)
        content = self.tokenrouter.chat(
            system,
            user,
            max_tokens=max(3000, min(8000, len(user) * 4)),
            temperature=self.cfg.tokenrouter.temperature,
        )
        parts = [part.strip() for part in content.split("\n---\n")]
        if len(parts) != len(lines):
            raise LocalizationError("Batch delimiter count mismatch.")
        return parts

    def _google_gtx_translate(self, text: str, target_language: str) -> str:
        response = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={
                "client": "gtx",
                "sl": "auto",
                "tl": target_language,
                "dt": "t",
                "q": text,
            },
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        chunks = payload[0] if payload and isinstance(payload, list) else []
        translated = "".join(
            str(chunk[0]) for chunk in chunks if isinstance(chunk, list) and chunk
        ).strip()
        if not translated:
            raise LocalizationError("Google gtx tra ve noi dung rong.")
        return translated

    def _google_translate_text(self, text: str, target_language: str) -> str:
        try:
            return self._google_gtx_translate(text, target_language)
        except Exception as exc:
            last_error: Exception | None = exc
            self.log.warning("Google gtx loi: %s", exc)
        if GoogleTranslator is not None:
            translator = GoogleTranslator(source="auto", target=target_language)
            for attempt in range(1, 4):
                try:
                    translated = translator.translate(text) or ""
                    if translated.strip():
                        return translated
                except Exception as exc:
                    last_error = exc
                    self.log.warning("Google Translate loi (lan %s/3): %s", attempt, exc)
                    time.sleep(2 * attempt)
        raise LocalizationError(str(last_error))

    def _openai_translate_text(self, text: str, target_language: str) -> str:
        system = (
            f"You are a translator. Translate to {target_language}. Keep brand names; transliterate proper nouns into Latin script. "
            "Never leave Chinese characters in the translation. Return only the translation, no explanation."
        )
        return self._chat(system, text, temperature=0.3)

    def _redact_warning(self, value: object) -> str:
        text = self.tokenrouter.redact(value)
        openai_key = self.cfg.openai.api_key
        if openai_key:
            text = text.replace(openai_key, "<redacted>")
        return text

    def _translate_google(self, title: str, description: str) -> TranslationResult:
        if GoogleTranslator is None:
            raise LocalizationError("deep-translator chua duoc cai dat.")
        translator = GoogleTranslator(source="auto", target=self.cfg.target_language)

        def translate(text: str) -> str:
            last_error: Exception | None = None
            for attempt in range(1, 4):
                try:
                    return translator.translate(text) or text
                except Exception as exc:
                    last_error = exc
                    self.log.warning("Google Translate loi (lan %s/3): %s", attempt, exc)
                    time.sleep(2 * attempt)
            raise LocalizationError(str(last_error))

        translated_title = translate(title)
        pieces: list[str] = []
        for chunk in _chunk_text(description, 4000):
            if chunk.strip():
                pieces.append(translate(chunk))
        return TranslationResult(translated_title, "\n".join(pieces), "google")

    def _translate_openai(self, title: str, description: str) -> TranslationResult:
        if not self.cfg.openai.available:
            raise LocalizationError("Thieu OPENAI_API_KEY.")
        system = (
            "You are a professional translator for YouTube content. Translate the given video title "
            f"and description into {self.cfg.target_language}. Preserve names, brands, technical terms, "
            "emojis and line breaks. Do not add commentary. Return ONLY a JSON object with keys "
            '"title" and "description".'
        )
        user = json.dumps({"title": title, "description": description[:6000]}, ensure_ascii=False)
        content = self._chat(system, user)
        payload = _extract_json_payload(content)
        if not isinstance(payload, dict):
            raise LocalizationError("OpenAI khong tra ve JSON hop le cho ban dich.")
        return TranslationResult(
            str(payload.get("title") or "").strip(),
            str(payload.get("description") or "").strip(),
            "openai",
        )

    def _chat(self, system: str, user: str, temperature: float = 0.2) -> str:
        url = self.cfg.openai.base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": self.cfg.openai.model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        response = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {self.cfg.openai.api_key}",
                "Content-Type": "application/json",
            },
            timeout=self.cfg.openai.timeout_seconds,
        )
        if response.status_code >= 400:
            raise LocalizationError(f"OpenAI HTTP {response.status_code}: {response.text[:300]}")
        data = response.json()
        try:
            return str(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise LocalizationError("Phan hoi OpenAI khong dung dinh dang.") from exc

    # ---------------------------------------------------------------- hashtags

    def _build_hashtags(
        self,
        translated_title: str,
        translated_description: str,
        source_title: str,
        source_description: str,
    ) -> list[str]:
        cfg = self.cfg.hashtags
        if cfg.mode == "none" or cfg.count <= 0:
            return []
        text = f"{translated_title}\n{translated_description}"
        local_tags = extract_local_hashtags(text, max(cfg.count * 2, 10))

        llm_tags: list[str] = []
        if cfg.mode in ("llm", "hybrid") and self.cfg.openai.available:
            try:
                llm_tags = self._llm_hashtags(translated_title, translated_description, cfg.count)
            except Exception as exc:
                self.log.warning("Sinh hashtag bang LLM that bai, dung local: %s", exc)

        if cfg.mode == "llm":
            combined = llm_tags or local_tags
        elif cfg.mode == "hybrid":
            combined = [*llm_tags, *local_tags]
        else:
            combined = local_tags

        tags = sanitize_hashtags(
            combined,
            count=cfg.count,
            blocklist=cfg.blocklist,
            always_include=cfg.always_include,
        )
        if not tags:
            tags = sanitize_hashtags(
                extract_local_hashtags(source_title + " " + source_description, cfg.count * 2),
                count=cfg.count,
                blocklist=cfg.blocklist,
                always_include=cfg.always_include,
            )
        return tags

    def _llm_hashtags(self, title: str, description: str, count: int) -> list[str]:
        system = (
            "You create YouTube hashtags. Return ONLY a JSON array of strings, no # prefix, "
            f"each tag 1-3 words, in language code {self.cfg.target_language}."
        )
        user = (
            f"Create {count} relevant, non-spammy hashtags for this video.\n"
            f"Title: {title}\nDescription: {description[:2500]}"
        )
        content = self._chat(system, user, temperature=0.4)
        payload = _extract_json_payload(content)
        if isinstance(payload, dict):
            payload = payload.get("hashtags") or payload.get("tags")
        if not isinstance(payload, list):
            raise LocalizationError("LLM khong tra ve mang hashtag.")
        return [str(item) for item in payload if isinstance(item, (str, int))]

    # -------------------------------------------------------------- description

    def _build_description(
        self,
        description: str,
        *,
        source_url: str,
        author: str,
        license_label: str,
        hashtags: list[str],
    ) -> str:
        hashtag_line = " ".join(f"#{tag}" for tag in hashtags)
        license_note = f"Giay phep nguon: {license_label}" if license_label else ""
        credit = ""
        if self.cfg.include_source_credit:
            credit = f"Nguon goc: {source_url}\nTac gia: {author or 'Khong ro'}"

        template = self.cfg.description_template.strip()
        if template:
            try:
                body = template.format(
                    description=description,
                    source_url=source_url,
                    author=author or "Khong ro",
                    license_note=license_note,
                    hashtags=hashtag_line,
                    credit=credit,
                )
            except (KeyError, ValueError) as exc:
                self.log.warning("description_template loi (%s); dung mac dinh.", exc)
                body = ""
        else:
            body = ""

        if not body.strip():
            sections = [description.strip()]
            footer = "\n".join(part for part in (credit, license_note) if part)
            if footer:
                sections.append("---\n" + footer)
            if hashtag_line:
                sections.append(hashtag_line)
            body = "\n\n".join(section for section in sections if section)

        body = body.strip()
        if hashtag_line and hashtag_line not in body:
            body = f"{body}\n\n{hashtag_line}".strip()
        return truncate(sanitize_youtube_text(body), self.cfg.max_description_length, "")

    @staticmethod
    def _build_tags(hashtags: list[str]) -> list[str]:
        tags: list[str] = []
        total = 0
        for tag in hashtags:
            if len(tags) >= 30:
                break
            if total + len(tag) + 1 > 450:
                break
            tags.append(tag)
            total += len(tag) + 1
        return tags
