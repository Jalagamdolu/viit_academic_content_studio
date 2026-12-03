"""The demo's UI flow with Streamlit's AppTest (runs only where streamlit is installed, e.g.
the demo's own venv; the workspace CI skips it). Sample results only: no AI, no network
except the live link re-check on the resources tab, which is not exercised here."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app.py")
CODE = "test-code"


def start() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.secrets["DEMO_ACCESS_CODE"] = CODE
    return at.run()


def unlock(at: AppTest) -> AppTest:
    at.text_input[0].set_value(CODE)
    at.button[0].click()
    return at.run()


def texts(at: AppTest) -> str:
    return " ".join(str(e.value) for e in [*at.info, *at.warning, *at.error, *at.success])


def test_access_code_is_required() -> None:
    at = start()
    assert not at.exception
    assert "Enter the access code" in texts(at)
    assert not at.tabs  # nothing behind the gate
    at.text_input[0].set_value("wrong")
    at.button[0].click()
    at.run()
    assert "Wrong access code" in texts(at)
    assert not at.tabs


def test_banner_and_tabs_after_unlock() -> None:
    at = unlock(start())
    assert not at.exception
    assert "Demo with synthetic data" in texts(at)
    assert [t.label for t in at.tabs] == [
        "Syllabus", "CO–PO", "Lesson plan", "Question paper", "Lecture + quiz",
        "Resources", "Audit log",
    ]  # fmt: skip


def test_full_flow_roles_and_approvals() -> None:
    at = unlock(start())
    at.button(key="sample_syllabus").click().run()
    assert not at.exception
    at.button(key="submit_syllabus").click().run()
    assert at.session_state["items"]["syllabus"].status == "confirmed"

    # lesson plan: sample -> rules pass -> submit; the HoD requests changes, then approves
    at.button(key="sample_lesson_plan").click().run()
    assert not at.exception
    at.button(key="submit_lesson_plan").click().run()
    assert at.session_state["items"]["lesson_plan"].status == "submitted"
    at.segmented_control(key="role").set_value("HoD").run()
    assert not [b for b in at.button if b.key == "sample_lesson_plan"]  # the HoD cannot draft
    at.button(key="reject_lesson_plan").click().run()
    assert "comment is required" in texts(at)
    at.text_area(key="comment_lesson_plan").set_value("Add a quiz in unit 2.")
    at.button(key="reject_lesson_plan").click().run()
    assert at.session_state["items"]["lesson_plan"].status == "changes_requested"
    at.segmented_control(key="role").set_value("Faculty").run()
    at.button(key="submit_lesson_plan").click().run()
    at.segmented_control(key="role").set_value("HoD").run()
    at.button(key="approve_lesson_plan").click().run()
    assert at.session_state["items"]["lesson_plan"].status == "approved"

    # question paper: faculty drafts, IQAC never sees it
    at.segmented_control(key="role").set_value("Faculty").run()
    at.button(key="sample_question_paper").click().run()
    assert at.session_state["items"]["question_paper"].status == "draft"
    at.segmented_control(key="role").set_value("IQAC").run()
    assert not at.exception
    assert "Question papers are visible to Faculty and HoD only" in texts(at)
    assert "IQAC sees approved items only" in texts(at)  # e.g. the CO-PO draft is hidden
    assert not [d for d in at.get("download_button") if "paper" in str(d.proto.label).lower()]

    log = at.session_state["audit"]
    assert [e["action"] for e in log].count("approve") == 1
    assert all("Add a quiz" not in e["detail"] for e in log)  # comments stay out of the log
