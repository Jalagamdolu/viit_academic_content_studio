"""Lesson plan LangGraph workflow with a FAKE Gemini client, on the seeded local database.

Covers: happy path, a unit repaired in round 1, still failing after 2 rounds
(needs_attention), token budget exceeded, and crash + resume from the checkpoint without
repeating finished units' Gemini calls. Also the CO-PO suggestion task.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from pydantic import BaseModel
from viit_core.config import Settings
from viit_core.db import create_pool
from viit_core.storage import InMemoryStorage
from viit_llm.errors import DailyQuotaError, TransientTransportError
from viit_llm.llm import LlmClient
from viit_llm.store import PostgresCallStore
from viit_llm.transport import FilePart, TransportResult, Usage
from viit_worker.deps import WorkerDeps, create_checkpointer, create_checkpointer_pool
from viit_worker.jobs import RetryableJobError
from viit_worker.tasks.module1 import process_co_po_suggest, process_lesson_plan

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


class RunScopedCallStore(PostgresCallStore):
    """Reads back only the quota errors of this test run. Production reads every quota
    error since the last reset (global per model); tests share one database, and a
    simulated quota error must not leak into the next test (or the next pytest run)."""

    def __init__(self, pool: Any, not_before: datetime) -> None:
        super().__init__(pool)
        self.not_before = not_before

    async def quota_exhausted_models(self, since: datetime, until: datetime) -> set[str]:
        return await super().quota_exhausted_models(max(since, self.not_before), until)


API_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://api_app:api-app-local-only@127.0.0.1:54322/postgres"
)
WORKER_URL = os.environ.get(
    "TEST_WORKER_DATABASE_URL",
    "postgresql://worker_app:worker-app-local-only@127.0.0.1:54322/postgres",
)
FACULTY_A = "a0000000-0000-4000-8000-000000000001"
OFFERING_A = "e0000000-0000-4000-8000-000000000001"
TEST_QUEUE = f"test_graph_{uuid.uuid4().hex[:12]}"
BOOK = "A. Author, Synthetic Data Structures, Example Press, 2020."
UNIT_HOURS = [[6, 4], [5], [3, 2]]  # 20 hours over 3 units
METHODS = ("Lecture", "Revision", "Problem solving")


@pytest.fixture(scope="module")
def db() -> None:
    try:
        psycopg.connect(WORKER_URL, connect_timeout=2).close()
    except psycopg.Error:
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail("database not reachable")
        pytest.skip("local Supabase database not running")


# ---------------------------------------------------------------- fixtures: a ready offering
def as_faculty(conn: psycopg.Connection[Any]) -> None:
    conn.execute("set local role authenticated")
    conn.execute(
        "select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": FACULTY_A}),)
    )


def ready_offering(*, confirm_matrix: bool = True) -> dict[str, str]:
    """Locked syllabus + (confirmed) CO-PO matrix for offering A, made by faculty_a under RLS."""
    with psycopg.connect(API_URL) as conn, conn.transaction():
        as_faculty(conn)
        report = json.dumps({"rules_version": "syllabus-rules-v1", "passed": True, "issues": []})
        (sv,) = conn.execute(
            "insert into app.syllabus_versions (offering_id, version, status, textbooks, "
            "validation_report) "
            "select %s, coalesce(max(version), 0) + 1, 'draft', %s, %s from app.syllabus_versions "
            "where offering_id = %s returning id",
            (OFFERING_A, [BOOK], report, OFFERING_A),
        ).fetchone()  # type: ignore[misc]
        for ui, hours in enumerate(UNIT_HOURS):
            (unit,) = conn.execute(
                "insert into app.units (syllabus_version_id, number, title, position) "
                "values (%s, %s, %s, %s) returning id",
                (sv, ui + 1, f"Synthetic unit {ui + 1}", ui + 1),
            ).fetchone()  # type: ignore[misc]
            for ti, h in enumerate(hours):
                conn.execute(
                    "insert into app.topics (unit_id, title, planned_hours, position) values (%s, "
                    "%s, %s, %s)",
                    (unit, f"Topic {ui + 1}.{ti + 1}", h, ti + 1),
                )
        for k in range(3):
            conn.execute(
                "insert into app.course_outcomes (syllabus_version_id, code, statement, position) "
                "values (%s, %s, %s, %s)",
                (sv, f"CO{k + 1}", f"Synthetic outcome {k + 1}", k + 1),
            )
        conn.execute("update app.syllabus_versions set status = 'locked' where id = %s", (sv,))
        (matrix,) = conn.execute(
            "insert into app.co_po_matrices (offering_id, syllabus_version_id) values (%s, %s) "
            "returning id",
            (OFFERING_A, sv),
        ).fetchone()  # type: ignore[misc]
        if confirm_matrix:
            conn.execute(
                "insert into app.co_po_mappings (course_outcome_id, program_outcome_id, level, "
                "set_by) "
                "select co.id, po.id, 2, 'faculty' from app.course_outcomes co, "
                "app.program_outcomes po "
                "where co.syllabus_version_id = %s and po.code = 'PO1'",
                (sv,),
            )
            conn.execute(
                "update app.co_po_matrices set status = 'confirmed', averages = '{\"PO1\": 2}' "
                "where id = %s",
                (matrix,),
            )
    return {"syllabus_version_id": str(sv), "matrix_id": str(matrix)}


def enqueue(task: str, args: dict[str, str], lock: str) -> str:
    with psycopg.connect(API_URL) as conn, conn.transaction():
        as_faculty(conn)
        (execution_id, job_id, _) = conn.execute(
            "select * from app.enqueue_job(%s, %s, %s, %s, %s, %s)",
            (task, OFFERING_A, json.dumps(args), lock, f"test:{uuid.uuid4()}", TEST_QUEUE),
        ).fetchone()  # type: ignore[misc]
    with psycopg.connect(WORKER_URL, options="-c search_path=procrastinate") as conn:
        conn.execute(
            "delete from procrastinate_jobs where id = %s", (job_id,)
        )  # we run it ourselves
    return str(execution_id)


def query(sql: str, *params: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(WORKER_URL) as conn:
        return conn.execute(sql, params).fetchall()


# ---------------------------------------------------------------- fake Gemini (reads the prompt)
class WorkerKilled(BaseException):
    """Simulates the worker process dying mid-run (not an Exception: nothing catches it)."""


@dataclass
class PlanFake:
    """Answers lesson_plan_unit prompts: one entry per listed session.

    behaviour[unit_number] is a list consumed per call for that unit: "good", "bad_method",
    "kill" (sleep, then die), "quota" (daily quota error), or, to force the in-flight race
    deterministically: "in_flight" (start, then answer only after a quota error happened)
    and "quota_mid_flight" (wait until `in_flight_units` calls are mid-request, then fail).
    """

    behaviour: dict[int, list[str]] = field(default_factory=dict)
    calls: list[tuple[int, bool]] = field(default_factory=list)  # (unit, is_repair)
    prompts: dict[int, list[str]] = field(default_factory=dict)
    answered: list[int] = field(default_factory=list)  # units whose call returned a draft
    in_flight_units: int = 0
    _started: int = 0
    _quota_hit: asyncio.Event | None = None

    def _event(self) -> asyncio.Event:
        if self._quota_hit is None:  # created inside the run's event loop
            self._quota_hit = asyncio.Event()
        return self._quota_hit

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: list[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult:
        unit = int(re.search(r"^Unit: Unit (\d+):", prompt, re.M).group(1))  # type: ignore[union-attr]
        self.calls.append((unit, "previous draft for this unit had these problems" in prompt))
        self.prompts.setdefault(unit, []).append(prompt)
        plan = self.behaviour.get(unit, [])
        mode = plan.pop(0) if plan else "good"
        if mode == "quota":
            raise DailyQuotaError(429, "GenerateRequestsPerDayPerProjectPerModel-FreeTier")
        if mode == "quota_mid_flight":
            while self._started < self.in_flight_units:  # the others are mid-request now
                await asyncio.sleep(0.01)
            asyncio.get_running_loop().call_soon(self._event().set)  # they answer after this
            raise DailyQuotaError(429, "GenerateRequestsPerDayPerProjectPerModel-FreeTier")
        if mode == "in_flight":
            self._started += 1
            await asyncio.wait_for(self._event().wait(), timeout=10)
        if mode == "kill":
            await asyncio.sleep(0.5)  # let the other units finish and checkpoint first
            raise WorkerKilled
        sessions = [int(n) for n in re.findall(r"^Session (\d+) \|", prompt, re.M)]
        body = {
            "sessions": [
                {
                    "session_no": n,
                    "objective": f"Explain the ideas of session {n}.",
                    "method": "Interpretive dance" if mode == "bad_method" else "Lecture",
                    "activity": "Board work and short exercises.",
                    "co_codes": [f"CO{unit}"],
                    "references": [BOOK],
                }
                for n in sessions
            ]
        }
        self.answered.append(unit)
        return TransportResult(text=json.dumps(body), usage=Usage(1000, 200, 50))


@dataclass
class CoPoFake:
    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: list[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult:
        cos = re.findall(r"^(CO\d+):", prompt, re.M)
        outs = re.findall(r"^((?:PO|PSO)\d+):", prompt, re.M)
        mappings = [
            {"co_code": c, "outcome_code": o, "level": (i + j) % 4, "justification": "Fake."}
            for i, c in enumerate(cos)
            for j, o in enumerate(outs)
        ]
        mappings.append(
            {"co_code": "CO99", "outcome_code": "PO1", "level": 2, "justification": "bad"}
        )
        return TransportResult(text=json.dumps({"mappings": mappings}), usage=Usage(800, 400, 0))


async def _run(
    transport: Any,
    *,
    budget: int = 1_000_000,
    fn: str = "plan",
    concurrency: int = 2,
    days_ago: int = 0,
    **kw: Any,
) -> Any:
    pool = create_pool(WORKER_URL, min_size=1, max_size=4)
    cp_pool = create_checkpointer_pool(WORKER_URL)
    await pool.open()
    await cp_pool.open()
    settings = Settings(
        gemini_model_lesson_plan="fake-model",
        gemini_model_lesson_plan_fallback="",
        gemini_model_co_po="fake-model",
        gemini_model_co_po_fallback="",
        job_timeout_s=60,
        job_queue=TEST_QUEUE,
        lesson_methods=METHODS,
    )

    async def no_sleep(_: float) -> None:
        return None

    started = datetime.now(UTC) - timedelta(days=days_ago)
    deps = WorkerDeps(
        settings=settings,
        pool=pool,
        storage=InMemoryStorage(),
        converter=None,  # type: ignore[arg-type]
        llm=LlmClient(
            transport=transport,
            store=RunScopedCallStore(pool, not_before=started),
            run_token_budget=budget,
            sleep=no_sleep,
            max_concurrency=concurrency,
            # Simulated quota errors are stamped "days ago" (before the last reset), so other
            # tests on the shared database never see fake-model as used up.
            today=lambda: datetime.now(UTC) - timedelta(days=days_ago),
        ),
        checkpointer=create_checkpointer(cp_pool),
        checkpointer_pool=cp_pool,
    )
    try:
        if fn == "plan":
            return await process_lesson_plan(
                deps, deps.checkpointer, job_attempts=kw.pop("attempts", 0), **kw
            )
        return await process_co_po_suggest(deps, job_attempts=0, **kw)
    finally:
        await pool.close()
        await cp_pool.close()


def run_plan(transport: Any, ids: dict[str, str], execution_id: str, **kw: Any) -> Any:
    return asyncio.run(
        _run(
            transport,
            execution_id=uuid.UUID(execution_id),
            offering_id=uuid.UUID(OFFERING_A),
            syllabus_version_id=uuid.UUID(ids["syllabus_version_id"]),
            matrix_id=uuid.UUID(ids["matrix_id"]),
            **kw,
        )
    )


@pytest.fixture
def plan_job(db: None) -> Iterator[tuple[dict[str, str], str]]:
    ids = ready_offering()
    execution_id = enqueue(
        "viit:lesson_plan_generate",
        {"offering_id": OFFERING_A, **ids},
        f"lesson_plan:{OFFERING_A}:{ids['syllabus_version_id']}",
    )
    yield ids, execution_id


def execution(execution_id: str) -> dict[str, Any]:
    [(status, error, result, attempts)] = query(
        "select status, error_code, result, attempts from ops.workflow_executions where id = %s",
        execution_id,
    )
    return {"status": status, "error": error, "result": result, "attempts": attempts}


# ---------------------------------------------------------------- tests
def test_happy_path(plan_job: tuple[dict[str, str], str]) -> None:
    ids, ex = plan_job
    fake = PlanFake()
    assert run_plan(fake, ids, ex) == "done"
    assert sorted(fake.calls) == [(1, False), (2, False), (3, False)]  # one Gemini call per unit

    job = execution(ex)
    assert job["status"] == "done" and job["result"]["repair_rounds"] == 0
    assert job["result"]["llm_calls"] == 3
    plan_id = job["result"]["lesson_plan_id"]
    [(status, alloc, report, matrix)] = query(
        "select status, allocation, validation_report, co_po_matrix_id::text from "
        "app.lesson_plans where id = %s",
        plan_id,
    )
    assert status == "draft" and report["passed"] and matrix == ids["matrix_id"]
    summary = alloc["summary"]
    assert summary["hours_planned"] == 20 and summary["teaching_sessions"] == 20
    assert summary["buffer_sessions"] == summary["slots_available"] - 20
    rows = query(
        "select session_no, planned_date, method, is_buffer, co_codes from app.lesson_sessions "
        "where lesson_plan_id = %s order by session_no",
        plan_id,
    )
    assert len(rows) == summary["slots_available"]
    assert [str(r[1]) for r in rows] == [s["date"] for s in alloc["sessions"]]  # dates = allocation
    assert {r[2] for r in rows} == {"Lecture"}


def test_failing_unit_is_repaired_in_round_one(plan_job: tuple[dict[str, str], str]) -> None:
    ids, ex = plan_job
    fake = PlanFake(behaviour={2: ["bad_method", "good"]})
    assert run_plan(fake, ids, ex) == "done"
    assert sorted(fake.calls) == [
        (1, False),
        (2, False),
        (2, True),
        (3, False),
    ]  # only unit 2 repaired
    repair_prompt = fake.prompts[2][1]
    assert (
        "method 'Interpretive dance' is not one of: Lecture, Revision, Problem solving."
        in repair_prompt
    )
    assert execution(ex)["result"]["repair_rounds"] == 1


def test_still_failing_after_two_rounds_needs_attention(
    plan_job: tuple[dict[str, str], str],
) -> None:
    ids, ex = plan_job
    fake = PlanFake(behaviour={3: ["bad_method"] * 3})
    assert run_plan(fake, ids, ex) == "needs_attention"
    assert [c for c in fake.calls if c[0] == 3] == [(3, False), (3, True), (3, True)]
    job = execution(ex)
    assert job["result"]["repair_rounds"] == 2 and job["result"]["errors"] > 0
    [(status, report)] = query(
        "select status, validation_report from app.lesson_plans where id = %s",
        job["result"]["lesson_plan_id"],
    )
    assert status == "draft" and not report["passed"]  # partial draft saved with the reasons
    assert {i["code"] for i in report["issues"] if i["severity"] == "error"} == {
        "METHOD_NOT_ALLOWED"
    }


def test_budget_exceeded_fails_the_job(plan_job: tuple[dict[str, str], str]) -> None:
    ids, ex = plan_job
    fake = PlanFake(behaviour={1: ["bad_method"]})
    # The 3 first drafts use exactly the budget (3 x 1250 tokens); the repair call is refused.
    assert run_plan(fake, ids, ex, budget=3 * 1250) == "failed"
    assert execution(ex)["error"] == "LLM_BUDGET_EXCEEDED"
    assert query("select count(*) from app.lesson_plans where workflow_execution_id = %s", ex) == [
        (0,)
    ]


def test_crash_and_resume_from_checkpoint(plan_job: tuple[dict[str, str], str]) -> None:
    ids, ex = plan_job
    first = PlanFake(behaviour={3: ["kill"]})
    with pytest.raises(WorkerKilled):
        run_plan(first, ids, ex)
    assert sorted(first.calls) == [(1, False), (2, False), (3, False)]
    assert execution(ex)["status"] == "running"  # the process "died" mid-run

    second = PlanFake()  # a fresh worker process picks the job up again
    assert run_plan(second, ids, ex, attempts=1) == "done"
    assert second.calls == [(3, False)]  # units 1 and 2 come from the checkpoint
    calls = query("select node, item_key from ops.llm_calls where workflow_id = %s order by id", ex)
    assert sorted(k for _, k in calls) == ["unit-0", "unit-1", "unit-2"]  # no repeated Gemini calls
    assert execution(ex)["attempts"] == 2


def test_resume_of_a_finished_run_does_nothing(plan_job: tuple[dict[str, str], str]) -> None:
    ids, ex = plan_job
    run_plan(PlanFake(), ids, ex)
    again = PlanFake()
    assert run_plan(again, ids, ex, attempts=1) == "done"
    assert again.calls == []
    assert query("select count(*) from app.lesson_plans where workflow_execution_id = %s", ex) == [
        (1,)
    ]


def test_co_po_suggestion_saves_ai_draft(db: None) -> None:
    ids = ready_offering(confirm_matrix=False)
    ex = enqueue("viit:co_po_suggest", {"matrix_id": ids["matrix_id"]}, f"co_po:{ids['matrix_id']}")
    status = asyncio.run(
        _run(
            CoPoFake(),
            fn="co_po",
            matrix_id=uuid.UUID(ids["matrix_id"]),
            execution_id=uuid.UUID(ex),
        )
    )
    assert status == "needs_attention"  # one bad code was dropped
    job = execution(ex)
    assert (
        job["result"]["cells"] == 3 * 8
        and job["result"]["invalid"] == 1
        and job["result"]["missing"] == 0
    )
    rows = query(
        "select set_by::text, count(*) from app.co_po_mappings m join app.course_outcomes c "
        "on c.id = m.course_outcome_id where c.syllabus_version_id = %s group by 1",
        ids["syllabus_version_id"],
    )
    assert rows == [("ai", 24)]
    assert query(
        "select llm_call_id is not null from app.co_po_matrices where id = %s", ids["matrix_id"]
    ) == [(True,)]


def llm_rows(ex: str) -> list[tuple[str, bool, str | None]]:
    return query(
        "select item_key, schema_valid, error_code from ops.llm_calls where workflow_id = %s "
        "order by id",
        ex,
    )


def test_daily_quota_parks_the_job_and_the_same_run_resumes_later(
    plan_job: tuple[dict[str, str], str],
) -> None:
    """Units 1-2 are mid-request when unit 3 hits the daily quota: they still finish and are
    kept, the job parks, and the resumed run calls Gemini for unit 3 only (never twice)."""
    ids, ex = plan_job
    first = PlanFake(
        behaviour={1: ["in_flight"], 2: ["in_flight"], 3: ["quota_mid_flight"]},
        in_flight_units=2,
    )
    assert run_plan(first, ids, ex, concurrency=3, days_ago=2) == "needs_attention"  # parked
    job = execution(ex)
    assert (job["status"], job["error"]) == ("needs_attention", "LLM_QUOTA_EXHAUSTED")
    assert sorted(first.calls) == [(1, False), (2, False), (3, False)]  # one request each
    assert sorted(first.answered) == [1, 2]  # the in-flight units finished after the error
    assert sorted(llm_rows(ex)) == [
        ("unit-0", True, None),
        ("unit-1", True, None),
        ("unit-2", False, "LLM_QUOTA_EXHAUSTED"),
    ]  # their results are recorded, the failed request too
    assert query("select count(*) from app.lesson_plans where workflow_execution_id = %s", ex) == [
        (0,)
    ]

    later = PlanFake()  # quota reset; the parked run is resumed (same thread)
    assert run_plan(later, ids, ex, attempts=1, concurrency=3) == "done"
    assert later.calls == [(3, False)]  # units 1-2 come from the checkpoint
    rows = llm_rows(ex)
    assert [r[0] for r in rows if r[1]].count("unit-0") == 1  # never paid for twice
    assert [r[0] for r in rows if r[1]].count("unit-1") == 1
    assert len(rows) == 4


def test_units_waiting_for_a_slot_skip_their_call_once_the_quota_is_used_up(
    plan_job: tuple[dict[str, str], str],
) -> None:
    """One request slot: the first unit hits the quota; the others don't send anything."""
    ids, ex = plan_job
    first = PlanFake(behaviour={1: ["quota"], 2: ["quota"], 3: ["quota"]})
    assert run_plan(first, ids, ex, concurrency=1, days_ago=2) == "needs_attention"
    assert len(first.calls) == 1  # whichever unit went first; no more requests after it
    assert [r[2] for r in llm_rows(ex)] == ["LLM_QUOTA_EXHAUSTED"]  # skipped = not sent/logged

    later = PlanFake()
    assert run_plan(later, ids, ex, attempts=1) == "done"
    assert sorted(later.calls) == [(1, False), (2, False), (3, False)]  # each exactly once
    assert len([r for r in llm_rows(ex) if r[1]]) == 3


def test_transient_failure_of_one_unit_keeps_the_others(
    plan_job: tuple[dict[str, str], str],
) -> None:
    """LLM_UNAVAILABLE on one unit: the others are kept; the retried job redoes that unit."""
    ids, ex = plan_job

    class Unavailable(PlanFake):
        async def generate(self, **kw: Any) -> TransportResult:
            if "Unit: Unit 2:" in kw["prompt"]:
                self.calls.append((2, False))
                raise TransientTransportError(503)
            return await super().generate(**kw)

    first = Unavailable()
    with pytest.raises(RetryableJobError):
        run_plan(first, ids, ex)
    assert execution(ex)["error"] == "LLM_UNAVAILABLE"
    assert sorted(set(first.calls)) == [(1, False), (2, False), (3, False)]
    later = PlanFake()
    assert run_plan(later, ids, ex, attempts=1) == "done"
    assert later.calls == [(2, False)]
