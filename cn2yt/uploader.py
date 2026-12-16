from __future__ import annotations

import hashlib
import json
import logging
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config
from .errors import UploadError
from .models import Localization, UploadResult

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]


def _http_reason(exc: Any) -> str:
    try:
        content = json.loads(exc.content.decode("utf-8"))
        errors = content.get("error", {}).get("errors") or []
        if errors:
            return str(errors[0].get("reason") or "")
    except Exception:
        pass
    return ""


class YouTubeUploader:
    def __init__(self, config: Config, logger: logging.Logger, dry_run: bool | None = None) -> None:
        self.config = config
        self.cfg = config.youtube
        self.log = logger.getChild("uploader")
        self.dry_run = self.cfg.dry_run if dry_run is None else dry_run
        self._credentials = None
        self._service = None

    # ------------------------------------------------------------------ auth

    def _load_credentials(self, interactive: bool = False):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow

        token_file = self.cfg.token_file
        if token_file and token_file.is_file():
            creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
            if creds.valid:
                return creds
            if creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                    self._save_token(creds)
                    return creds
                except Exception as exc:
                    self.log.warning("Refresh token that bai: %s", exc)

        if not interactive:
            raise UploadError(
                "Chua co token YouTube hop le. Chay: python -m cn2yt auth "
                "(can secrets/client_secret.json tu Google Cloud Console).",
                retryable=False,
            )

        secret_file = self.cfg.client_secret_file
        if secret_file is None or not secret_file.is_file():
            raise UploadError(
                f"Khong tim thay client secret tai {secret_file}. Tai OAuth Desktop App JSON tu "
                "Google Cloud Console va dat dung duong dan youtube.client_secret_file.",
                retryable=False,
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(secret_file), SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent")
        self._save_token(creds)
        return creds

    def _save_token(self, creds: Any) -> None:
        token_file = self.cfg.token_file
        if token_file is None:
            return
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(creds.to_json(), encoding="utf-8")
        try:
            token_file.chmod(0o600)
        except OSError:
            pass

    def authenticate(self) -> None:
        self._credentials = self._load_credentials(interactive=True)
        self.log.info("Da xac thuc YouTube OAuth. Token: %s", self.cfg.token_file)

    def _get_service(self):
        if self._service is not None:
            return self._service
        from googleapiclient.discovery import build

        if self._credentials is None:
            self._credentials = self._load_credentials(interactive=False)
        self._service = build("youtube", "v3", credentials=self._credentials, cache_discovery=False)
        return self._service

    # ---------------------------------------------------------------- upload

    def upload(
        self,
        localization: Localization,
        video_path: Path,
        thumbnail_path: Path | None = None,
        source: dict[str, Any] | None = None,
        subtitles: dict[str, Any] | None = None,
        dubbing: dict[str, Any] | None = None,
    ) -> UploadResult:
        body = self._build_body(localization)
        manifest = {
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": source or {},
            "translation": self._translation_dict(localization),
            "subtitles": subtitles or {},
            "dubbing": dubbing or {},
            "video_path": str(video_path),
            "video_size": video_path.stat().st_size if video_path.is_file() else 0,
            "thumbnail": str(thumbnail_path) if thumbnail_path else None,
            "request_body": body,
            "dry_run": self.dry_run,
        }
        manifest_path = self._write_manifest(manifest, localization.title)

        if self.dry_run:
            video_id = "dryrun-" + hashlib.md5(
                f"{localization.title}|{video_path}".encode("utf-8")
            ).hexdigest()[:12]
            manifest["result"] = {"video_id": video_id, "dry_run": True}
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            self.log.info("[DRY-RUN] Khong goi YouTube API. Manifest: %s", manifest_path)
            self.log.info("[DRY-RUN] Title: %s", localization.title)
            return UploadResult(video_id=video_id, url="", dry_run=True)

        service = self._get_service()
        response = self._insert_resumable(service, body, video_path)
        video_id = str(response.get("id") or "")
        if not video_id:
            raise UploadError("YouTube khong tra ve video id.", retryable=False)
        url = f"https://youtu.be/{video_id}"
        self.log.info("Da dang YouTube: %s", url)

        if self.cfg.upload_thumbnail and thumbnail_path and thumbnail_path.is_file():
            self._set_thumbnail(service, video_id, thumbnail_path)

        manifest["result"] = {"video_id": video_id, "url": url, "dry_run": False}
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return UploadResult(video_id=video_id, url=url, dry_run=False)

    def write_block_manifest(
        self,
        source: dict[str, Any],
        status: str,
        reason: str,
        metadata: dict[str, Any] | None = None,
    ) -> Path:
        manifest = {
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "dry_run": self.dry_run,
            "blocked": True,
            "status": status,
            "block_reason": reason,
            "source": source,
            "metadata": metadata or {},
        }
        title = str(source.get("video_id") or source.get("url") or "blocked")
        path = self._write_manifest(manifest, f"blocked-{title}")
        self.log.warning("[BLOCKED] Manifest: %s (status=%s)", path, status)
        return path

    @staticmethod
    def _translation_dict(localization: Localization) -> dict[str, Any]:
        return {
            "provider_used": localization.translation_provider or "none",
            "status": localization.translation_status or "fallback_original",
            "target_language": localization.translation_target_language or localization.language,
            "warnings": localization.translation_warnings,
        }

    def _build_body(self, localization: Localization) -> dict[str, Any]:
        snippet: dict[str, Any] = {
            "title": localization.title,
            "description": localization.description,
            "tags": localization.tags,
            "categoryId": self.cfg.category_id,
            "defaultLanguage": self.cfg.default_language,
        }
        if self.cfg.default_audio_language:
            snippet["defaultAudioLanguage"] = self.cfg.default_audio_language
        status: dict[str, Any] = {
            "privacyStatus": self.cfg.privacy_status,
            "selfDeclaredMadeForKids": self.cfg.made_for_kids,
        }
        return {"snippet": snippet, "status": status}

    def _insert_resumable(self, service: Any, body: dict[str, Any], video_path: Path) -> dict[str, Any]:
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        if not video_path.is_file():
            raise UploadError(f"Khong thay file video de dang: {video_path}", retryable=False)

        media = MediaFileUpload(
            str(video_path),
            mimetype="video/*",
            chunksize=8 * 1024 * 1024,
            resumable=True,
        )
        request = service.videos().insert(part="snippet,status", body=body, media_body=media)
        response: dict[str, Any] | None = None
        attempts = 0
        self.log.info(
            "Bat dau upload (%.1f MB, privacy=%s)...",
            video_path.stat().st_size / 1024 / 1024,
            self.cfg.privacy_status,
        )
        while response is None:
            try:
                progress, response = request.next_chunk()
                if progress is not None:
                    self.log.info("Upload tien do: %d%%", int(progress.progress() * 100))
                elif response is None:
                    raise UploadError("YouTube khong tra ve ket qua upload.", retryable=True)
                attempts = 0
            except HttpError as exc:
                reason = _http_reason(exc)
                attempts += 1
                retryable = reason not in ("quotaExceeded", "dailyLimitExceeded", "forbidden") and attempts <= self.cfg.retries
                self.log.warning("Upload loi HTTP %s (reason=%s, lan %s)", exc.resp.status, reason, attempts)
                if not retryable:
                    raise UploadError(
                        f"YouTube upload that bai: HTTP {exc.resp.status} reason={reason}",
                        retryable=reason not in ("quotaExceeded", "dailyLimitExceeded", "forbidden"),
                    ) from exc
                time.sleep(min(60, 2**attempts))
            except (socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
                attempts += 1
                self.log.warning("Upload loi mang (lan %s): %s", attempts, exc)
                if attempts > self.cfg.retries:
                    raise UploadError(f"Upload loi mang lien tiep: {exc}", retryable=True) from exc
                time.sleep(min(60, 2**attempts))
        return response

    def _set_thumbnail(self, service: Any, video_id: str, thumbnail_path: Path) -> None:
        from googleapiclient.http import MediaFileUpload

        try:
            if thumbnail_path.stat().st_size > 2 * 1024 * 1024:
                self.log.warning("Thumbnail > 2MB, bo qua: %s", thumbnail_path)
                return
            mimetype = "image/png" if thumbnail_path.suffix.lower() == ".png" else "image/jpeg"
            service.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(str(thumbnail_path), mimetype=mimetype),
            ).execute()
            self.log.info("Da dat thumbnail cho %s", video_id)
        except Exception as exc:
            self.log.warning("Khong dat duoc thumbnail: %s", exc)

    def _write_manifest(self, manifest: dict[str, Any], title: str) -> Path:
        manifest_dir = self.config.state.db_path.parent / "upload_manifests"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        digest = hashlib.md5(title.encode("utf-8")).hexdigest()[:8]
        path = manifest_dir / f"{stamp}-{digest}.json"
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
