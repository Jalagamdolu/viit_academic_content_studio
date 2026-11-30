"""CO-PO and lesson plan API: authorization, the rules on the server, the approval flow."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from viit_core.config import Settings
from viit_core.db import create_pool
from viit_core.storage import InMemoryStorage
from viit_llm.llm import LlmClient
from viit_llm.store import PostgresCallStore
from viit_llm.transport import FilePart, TransportResult, Usage
from viit_worker.deps import WorkerDeps, create_checkpointer, create_checkpointer_pool
from viit_worker.tasks.module1 import process_lesson_plan

from .conftest import OFFERING_A, TEST_DATABASE_URL, TEST_QUEUE, USERS, WORKER_TEST_URL, headers_for

BOOK = "A. Author, Synthetic Data Structures, Example Press, 2020."
FA = USERS["faculty_a"][0]
OUTCOMES = ["PO1", "PO2", "PO3", "PO4", "PO5", "PO6", "PSO1", "PSO2"]
METHODS = ("Lecture", "Revision", "Problem solving")


def locked_syllabus() -> str:
    """A locked 2-unit syllabus for offering A, created by faculty_a under RLS."""
    with psycopg.connect(TEST_DATABASE_URL) as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute(
            "select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": FA}),)
        )
        report = json.dumps({"rules_version": "syllabus-rules-v1", "passed": True, "issues": []})
        (sv,) = conn.execute(
            "insert into app.syllabus_versions "
            "(offering_id, version, textbooks, validation_report) "
            "select %s, coalesce(max(version), 0) + 1, %s, %s from app.syllabus_versions "
            "where offering_id = %s returning id",
            (OFFERING_A, [BOOK], report, OFFERING_A),
        ).fetchone()  # type: ignore[misc]
        for ui, hours in enumerate([[3, 3], [4]]):
            (unit,) = conn.execute(
                "insert into app.units (syllabus_version_id, number, title, position) "
                "values (%s, %s, %s, %s) returning id",
                (sv, ui + 1, f"Unit {ui + 1}", ui + 1),
            ).fetchone()  # type: ignore[misc]
            for ti, h in enumerate(hours):
                conn.execute(
                    "insert into app.topics (unit_id, title, planned_hours, position) "
                    "values (%s, %s, %s, %s)",
                    (unit, f"Topic {ui + 1}.{ti + 1}", h, ti + 1),
                )
        for k in (1, 2):
            conn.execute(
                "insert into app.course_outcomes (syllabus_version_id, code, statement, position) "
                "values (%s, %s, %s, %s)",
                (sv, f"CO{k}", f"Synthetic outcome {k}", k),
            )
        conn.execute("update app.syllabus_versions set status = 'locked' where id = %s", (sv,))
    return str(sv)


@pytest.fixture
def cleanup_queue() -> Iterator[None]:
    yield
    with psycopg.connect(WORKER_TEST_URL, options="-c search_path=procrastinate") as conn:
        conn.execute("delete from procrastinate_jobs where queue_name = %s", (TEST_QUEUE,))


def call(client: TestClient, user: str, method: str, path: str, **kw: Any) -> Any:
    return client.request(method, path, headers=headers_for(user), **kw)


# ---------------------------------------------------------------- CO-PO
def full_grid(level: int = 2) -> dict[str, Any]:
    return {
        "cells": [
            {"co_code": co, "outcome_code": o, "level": level if o == "PO1" else 0}
            for co in ("CO1", "CO2")
            for o in OUTCOMES
        ]
    }


def confirmed_matrix(client: TestClient, sv: str) -> str:
    assert (
        call(client, "faculty_a", "POST", f"/syllabus-versions/{sv}/co-po/suggest").status_code
        == 202
    )
    matrix = call(client, "faculty_a", "GET", f"/syllabus-versions/{sv}/co-po").json()["id"]
    grid = full_grid()
    grid["cells"][0]["level"] = 3  # CO1 x PO1 = 3, CO2 x PO1 = 2
    assert (
        call(client, "faculty_a", "PUT", f"/co-po-matrices/{matrix}/cells", json=grid).status_code
        == 200
    )
    assert call(client, "faculty_a", "POST", f"/co-po-matrices/{matrix}/confirm").status_code == 200
    return str(matrix)


def test_co_po_lifecycle(db_client: TestClient, cleanup_queue: None) -> None:
    sv = locked_syllabus()
    view = call(db_client, "faculty_a", "GET", f"/syllabus-versions/{sv}/co-po").json()
    assert view["status"] == "none" and view["can_suggest"] is True
    assert [o["code"] for o in view["outcomes"]] == OUTCOMES

    assert (
        call(db_client, "faculty_b", "POST", f"/syllabus-versions/{sv}/co-po/suggest").status_code
        == 404
    )
    assert (
        call(db_client, "hod_cse", "POST", f"/syllabus-versions/{sv}/co-po/suggest").status_code
        == 403
    )
    queued = call(db_client, "faculty_a", "POST", f"/syllabus-versions/{sv}/co-po/suggest")
    assert queued.status_code == 202
    again = call(db_client, "faculty_a", "POST", f"/syllabus-versions/{sv}/co-po/suggest")
    assert again.json() == {
        "job_id": queued.json()["job_id"],
        "created": False,
    }  # one suggestion per matrix

    matrix = call(db_client, "faculty_a", "GET", f"/syllabus-versions/{sv}/co-po").json()
    assert matrix["status"] == "draft" and matrix["job_id"] == queued.json()["job_id"]
    mid = matrix["id"]

    partial = {"cells": full_grid()["cells"][:3]}
    assert (
        call(
            db_client, "faculty_a", "PUT", f"/co-po-matrices/{mid}/cells", json=partial
        ).status_code
        == 200
    )
    refused = call(db_client, "faculty_a", "POST", f"/co-po-matrices/{mid}/confirm")
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "VALIDATION_FAILED"

    assert (
        call(
            db_client, "hod_cse", "PUT", f"/co-po-matrices/{mid}/cells", json=full_grid()
        ).status_code
        == 403
    )
    grid = full_grid()
    grid["cells"][0]["level"] = 3
    saved = call(db_client, "faculty_a", "PUT", f"/co-po-matrices/{mid}/cells", json=grid).json()
    assert saved["averages"]["PO1"] == 2.5 and saved["averages"]["PO2"] is None  # live preview
    assert saved["can_confirm"] is True
    bad = {"cells": [{"co_code": "CO9", "outcome_code": "PO1", "level": 1}]}
    assert (
        call(db_client, "faculty_a", "PUT", f"/co-po-matrices/{mid}/cells", json=bad).status_code
        == 422
    )
    assert (
        call(
            db_client,
            "faculty_a",
            "PUT",
            f"/co-po-matrices/{mid}/cells",
            json={"cells": [{"co_code": "CO1", "outcome_code": "PO1", "level": 4}]},
        ).status_code
        == 422
    )

    confirmed = call(db_client, "faculty_a", "POST", f"/co-po-matrices/{mid}/confirm").json()
    assert confirmed["status"] == "confirmed" and confirmed["averages"]["PO1"] == 2.5
    assert (
        call(db_client, "faculty_a", "PUT", f"/co-po-matrices/{mid}/cells", json=grid).status_code
        == 409
    )
    assert (
        call(db_client, "hod_cse", "GET", f"/syllabus-versions/{sv}/co-po").json()["can_edit"]
        is False
    )
    assert call(db_client, "iqac_1", "GET", f"/syllabus-versions/{sv}/co-po").status_code == 200


def test_co_po_needs_a_locked_syllabus(db_client: TestClient) -> None:
    draft = "5a000000-0000-4000-8000-000000000001"  # seeded draft syllabus
    response = call(db_client, "faculty_a", "POST", f"/syllabus-versions/{draft}/co-po/suggest")
    assert (
        response.status_code == 409 and response.json()["detail"]["code"] == "SYLLABUS_NOT_LOCKED"
    )


# ---------------------------------------------------------------- lesson plans
class Fake:
    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Sequence[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult:
        unit = int(re.search(r"^Unit: Unit (\d+):", prompt, re.M).group(1))  # type: ignore[union-attr]
        sessions = [int(n) for n in re.findall(r"^Session (\d+) \|", prompt, re.M)]
        body = {
            "sessions": [
                {
                    "session_no": n,
                    "objective": "Explain it.",
                    "method": "Lecture",
                    "activity": "Board work.",
                    "co_codes": [f"CO{unit}"],
                    "references": [BOOK],
                }
                for n in sessions
            ]
        }
        return TransportResult(text=json.dumps(body), usage=Usage(500, 100, 0))


def generated_plan(client: TestClient, sv: str, matrix: str) -> str:
    response = call(
        client,
        "faculty_a",
        "POST",
        f"/offerings/{OFFERING_A}/lesson-plans/generate",
        json={"syllabus_version_id": sv},
    )
    assert response.status_code == 202
    execution_id = uuid.UUID(response.json()["job_id"])

    async def run() -> None:  # what the worker does, with a fake Gemini
        pool = create_pool(WORKER_TEST_URL, min_size=1, max_size=3)
        cp = create_checkpointer_pool(WORKER_TEST_URL)
        await pool.open()
        await cp.open()
        deps = WorkerDeps(
            settings=Settings(
                gemini_model_lesson_plan="fake-model",
                gemini_model_lesson_plan_fallback="",
                lesson_methods=METHODS,
                job_queue=TEST_QUEUE,
            ),
            pool=pool,
            storage=InMemoryStorage(),
            converter=None,  # type: ignore[arg-type]
            llm=LlmClient(transport=Fake(), store=PostgresCallStore(pool), run_token_budget=10**6),
            checkpointer=create_checkpointer(cp),
            checkpointer_pool=cp,
        )
        try:
            await process_lesson_plan(
                deps,
                deps.checkpointer,
                execution_id=execution_id,
                offering_id=uuid.UUID(OFFERING_A),
                syllabus_version_id=uuid.UUID(sv),
                matrix_id=uuid.UUID(matrix),
                job_attempts=0,
            )
        finally:
            await pool.close()
            await cp.close()

    asyncio.run(run())
    job = call(client, "faculty_a", "GET", f"/jobs/{execution_id}").json()
    assert job["status"] == "done", job
    return str(job["result"]["lesson_plan_id"])


def test_generate_requires_locked_syllabus_and_confirmed_matrix(
    db_client: TestClient, cleanup_queue: None
) -> None:
    sv = locked_syllabus()
    body = {"syllabus_version_id": sv}
    early = call(
        db_client, "faculty_a", "POST", f"/offerings/{OFFERING_A}/lesson-plans/generate", json=body
    )
    assert early.status_code == 409 and early.json()["detail"]["code"] == "PREREQUISITES_NOT_MET"
    ready = call(db_client, "faculty_a", "GET", f"/offerings/{OFFERING_A}/lesson-plans").json()
    assert ready["can_generate"] is False
    confirmed_matrix(db_client, sv)
    assert call(db_client, "faculty_a", "GET", f"/offerings/{OFFERING_A}/lesson-plans").json()[
        "can_generate"
    ]
    assert (
        call(
            db_client,
            "faculty_b",
            "POST",
            f"/offerings/{OFFERING_A}/lesson-plans/generate",
            json=body,
        ).status_code
        == 404
    )
    assert (
        call(
            db_client,
            "hod_cse",
            "POST",
            f"/offerings/{OFFERING_A}/lesson-plans/generate",
            json=body,
        ).status_code
        == 403
    )


def test_plan_review_edit_submit_approve(db_client: TestClient, cleanup_queue: None) -> None:
    sv = locked_syllabus()
    matrix = confirmed_matrix(db_client, sv)
    plan = generated_plan(db_client, sv, matrix)

    view = call(db_client, "faculty_a", "GET", f"/lesson-plans/{plan}").json()
    assert view["status"] == "draft" and view["can_edit"] and view["can_submit"]
    # which model drafted it: from ops.llm_calls, read through app.lesson_plan_draft_models
    assert view["drafted_by"] == [{"model": "fake-model", "calls": 2}]
    hod = call(db_client, "hod_cse", "GET", f"/lesson-plans/{plan}").json()
    assert hod["drafted_by"] == view["drafted_by"]
    summary = view["allocation"]
    assert summary["hours_planned"] == 10 and summary["teaching_sessions"] == 10
    assert len(view["sessions"]) == summary["slots_available"]
    assert call(db_client, "faculty_b", "GET", f"/lesson-plans/{plan}").status_code == 404
    assert call(db_client, "iqac_1", "GET", f"/lesson-plans/{plan}").status_code == 404  # draft
    hod_view = call(db_client, "hod_cse", "GET", f"/lesson-plans/{plan}").json()
    assert hod_view["can_edit"] is False and hod_view["can_review"] is False

    # content edits only; dates cannot be sent
    edit = {
        "sessions": [
            {
                "session_no": 1,
                "objective": "Trace array search by hand.",
                "method": "Problem solving",
                "activity": "Pairs trace an example.",
                "co_codes": ["CO1"],
                "references": [BOOK],
            }
        ]
    }
    saved = call(db_client, "faculty_a", "PUT", f"/lesson-plans/{plan}/sessions", json=edit).json()
    assert saved["sessions"][0]["objective"] == "Trace array search by hand."
    assert saved["validation_report"]["passed"] is True
    sneaky = {"sessions": [{**edit["sessions"][0], "date": "2027-03-01"}]}
    assert (
        call(
            db_client, "faculty_a", "PUT", f"/lesson-plans/{plan}/sessions", json=sneaky
        ).status_code
        == 422
    )
    assert (
        call(db_client, "hod_cse", "PUT", f"/lesson-plans/{plan}/sessions", json=edit).status_code
        == 403
    )

    bad = {"sessions": [{**edit["sessions"][0], "method": "Dance"}]}
    flagged = call(db_client, "faculty_a", "PUT", f"/lesson-plans/{plan}/sessions", json=bad).json()
    assert not flagged["validation_report"]["passed"] and flagged["can_submit"] is False
    refused = call(db_client, "faculty_a", "POST", f"/lesson-plans/{plan}/submit")
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "VALIDATION_FAILED"
    call(db_client, "faculty_a", "PUT", f"/lesson-plans/{plan}/sessions", json=edit)

    submitted = call(db_client, "faculty_a", "POST", f"/lesson-plans/{plan}/submit")
    assert submitted.status_code == 200 and submitted.json()["status"] == "submitted"
    assert call(db_client, "faculty_a", "POST", f"/lesson-plans/{plan}/approve").status_code == 403
    assert call(db_client, "hod_ece", "POST", f"/lesson-plans/{plan}/approve").status_code == 404
    no_comment = call(
        db_client, "hod_cse", "POST", f"/lesson-plans/{plan}/request-changes", json={}
    )
    assert no_comment.status_code == 422
    assert call(db_client, "hod_cse", "GET", f"/lesson-plans/{plan}").json()["can_review"] is True
    approved = call(
        db_client,
        "hod_cse",
        "POST",
        f"/lesson-plans/{plan}/approve",
        json={"comment": "Looks good."},
    )
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert [a["to_state"] for a in approved.json()["approvals"]] == ["submitted", "approved"]

    assert (
        call(db_client, "iqac_1", "GET", f"/lesson-plans/{plan}").status_code == 200
    )  # approved: visible
    assert (
        call(db_client, "faculty_a", "PUT", f"/lesson-plans/{plan}/sessions", json=edit).status_code
        == 409
    )


def test_request_changes_round_trip(db_client: TestClient, cleanup_queue: None) -> None:
    sv = locked_syllabus()
    plan = generated_plan(db_client, sv, confirmed_matrix(db_client, sv))
    call(db_client, "faculty_a", "POST", f"/lesson-plans/{plan}/submit")
    back = call(
        db_client,
        "hod_cse",
        "POST",
        f"/lesson-plans/{plan}/request-changes",
        json={"comment": "Add a quiz in unit 2."},
    )
    assert back.json()["status"] == "changes_requested"
    assert call(db_client, "faculty_a", "GET", f"/lesson-plans/{plan}").json()["can_edit"] is True
    resubmit = call(db_client, "faculty_a", "POST", f"/lesson-plans/{plan}/submit")
    assert resubmit.json()["status"] == "submitted"
