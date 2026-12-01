"""Drive deliveries: versioned names, never an overwrite, older releases move to Superseded/."""

from __future__ import annotations

import asyncio
from pathlib import Path

from viit_worker.delivery.drive import SUPERSEDED, LocalDriveClient
from viit_worker.outputs import drive_name


def test_names_say_what_and_which_version() -> None:
    assert drive_name("TST101", "lesson_plan", 2, None) == "TST101 Lesson plan v2"
    assert drive_name("TST101", "course_file", 1, None) == "TST101 Course file v1"
    assert (
        drive_name("TST101", "lecture_material", 1, "Stacks") == "TST101 Lecture notes - Stacks v1"
    )
    assert drive_name("TST101", "quiz", 3, "Hashing") == "TST101 Lecture notes - Hashing quiz v3"
    assert drive_name("TST101", "resource_list", 2, None) == "TST101 Resources v2"
    assert "/" not in drive_name("TST101", "lecture_material", 1, "I/O: files")  # safe names


def test_local_drive_never_overwrites_and_moves(tmp_path: Path) -> None:
    drive = LocalDriveClient(tmp_path)

    async def go() -> None:
        folder = await drive.ensure_folder(["Dept", "TST101", "Section A"])
        a = await drive.upload(folder, "TST101 Lesson plan v1.pdf", b"one", "application/pdf", None)
        b = await drive.upload(folder, "TST101 Lesson plan v1.pdf", b"two", "application/pdf", None)
        section = tmp_path / "Dept" / "TST101" / "Section A"
        assert (section / "TST101 Lesson plan v1.pdf").read_bytes() == b"one"  # untouched
        assert (section / "TST101 Lesson plan v1 (2).pdf").read_bytes() == b"two"
        superseded = await drive.ensure_folder(["Dept", "TST101", "Section A", SUPERSEDED])
        moved = await drive.move(a.id, superseded)
        assert moved.id == a.id
        assert (section / SUPERSEDED / "TST101 Lesson plan v1.pdf").read_bytes() == b"one"
        assert not (section / "TST101 Lesson plan v1.pdf").exists()
        again = await drive.move(a.id, superseded)  # idempotent
        assert again.id == a.id and b.id != a.id

    asyncio.run(go())
