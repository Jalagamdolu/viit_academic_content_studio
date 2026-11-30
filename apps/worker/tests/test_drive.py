"""Drive delivery: folder layout from config, folder creation, same file on re-upload."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from viit_core.config import Settings
from viit_worker.delivery.drive import (
    GoogleDriveClient,
    LocalDriveClient,
    build_drive_client,
    clean_part,
    folder_parts,
)

LAYOUT = "{department}/{course_code} – {course_title}/{academic_year}/Section {section}"
FIELDS = {
    "department": "CSE",
    "course_code": "CS201",
    "course_title": "Data Structures: Basics",
    "academic_year": "2026-27",
    "semester": "3",
    "section": "A",
}


def test_folder_parts_follow_the_layout_and_are_safe() -> None:
    assert folder_parts(LAYOUT, FIELDS) == [
        "CSE",
        "CS201 – Data Structures- Basics",
        "2026-27",
        "Section A",
    ]
    assert clean_part("../etc/passwd") == "-etc-passwd"
    assert clean_part("   ") == "untitled"


def test_local_drive_creates_folders_and_updates_the_same_file(tmp_path: Path) -> None:
    drive = LocalDriveClient(tmp_path)

    async def go() -> None:
        folder = await drive.ensure_folder(folder_parts(LAYOUT, FIELDS))
        assert (tmp_path / folder).is_dir()
        assert await drive.ensure_folder(folder_parts(LAYOUT, FIELDS)) == folder  # no duplicate
        first = await drive.upload(folder, "CS201 Lesson plan.pdf", b"v1", "application/pdf", None)
        again = await drive.upload(
            folder, "CS201 Lesson plan.pdf", b"v2", "application/pdf", first.id
        )
        assert again.id == first.id
        assert (tmp_path / folder / "CS201 Lesson plan.pdf").read_bytes() == b"v2"
        revisions = list((tmp_path / ".revisions" / first.id).iterdir())
        assert [r.read_bytes() for r in revisions] == [b"v1"]
        other = await drive.upload(folder, "CS201 Course file.pdf", b"x", "application/pdf", None)
        assert other.id != first.id

    asyncio.run(go())


def test_backend_from_config(tmp_path: Path) -> None:
    assert isinstance(
        build_drive_client(Settings(drive_backend="local", drive_local_root=str(tmp_path))),
        LocalDriveClient,
    )
    with pytest.raises(ValueError, match="required"):
        build_drive_client(Settings(drive_backend="google"))
    assert isinstance(
        build_drive_client(
            Settings(
                drive_backend="google",
                google_service_account_file="sa.json",
                google_drive_shared_drive_id="0AAAA",
            )
        ),
        GoogleDriveClient,
    )
    with pytest.raises(ValueError, match="unknown"):
        build_drive_client(Settings(drive_backend="ftp"))
