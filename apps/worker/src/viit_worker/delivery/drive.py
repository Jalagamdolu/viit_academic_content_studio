"""Google Drive delivery of released documents (rule 2: only after release).

Two implementations of one small interface:
- LocalDriveClient: a folder on disk (dev and tests). Same folder layout, same idempotency.
- GoogleDriveClient: Drive API v3 with a service account that is a member of a Shared
  Drive (no domain-wide delegation; the service account owns nothing outside it).

Idempotency: the caller stores the Drive file id; on re-release it passes that id and the
same file gets a new revision instead of a second file.
Question papers never come here (rule 5).
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from viit_core.config import Settings

FOLDER_MIME = "application/vnd.google-apps.folder"
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


@dataclass(frozen=True)
class DriveFile:
    id: str
    web_link: str


class DriveClient(Protocol):
    async def ensure_folder(self, parts: list[str]) -> str:
        """Create the folder path under the root if missing; return its id."""
        ...

    async def upload(
        self, folder_id: str, name: str, data: bytes, mime: str, existing_id: str | None
    ) -> DriveFile:
        """Upload a new file, or a new revision of `existing_id` (same file id)."""
        ...


def clean_part(part: str) -> str:
    """A folder/file name safe for Drive and every OS (no slashes, no control chars)."""
    cleaned = _UNSAFE.sub("-", part).strip().strip(".")
    return cleaned[:120] or "untitled"


def folder_parts(layout: str, fields: dict[str, str]) -> list[str]:
    """'{department}/{course_code} - {course_title}/...' -> ['CSE', 'CS201 - ...', ...]."""
    return [clean_part(p.format(**fields)) for p in layout.split("/") if p.strip()]


# ---------------------------------------------------------------- local folder (dev/tests)
class LocalDriveClient:
    """Folders are directories under `root`; ids are kept in root/.drive-index.json."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self._index_path = self.root / ".drive-index.json"

    def _index(self) -> dict[str, str]:
        if self._index_path.is_file():
            data: dict[str, str] = json.loads(self._index_path.read_text(encoding="utf-8"))
            return data
        return {}

    def _save_index(self, index: dict[str, str]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._index_path.write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")

    async def ensure_folder(self, parts: list[str]) -> str:
        path = self.root.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return "/".join(parts)

    async def upload(
        self, folder_id: str, name: str, data: bytes, mime: str, existing_id: str | None
    ) -> DriveFile:
        index = self._index()
        if existing_id and existing_id in index:
            target = self.root / index[existing_id]
            revisions = self.root / ".revisions" / existing_id
            revisions.mkdir(parents=True, exist_ok=True)
            if target.is_file():  # keep the previous revision, like Drive does
                n = len(list(revisions.iterdir())) + 1
                (revisions / f"{n}{target.suffix}").write_bytes(target.read_bytes())
            # same file id; the file moves if the folder layout changed
            new_target = self.root / folder_id / name
            if new_target != target and target.exists():
                target.unlink()
            new_target.write_bytes(data)
            index[existing_id] = f"{folder_id}/{name}"
            self._save_index(index)
            return DriveFile(existing_id, new_target.resolve().as_uri())
        file_id = f"local-{uuid.uuid4().hex}"
        target = self.root / folder_id / name
        target.write_bytes(data)
        index[file_id] = f"{folder_id}/{name}"
        self._save_index(index)
        return DriveFile(file_id, target.resolve().as_uri())


# ---------------------------------------------------------------- Google Drive (production)
class GoogleDriveClient:
    """Drive API v3 on a Shared Drive with a service account (google-api-python-client)."""

    def __init__(
        self, service_account_file: str, shared_drive_id: str, root_folder_id: str = ""
    ) -> None:
        if not service_account_file or not shared_drive_id:
            raise ValueError(
                "GOOGLE_SERVICE_ACCOUNT_FILE and GOOGLE_DRIVE_SHARED_DRIVE_ID are required"
            )
        self._file = service_account_file
        self._drive_id = shared_drive_id
        self._root = root_folder_id or shared_drive_id
        self._service: Any = None

    def _api(self) -> Any:
        if self._service is None:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build

            creds = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
                self._file, scopes=["https://www.googleapis.com/auth/drive"]
            )
            self._service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return self._service

    @staticmethod
    def _quote(value: str) -> str:
        return value.replace("\\", "\\\\").replace("'", "\\'")

    def _ensure_folder_sync(self, parts: list[str]) -> str:
        files = self._api().files()
        parent = self._root
        for part in parts:
            query = (
                f"name = '{self._quote(part)}' and '{parent}' in parents "
                f"and mimeType = '{FOLDER_MIME}' and trashed = false"
            )
            found = (
                files.list(
                    q=query,
                    corpora="drive",
                    driveId=self._drive_id,
                    includeItemsFromAllDrives=True,
                    supportsAllDrives=True,
                    fields="files(id)",
                    pageSize=1,
                )
                .execute()
                .get("files", [])
            )
            if found:
                parent = found[0]["id"]
                continue
            created = files.create(
                body={"name": part, "mimeType": FOLDER_MIME, "parents": [parent]},
                supportsAllDrives=True,
                fields="id",
            ).execute()
            parent = created["id"]
        return parent

    def _upload_sync(
        self, folder_id: str, name: str, data: bytes, mime: str, existing_id: str | None
    ) -> DriveFile:
        import io

        from googleapiclient.http import MediaIoBaseUpload

        files = self._api().files()
        media = MediaIoBaseUpload(io.BytesIO(data), mimetype=mime, resumable=False)
        fields = "id, webViewLink"
        if existing_id:
            result = files.update(
                fileId=existing_id,
                media_body=media,
                body={"name": name},
                supportsAllDrives=True,
                fields=fields,
            ).execute()
        else:
            result = files.create(
                body={"name": name, "parents": [folder_id]},
                media_body=media,
                supportsAllDrives=True,
                fields=fields,
            ).execute()
        return DriveFile(result["id"], result.get("webViewLink", ""))

    async def ensure_folder(self, parts: list[str]) -> str:
        return await asyncio.to_thread(self._ensure_folder_sync, parts)

    async def upload(
        self, folder_id: str, name: str, data: bytes, mime: str, existing_id: str | None
    ) -> DriveFile:
        return await asyncio.to_thread(self._upload_sync, folder_id, name, data, mime, existing_id)


def build_drive_client(settings: Settings) -> DriveClient:
    if settings.drive_backend == "google":
        return GoogleDriveClient(
            settings.google_service_account_file,
            settings.google_drive_shared_drive_id,
            settings.google_drive_root_folder_id,
        )
    if settings.drive_backend != "local":
        raise ValueError(f"unknown DRIVE_BACKEND {settings.drive_backend!r}")
    return LocalDriveClient(settings.drive_local_root)
