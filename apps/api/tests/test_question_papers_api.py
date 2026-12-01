"""Module 2 end to end on the test database (synthetic data, fake LLM, fake converter):
generate (sealed LangGraph: draft -> blind tag -> Python blueprint check -> repair) ->
owner-only review -> SoD approval -> sealed render -> watermarked, logged download.

The paper text carries a sentinel; it must never appear in ops tables (llm_calls, audit,
workflow executions), job args or logs. IQAC, admin and other faculty never see a paper.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from pypdf import PdfReader, PdfWriter
from viit_core.config import Settings
from viit_core.db import create_pool
from viit_llm.llm import LlmClient
from viit_llm.store import PostgresCallStore
from viit_llm.transport import FilePart, TransportResult, Usage
from viit_schemas.llm.question_paper_part import QuestionPaperPartV1
from viit_schemas.llm.question_tag import QuestionTagV1
from viit_worker.delivery.alerts import MemoryMailer
from viit_worker.deps import WorkerDeps
from viit_worker.tasks.papers import process_paper_generate, process_paper_render

from .conftest import OFFERING_A, STORAGE, TEST_DATABASE_URL, TEST_QUEUE, WORKER_TEST_URL
from .test_module1_api import call, cleanup_queue, locked_syllabus
from .test_phase5 import queued

__all__ = ["cleanup_queue"]
EXAM_URL = os.environ["TEST_WORKER_EXAM_DATABASE_URL"]
SENTINEL = f"SEALED-{uuid.uuid4().hex[:12]}"
FA, HOD = "a0000000-0000-4000-8000-000000000001", "a0000000-0000-4000-8000-000000000003"
VERB = {"L1": "Recall", "L2": "Explain", "L3": "Apply", "L4": "Analyse"}
LEVEL = {v: k for k, v in VERB.items()}


class PaperFake:
    """Drafts per part; round 1 of Part B has one question pitched too low (the blind
    tagger catches it from the verb), so Python's check sends only Part B back."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.part_b_rounds = 0

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: list[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult:
        if response_schema is QuestionTagV1:
            self.calls.append("tag")
            tags = []
            for line in prompt.splitlines():
                if line.startswith("[") and "] " in line and SENTINEL in line:
                    index = int(line[1 : line.index("]")])
                    verb = line.split("] ", 1)[1].split()[0]
                    unit = 1 if "unit-1" in line else 2
                    tags.append(
                        {"index": index, "bloom_level": LEVEL[verb], "co_code": f"CO{unit}"}
                    )
            return TransportResult(text=json.dumps({"tags": tags}), usage=Usage(300, 50, 0))
        assert response_schema is QuestionPaperPartV1
        if "Part A" in prompt:
            self.calls.append("Part A")
            levels = ["L1", "L2", "L1", "L2"]
        else:
            self.calls.append("Part B")
            self.part_b_rounds += 1
            levels = ["L3", "L2" if self.part_b_rounds == 1 else "L4"]  # L2 is wrong for Part B
        questions = [
            {
                "slot": s + 1,
                "text": f"{VERB[lv]} item {s + 1} r{self.part_b_rounds} unit-{1 + s % 2} "
                f"{'A' if len(levels) == 4 else 'B'} {SENTINEL}",
                "unit_number": 1 + s % 2,
                "co_code": f"CO{1 + s % 2}",
                "bloom_level": "L3" if len(levels) == 2 else lv,  # Part B always CLAIMS L3
            }
            for s, lv in enumerate(levels)
        ]
        return TransportResult(text=json.dumps({"questions": questions}), usage=Usage(800, 200, 0))


class PdfConverter:
    async def docx_to_pdf(self, data: bytes) -> bytes:
        w = PdfWriter()
        w.add_blank_page(width=595, height=842)
        out = io.BytesIO()
        w.write(out)
        return out.getvalue()


def run_worker(coro_factory: Any, transport: Any) -> Any:
    async def go() -> Any:
        pool = create_pool(WORKER_TEST_URL, min_size=1, max_size=2)
        exam = create_pool(EXAM_URL, min_size=1, max_size=2)
        await pool.open()
        await exam.open()
        deps = WorkerDeps(
            settings=Settings(
                gemini_model_question_paper="fake-model",
                gemini_model_question_paper_fallback="",
                gemini_model_question_tag="fake-model",
                gemini_model_question_tag_fallback="",
                job_queue=TEST_QUEUE,
            ),
            pool=pool,
            storage=STORAGE,
            converter=PdfConverter(),
            llm=LlmClient(
                transport=transport, store=PostgresCallStore(pool), run_token_budget=10**6
            ),
            checkpointer=None,  # the sealed graph never uses one
            checkpointer_pool=None,
            drive=None,
            mailer=MemoryMailer(),
            exam_pool=exam,
        )
        try:
            return await coro_factory(deps)
        finally:
            await pool.close()
            await exam.close()

    return asyncio.run(go())


def sql(query: str, *params: object, url: str = WORKER_TEST_URL) -> list[tuple[Any, ...]]:
    """ops/procrastinate as worker_app; exam tables as worker_exam (url=EXAM_URL)."""
    with psycopg.connect(url) as conn:
        return conn.execute(query, params).fetchall()


def blueprint_id(client: TestClient) -> str:
    r = call(client, "faculty_a", "GET", "/question-papers/blueprints")
    assert r.status_code == 200, r.text
    return str(next(b["id"] for b in r.json() if b["name"].startswith("Synthetic mid-term")))


def test_real_papers_need_a_paid_key(db_client: TestClient, cleanup_queue: None) -> None:
    sv = locked_syllabus()
    r = call(
        db_client,
        "faculty_a",
        "POST",
        f"/offerings/{OFFERING_A}/question-papers/generate",
        json={
            "syllabus_version_id": sv,
            "blueprint_id": blueprint_id(db_client),
            "synthetic": False,
        },
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "PAID_KEY_REQUIRED"


def test_paper_sealed_lane_end_to_end(
    db_client: TestClient,
    cleanup_queue: None,
    capfd: pytest.CaptureFixture[str],
    as_user: Callable[[str, str], list[tuple[Any, ...]]],
) -> None:
    sv = locked_syllabus()
    bp = blueprint_id(db_client)
    for who in ("iqac_1", "admin_1"):
        assert call(db_client, who, "GET", "/question-papers/blueprints").status_code == 403
    r = call(
        db_client,
        "faculty_a",
        "POST",
        f"/offerings/{OFFERING_A}/question-papers/generate",
        json={"syllabus_version_id": sv, "blueprint_id": bp},
    )
    assert r.status_code == 202, r.text
    ex = r.json()["job_id"]
    fake = PaperFake()
    status = run_worker(
        lambda d: process_paper_generate(
            d,
            execution_id=uuid.UUID(ex),
            offering_id=uuid.UUID(OFFERING_A),
            syllabus_version_id=uuid.UUID(sv),
            blueprint_id=uuid.UUID(bp),
            synthetic=True,
        ),
        fake,
    )
    assert status == "done"
    # round 1 drafts both parts; the tagger flags Part B Q2; only Part B is redrafted
    assert fake.calls == ["Part A", "Part B", "tag", "Part B", "tag"]
    paper_id = sql(
        "select id::text from exam.question_papers where workflow_execution_id = %s",
        ex,
        url=EXAM_URL,
    )[0][0]

    paper = call(db_client, "faculty_a", "GET", f"/question-papers/{paper_id}").json()
    assert paper["status"] == "draft" and paper["synthetic"] and paper["report"]["passed"]
    assert [q["marks"] for q in paper["questions"]] == [2, 2, 2, 2, 6, 6]  # from the blueprint
    assert paper["can_submit"]
    for who in ("faculty_b", "iqac_1", "admin_1"):
        assert call(db_client, who, "GET", f"/question-papers/{paper_id}").status_code == 404
    assert (
        call(db_client, "iqac_1", "GET", f"/offerings/{OFFERING_A}/question-papers").status_code
        == 403
    )

    # the owner edits; the server re-runs the blueprint checks (a duplicate fails them)
    qa, qb = paper["questions"][0], paper["questions"][1]
    bad = call(
        db_client,
        "faculty_a",
        "PUT",
        f"/question-papers/{paper_id}/questions",
        json={"questions": [{"id": qb["id"], "text": qa["text"]}]},
    ).json()
    assert not bad["report"]["passed"] and not bad["can_submit"]
    assert any(i["code"] == "DUPLICATE" for i in bad["report"]["issues"])
    assert (
        call(db_client, "faculty_a", "POST", f"/question-papers/{paper_id}/submit").status_code
        == 422
    )
    fixed = call(
        db_client,
        "faculty_a",
        "PUT",
        f"/question-papers/{paper_id}/questions",
        json={"questions": [{"id": qb["id"], "text": f"Explain a different idea {SENTINEL}"}]},
    ).json()
    assert fixed["report"]["passed"]
    assert (
        call(
            db_client,
            "hod_cse",
            "PUT",
            f"/question-papers/{paper_id}/questions",
            json={"questions": []},
        ).status_code
        == 403
    )

    # submit -> owner cannot approve -> HoD approves -> sealed render queued
    assert (
        call(db_client, "faculty_a", "POST", f"/question-papers/{paper_id}/submit").status_code
        == 200
    )
    assert (
        call(db_client, "faculty_a", "POST", f"/question-papers/{paper_id}/approve").status_code
        == 403
    )
    approved = call(db_client, "hod_cse", "POST", f"/question-papers/{paper_id}/approve")
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert (
        call(db_client, "faculty_a", "GET", f"/question-papers/{paper_id}/download").status_code
        == 409
    )
    jobs = queued("viit:paper_render", paper_id)
    assert len(jobs) == 1
    render_ex, version = jobs[0]
    assert (
        run_worker(
            lambda d: process_paper_render(
                d,
                entity_id=uuid.UUID(paper_id),
                entity_version=version,
                execution_id=uuid.UUID(render_ex),
            ),
            fake,
        )
        == "done"
    )

    # download: watermarked per user, logged, never cached
    for who, email in (("faculty_a", "faculty_a@viit.test"), ("hod_cse", "hod_cse@viit.test")):
        d = call(db_client, who, "GET", f"/question-papers/{paper_id}/download")
        assert d.status_code == 200, d.text
        assert d.headers["content-type"] == "application/pdf"
        assert d.headers["cache-control"] == "no-store"
        reader = PdfReader(io.BytesIO(d.content))
        text = reader.pages[0].extract_text()  # drawn into the page, not an annotation
        assert f"downloaded by {email}" in text and "download #" in text
        assert "/Annots" not in reader.pages[0]
    assert (
        call(db_client, "faculty_b", "GET", f"/question-papers/{paper_id}/download").status_code
        == 404
    )
    log_rows = sql(
        "select user_id::text from exam.download_log where paper_id = %s order by id",
        paper_id,
        url=EXAM_URL,
    )
    assert [r[0] for r in log_rows] == [FA, HOD]

    # release delivers nothing anywhere
    assert (
        call(db_client, "hod_cse", "POST", f"/question-papers/{paper_id}/release").status_code
        == 200
    )
    assert queued("viit:deliver_output", paper_id) == []

    # sealed lane: no paper text in ops tables, job args or logs; LLM calls kept as metadata
    calls = sql(
        "select sealed, response is null, prompt_name from ops.llm_calls where workflow_id = %s", ex
    )
    assert calls and all(s and no_response for s, no_response, _ in calls)
    assert {c[2] for c in calls} == {"question_paper_part", "question_tag"}
    for table in ("ops.llm_calls", "ops.workflow_executions"):
        hits = sql(f"select count(*) from {table} t where t::text like %s", f"%{SENTINEL}%")
        assert hits[0][0] == 0, table
    audit = as_user("admin_1", "select t::text from ops.audit_log t where t::text like '%paper%'")
    assert audit and not any(SENTINEL in r[0] for r in audit)  # the admin reads all audit rows
    assert (
        sql(
            "select count(*) from procrastinate.procrastinate_jobs j where j::text like %s",
            f"%{SENTINEL}%",
        )[0][0]
        == 0
    )
    out, err = capfd.readouterr()
    assert SENTINEL not in out and SENTINEL not in err


def test_worker_refuses_a_real_paper_on_a_free_key(
    db_client: TestClient, cleanup_queue: None
) -> None:
    """Enqueued straight into the database (bypassing the API guard): the worker parks it
    before any Gemini call."""
    sv = locked_syllabus()
    bp = blueprint_id(db_client)
    with psycopg.connect(TEST_DATABASE_URL) as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute(
            "select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": FA}),)
        )
        key = f"paper-real:{uuid.uuid4()}"
        row = conn.execute(
            "select execution_id from app.enqueue_job('viit:paper_generate', %s, %s, %s, %s, %s)",
            (
                OFFERING_A,
                json.dumps(
                    {
                        "offering_id": OFFERING_A,
                        "syllabus_version_id": sv,
                        "blueprint_id": bp,
                        "synthetic": "false",
                    }
                ),
                key,
                key,
                TEST_QUEUE,
            ),
        ).fetchone()
    assert row is not None
    ex = str(row[0])
    (args,) = sql(
        "select args from procrastinate.procrastinate_jobs where args->>'execution_id' = %s", ex
    )[0]
    fake = PaperFake()
    status = run_worker(
        lambda d: process_paper_generate(
            d,
            execution_id=uuid.UUID(ex),
            offering_id=uuid.UUID(args["offering_id"]),
            syllabus_version_id=uuid.UUID(args["syllabus_version_id"]),
            blueprint_id=uuid.UUID(args["blueprint_id"]),
            synthetic=args["synthetic"] == "true",  # exactly as the task parses it
        ),
        fake,
    )
    assert status == "needs_attention" and fake.calls == []
    assert sql(
        "select status::text, error_code from ops.workflow_executions where id = %s", ex
    ) == [("needs_attention", "REAL_PAPER_NEEDS_PAID_KEY")]
    assert sql("select count(*) from ops.llm_calls where workflow_id = %s", ex) == [(0,)]
