"""Google Forms quiz for released lecture material (Module 3).

- LocalFormsClient: writes the quiz as JSON into the local Drive stand-in (dev and tests).
- GoogleFormsClient: a Google Form (quiz mode, one multiple-choice item per question, the
  correct answer as the answer key) moved into the Shared Drive folder. Same service account
  as Drive; no live test in CI. Re-release creates a new form (Forms cannot be overwritten
  in place); the old one stays in the folder.
Only approved, released content reaches a form; it never carries exam data.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Protocol

from pydantic import BaseModel
from viit_core.config import Settings

from viit_worker.delivery.drive import DriveClient, DriveFile, LocalDriveClient


class FormQuestion(BaseModel):
    question: str
    options: list[str]
    answer_index: int
    explanation: str = ""


class FormsClient(Protocol):
    async def create_quiz(
        self, folder_id: str, title: str, questions: list[FormQuestion]
    ) -> DriveFile: ...


class LocalFormsClient:
    def __init__(self, drive: LocalDriveClient) -> None:
        self._drive = drive

    async def create_quiz(
        self, folder_id: str, title: str, questions: list[FormQuestion]
    ) -> DriveFile:
        body = {"title": title, "quiz": True, "questions": [q.model_dump() for q in questions]}
        data = json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
        return await self._drive.upload(
            folder_id, f"{title}.form.json", data, "application/json", None
        )


class GoogleFormsClient:
    FORM_MIME = "application/vnd.google-apps.form"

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
                    "https://www.googleapis.com/auth/forms.body",
                ],
            )
            self._apis = (
                build("drive", "v3", credentials=creds, cache_discovery=False),
                build("forms", "v1", credentials=creds, cache_discovery=False),
            )
        return self._apis

    def _create_sync(self, folder_id: str, title: str, questions: list[FormQuestion]) -> DriveFile:
        drive, forms = self._services()
        form = forms.forms().create(body={"info": {"title": title}}).execute()
        form_id = form["formId"]
        requests: list[dict[str, Any]] = [
            {
                "updateSettings": {
                    "settings": {"quizSettings": {"isQuiz": True}},
                    "updateMask": "quizSettings.isQuiz",
                }
            }
        ]
        for n, q in enumerate(questions):
            requests.append(
                {
                    "createItem": {
                        "location": {"index": n},
                        "item": {
                            "title": q.question,
                            "questionItem": {
                                "question": {
                                    "required": True,
                                    "choiceQuestion": {
                                        "type": "RADIO",
                                        "options": [{"value": o} for o in q.options],
                                    },
                                    "grading": {
                                        "pointValue": 1,
                                        "correctAnswers": {
                                            "answers": [{"value": q.options[q.answer_index]}]
                                        },
                                        "generalFeedback": {"text": q.explanation},
                                    },
                                }
                            },
                        },
                    }
                }
            )
        forms.forms().batchUpdate(formId=form_id, body={"requests": requests}).execute()
        current = (
            drive.files().get(fileId=form_id, fields="parents", supportsAllDrives=True).execute()
        )
        drive.files().update(
            fileId=form_id,
            addParents=folder_id,
            removeParents=",".join(current.get("parents", [])),
            supportsAllDrives=True,
        ).execute()
        return DriveFile(form_id, form.get("responderUri", ""))

    async def create_quiz(
        self, folder_id: str, title: str, questions: list[FormQuestion]
    ) -> DriveFile:
        return await asyncio.to_thread(self._create_sync, folder_id, title, questions)


def build_forms_client(settings: Settings, drive: DriveClient) -> FormsClient:
    if settings.drive_backend == "google":
        return GoogleFormsClient(settings.google_service_account_file)
    if not isinstance(drive, LocalDriveClient):  # pragma: no cover
        raise ValueError("local Forms needs the local Drive")
    return LocalFormsClient(drive)
