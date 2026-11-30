"""Google Sheets export of released resource lists (Module 4).

- LocalSheetsClient: writes a CSV into the local Drive stand-in (dev and tests).
- GoogleSheetsClient: a Google Sheet in the Shared Drive folder via the service account
  (Drive API creates/updates the file; Sheets API writes the values). No live test in CI.
Re-release updates the same file. Shows only our own data: confirmed titles and URLs.
"""

from __future__ import annotations

import asyncio
import csv
import io
from typing import Any, Protocol

from viit_core.config import Settings

from viit_worker.delivery.drive import DriveClient, DriveFile, LocalDriveClient

SHEET_COLUMNS = (
    "Unit",
    "Type",
    "Title",
    "Source",
    "URL",
    "Duration",
    "COs",
    "Added by",
    "Link status",
    "Checked at",
)


class SheetsClient(Protocol):
    async def write(
        self, folder_id: str, name: str, rows: list[list[str]], existing_id: str | None
    ) -> DriveFile: ...


def to_csv(rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(SHEET_COLUMNS)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


class LocalSheetsClient:
    def __init__(self, drive: LocalDriveClient) -> None:
        self._drive = drive

    async def write(
        self, folder_id: str, name: str, rows: list[list[str]], existing_id: str | None
    ) -> DriveFile:
        return await self._drive.upload(
            folder_id, f"{name}.csv", to_csv(rows), "text/csv", existing_id
        )


class GoogleSheetsClient:
    """Service account on the Shared Drive (same credentials as GoogleDriveClient)."""

    SHEET_MIME = "application/vnd.google-apps.spreadsheet"

    def __init__(self, service_account_file: str) -> None:
        self._file = service_account_file
        self._apis: tuple[Any, Any] | None = None

    def _services(self) -> tuple[Any, Any]:
        if self._apis is None:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build

            creds = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
                self._file,
                scopes=[
                    "https://www.googleapis.com/auth/drive",
                    "https://www.googleapis.com/auth/spreadsheets",
                ],
            )
            self._apis = (
                build("drive", "v3", credentials=creds, cache_discovery=False),
                build("sheets", "v4", credentials=creds, cache_discovery=False),
            )
        return self._apis

    def _write_sync(
        self, folder_id: str, name: str, rows: list[list[str]], existing_id: str | None
    ) -> DriveFile:
        drive, sheets = self._services()
        if existing_id:
            file_id = existing_id
            drive.files().update(
                fileId=file_id, body={"name": name}, supportsAllDrives=True
            ).execute()
            sheets.spreadsheets().values().clear(spreadsheetId=file_id, range="A:Z").execute()
        else:
            created = (
                drive.files()
                .create(
                    body={"name": name, "mimeType": self.SHEET_MIME, "parents": [folder_id]},
                    supportsAllDrives=True,
                    fields="id",
                )
                .execute()
            )
            file_id = created["id"]
        sheets.spreadsheets().values().update(
            spreadsheetId=file_id,
            range="A1",
            valueInputOption="RAW",  # never evaluate formulas from data
            body={"values": [list(SHEET_COLUMNS), *rows]},
        ).execute()
        meta = (
            drive.files()
            .get(fileId=file_id, fields="webViewLink", supportsAllDrives=True)
            .execute()
        )
        return DriveFile(file_id, meta.get("webViewLink", ""))

    async def write(
        self, folder_id: str, name: str, rows: list[list[str]], existing_id: str | None
    ) -> DriveFile:
        return await asyncio.to_thread(self._write_sync, folder_id, name, rows, existing_id)


def build_sheets_client(settings: Settings, drive: DriveClient) -> SheetsClient:
    if settings.drive_backend == "google":
        return GoogleSheetsClient(settings.google_service_account_file)
    if not isinstance(drive, LocalDriveClient):  # pragma: no cover
        raise ValueError("local Sheets needs the local Drive")
    return LocalSheetsClient(drive)
