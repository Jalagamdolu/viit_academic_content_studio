"""Syllabus extraction task end to end, with a FAKE Gemini client (no network, no key).

Uses the seeded local database (`npx supabase db reset`): the upload is created the way
the API does it (as faculty_a through app.enqueue_syllabus_extract), then the task runs
with the worker's real role (worker_app), an in-memory Storage and a fake Gotenberg.
Skipped when the database is unreachable unless REQUIRE_DB=1.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import uuid
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from viit_core.config import Settings
from viit_core.db import create_pool
from viit_core.storage import InMemoryStorage
from viit_llm.errors import TransientTransportError
from viit_llm.llm import LlmClient
from viit_llm.store import PostgresCallStore
from viit_llm.transport import FakeTransport
from viit_worker.deps import WorkerDeps
from viit_worker.tasks.syllabus import MAX_JOB_ATTEMPTS, RetryableJobError, process_syllabus_extract

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).parent / "fixtures"
DATASET = ROOT / "evals" / "datasets" / "syllabus_extraction"
API_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://api_app:api-app-local-only@127.0.0.1:54322/postgres"
)
WORKER_URL = os.environ.get(
    "TEST_WORKER_DATABASE_URL",
    "postgresql://worker_app:worker-app-local-only@127.0.0.1:54322/postgres",
)
FACULTY_A = "a0000000-0000-4000-8000-000000000001"
FACULTY_B = "a0000000-0000-4000-8000-000000000002"
OFFERING_A = "e0000000-0000-4000-8000-000000000001"
BUCKET = "course-files"
# Jobs created by these tests go to their own queue, so a running worker (which only
# listens to its configured queue) never picks them up.
TEST_QUEUE = f"test_worker_{uuid.uuid4().hex[:12]}"
PDF = (DATASET / "syn_ds" / "syllabus.pdf").read_bytes()
DOCX = (DATASET / "syn_ds" / "syllabus.docx").read_bytes()


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"gemini_{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def db() -> None:
    try:
        psycopg.connect(WORKER_URL, connect_timeout=2).close()
    except psycopg.Error:
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail("database not reachable")
        pytest.skip("local Supabase database not running")


class FakeConverter:
    def __init__(self) -> None:
        self.calls = 0

    async def docx_to_pdf(self, data: bytes) -> bytes:
        self.calls += 1
        assert data.startswith(b"PK")
        return PDF


def upload_as(user: str, data: bytes, mime: str) -> tuple[uuid.UUID, uuid.UUID, int]:
    """What the API does: insert source_documents + enqueue, as the user (RLS applies)."""
    doc_id = uuid.uuid4()
    ext = "pdf" if mime == "application/pdf" else "docx"
    digest = hashlib.sha256(data + doc_id.bytes).hexdigest()  # unique per test run
    with psycopg.connect(API_URL) as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute(
            "select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": user}),)
        )
        conn.execute(
            "insert into app.source_documents (id, offering_id, storage_path, sha256, mime, "
            "size_bytes, uploaded_by) values (%s, %s, %s, %s, %s, %s, %s)",
            (doc_id, OFFERING_A, f"{OFFERING_A}/{doc_id}.{ext}", digest, mime, len(data), user),
        )
        row = conn.execute(
            "select execution_id, job_id from app.enqueue_job('viit:syllabus_extract', "
            "%s, %s, %s, %s, %s, %s)",
            (
                OFFERING_A,
                json.dumps({"source_document_id": str(doc_id)}),
                f"syllabus_extract:{doc_id}",
                f"test:{doc_id}",
                TEST_QUEUE,
                doc_id,
            ),
        ).fetchone()
    assert row is not None
    return doc_id, row[0], row[1]


def reassign_requester(execution_id: uuid.UUID, user: str) -> None:
    """Simulate the requester losing access (e.g. offering reassigned): test-only setup."""
    with psycopg.connect(WORKER_URL) as conn:
        conn.execute(
            "update ops.workflow_executions set requested_by = %s where id = %s",
            (user, execution_id),
        )


def run_async[T](
    make: Callable[[WorkerDeps], Awaitable[T]], script: list[Any], **kw: Any
) -> tuple[T | BaseException, dict[str, Any]]:
    """Build real deps (worker_app pool) with fakes for Gemini/Storage/Gotenberg and run."""
    storage: InMemoryStorage = kw.pop("storage")
    converter = kw.pop("converter", FakeConverter())

    async def go() -> tuple[T | BaseException, dict[str, Any]]:
        pool = create_pool(WORKER_URL, min_size=1, max_size=2)
        await pool.open()
        transport = FakeTransport(script=list(script))
        deps = WorkerDeps(
            settings=Settings(
                gemini_model_extraction="fake-model",
                gemini_model_extraction_fallback="",
                job_timeout_s=30,
                job_queue=TEST_QUEUE,
            ),
            pool=pool,
            storage=storage,
            converter=converter,
            llm=LlmClient(
                transport=transport,
                store=PostgresCallStore(pool),
                run_token_budget=100_000,
                sleep=_no_sleep,
            ),
        )
        try:
            result: T | BaseException = await make(deps)
        except Exception as exc:  # returned so the test can assert on it
            result = exc
        finally:
            await pool.close()
        return result, {"transport": transport, "converter": converter}

    return asyncio.run(go())


async def _no_sleep(_: float) -> None:
    return None


def query(sql: str, *params: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(WORKER_URL) as conn:
        return conn.execute(sql, params).fetchall()


@pytest.fixture
def cleanup_jobs() -> Iterator[list[int]]:
    """Remove the Procrastinate jobs these tests queue (so a running worker ignores them)."""
    job_ids: list[int] = []
    yield job_ids
    with psycopg.connect(WORKER_URL, options="-c search_path=procrastinate") as conn:
        conn.execute("delete from procrastinate_jobs where id = any(%s)", (job_ids,))
        conn.execute(
            "update ops.workflow_executions set status = 'cancelled' "
            "where job_id = any(%s) and status = 'queued'",
            (job_ids,),
        )


def test_valid_pdf_extracts_to_draft_and_is_done(db: None, cleanup_jobs: list[int]) -> None:
    doc_id, ex_id, job_id = upload_as(FACULTY_A, PDF, "application/pdf")
    cleanup_jobs.append(job_id)
    storage = InMemoryStorage()
    asyncio.run(storage.upload(BUCKET, f"{OFFERING_A}/{doc_id}.pdf", PDF, "application/pdf"))

    status, fakes = run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=0),
        [fixture("valid")],
        storage=storage,
    )
    assert status == "done"
    assert len(fakes["transport"].calls) == 1

    [(st, err, result, attempts)] = query(
        "select status, error_code, result, attempts from ops.workflow_executions where id = %s",
        ex_id,
    )
    assert (st, err, attempts) == ("done", None, 1)
    version_id = result["syllabus_version_id"]
    [(vstatus, report, call_id, created_by, edited)] = query(
        "select status, validation_report, llm_call_id, created_by::text, edited_by "
        "from app.syllabus_versions where id = %s",
        version_id,
    )
    assert vstatus == "draft" and report["passed"] is True and report["issues"] == []
    assert created_by == FACULTY_A and edited == []  # drafted by AI, nobody has edited yet
    assert (
        query("select count(*) from app.units where syllabus_version_id = %s", version_id)[0][0]
        == 5
    )
    assert (
        query(
            "select count(*) from app.topics t join app.units u on u.id = t.unit_id "
            "where u.syllabus_version_id = %s",
            version_id,
        )[0][0]
        == 15
    )
    assert (
        query(
            "select count(*) from app.course_outcomes where syllabus_version_id = %s", version_id
        )[0][0]
        == 5
    )
    [(model, pname, pver, valid, tokens, cost, sealed)] = query(
        "select model, prompt_name, prompt_version, schema_valid, "
        "input_tokens + output_tokens + thinking_tokens, cost_usd, sealed "
        "from ops.llm_calls where id = %s",
        call_id,
    )
    assert (model, pname, pver, valid, sealed) == (
        "fake-model",
        "syllabus_extraction",
        "v1",
        True,
        False,
    )
    assert tokens == 1250 and float(cost) > 0
    [(parse, scanned, pages)] = query(
        "select parse_status, is_scanned, page_count from app.source_documents where id = %s",
        doc_id,
    )
    assert (parse, scanned, pages) == ("parsed", False, 1)


def test_partial_response_needs_attention_but_draft_is_saved(
    db: None, cleanup_jobs: list[int]
) -> None:
    doc_id, ex_id, job_id = upload_as(FACULTY_A, PDF, "application/pdf")
    cleanup_jobs.append(job_id)
    storage = InMemoryStorage()
    asyncio.run(storage.upload(BUCKET, f"{OFFERING_A}/{doc_id}.pdf", PDF, "application/pdf"))

    status, _ = run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=0),
        [fixture("partial")],
        storage=storage,
    )
    assert status == "needs_attention"
    [(result,)] = query("select result from ops.workflow_executions where id = %s", ex_id)
    assert result["errors"] == 11  # one TOPIC_HOURS_MISSING per topic
    [(report,)] = query(
        "select validation_report from app.syllabus_versions where id = %s",
        result["syllabus_version_id"],
    )
    codes = {i["code"] for i in report["issues"]}
    assert "TOPIC_HOURS_MISSING" in codes and report["passed"] is False


def test_invalid_output_twice_fails_without_a_draft(db: None, cleanup_jobs: list[int]) -> None:
    doc_id, ex_id, job_id = upload_as(FACULTY_A, PDF, "application/pdf")
    cleanup_jobs.append(job_id)
    storage = InMemoryStorage()
    asyncio.run(storage.upload(BUCKET, f"{OFFERING_A}/{doc_id}.pdf", PDF, "application/pdf"))
    bad = json.dumps(fixture("invalid"))

    status, fakes = run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=0),
        [bad, bad],
        storage=storage,
    )
    assert status == "failed"
    assert len(fakes["transport"].calls) == 2  # asked, then re-asked once
    assert query("select status, error_code from ops.workflow_executions where id = %s", ex_id) == [
        ("failed", "LLM_INVALID_JSON")
    ]
    assert (
        query("select count(*) from app.syllabus_versions where workflow_execution_id = %s", ex_id)[
            0
        ][0]
        == 0
    )
    assert query("select parse_status from app.source_documents where id = %s", doc_id) == [
        ("failed",)
    ]


def test_transient_failure_is_retried_then_fails_on_last_attempt(
    db: None, cleanup_jobs: list[int]
) -> None:
    doc_id, ex_id, job_id = upload_as(FACULTY_A, PDF, "application/pdf")
    cleanup_jobs.append(job_id)
    storage = InMemoryStorage()
    asyncio.run(storage.upload(BUCKET, f"{OFFERING_A}/{doc_id}.pdf", PDF, "application/pdf"))
    down = [TransientTransportError(503)] * 4

    first, _ = run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=0), down, storage=storage
    )
    assert isinstance(first, RetryableJobError)
    assert query("select status, error_code from ops.workflow_executions where id = %s", ex_id) == [
        ("queued", "LLM_UNAVAILABLE")
    ]
    last, _ = run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=MAX_JOB_ATTEMPTS - 1),
        down,
        storage=storage,
    )
    assert last == "failed"


def test_retry_after_a_crash_reuses_the_llm_call_and_the_draft(
    db: None, cleanup_jobs: list[int]
) -> None:
    doc_id, ex_id, job_id = upload_as(FACULTY_A, PDF, "application/pdf")
    cleanup_jobs.append(job_id)
    storage = InMemoryStorage()
    asyncio.run(storage.upload(BUCKET, f"{OFFERING_A}/{doc_id}.pdf", PDF, "application/pdf"))
    run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=0),
        [fixture("valid")],
        storage=storage,
    )
    # Run again (as if the worker died after saving but before acking the job).
    status, fakes = run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=1), [], storage=storage
    )
    assert status == "done"
    assert fakes["transport"].calls == []  # no second Gemini call
    assert (
        query("select count(*) from app.syllabus_versions where workflow_execution_id = %s", ex_id)[
            0
        ][0]
        == 1
    )
    assert query("select count(*) from ops.llm_calls where workflow_id = %s", ex_id)[0][0] == 1


def test_docx_is_converted_to_pdf_first(db: None, cleanup_jobs: list[int]) -> None:
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    doc_id, ex_id, job_id = upload_as(FACULTY_A, DOCX, mime)
    cleanup_jobs.append(job_id)
    storage = InMemoryStorage()
    asyncio.run(storage.upload(BUCKET, f"{OFFERING_A}/{doc_id}.docx", DOCX, mime))
    converter = FakeConverter()

    status, fakes = run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=0),
        [fixture("valid")],
        storage=storage,
        converter=converter,
    )
    assert status == "done" and converter.calls == 1
    pdf_path = f"{OFFERING_A}/{doc_id}.converted.pdf"
    assert (BUCKET, pdf_path) in storage.objects  # converted copy stored
    assert (BUCKET, f"{OFFERING_A}/{doc_id}.docx") in storage.objects  # original kept
    assert query("select pdf_storage_path from app.source_documents where id = %s", doc_id) == [
        (pdf_path,)
    ]
    assert fakes["transport"].calls[0]["files"] == 1


def test_requester_without_access_is_refused_before_any_ai_call(
    db: None, cleanup_jobs: list[int]
) -> None:
    doc_id, ex_id, job_id = upload_as(FACULTY_A, PDF, "application/pdf")
    cleanup_jobs.append(job_id)
    reassign_requester(ex_id, FACULTY_B)
    storage = InMemoryStorage()
    asyncio.run(storage.upload(BUCKET, f"{OFFERING_A}/{doc_id}.pdf", PDF, "application/pdf"))

    status, fakes = run_async(
        lambda d: process_syllabus_extract(d, doc_id, ex_id, job_attempts=0),
        [fixture("valid")],
        storage=storage,
    )
    assert status == "failed" and fakes["transport"].calls == []
    assert query("select error_code from ops.workflow_executions where id = %s", ex_id) == [
        ("NOT_AUTHORIZED",)
    ]


def test_enqueue_is_idempotent_and_refuses_other_faculty(db: None, cleanup_jobs: list[int]) -> None:
    doc_id, ex_id, job_id = upload_as(FACULTY_A, PDF, "application/pdf")
    cleanup_jobs.append(job_id)
    with psycopg.connect(API_URL) as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute(
            "select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": FACULTY_A}),)
        )
        again = conn.execute(
            "select execution_id, job_id, created from app.enqueue_job("
            "'viit:syllabus_extract', %s, '{}', %s, %s, %s, %s)",
            (OFFERING_A, f"syllabus_extract:{doc_id}", f"test:{doc_id}", TEST_QUEUE, doc_id),
        ).fetchone()
    assert again == (ex_id, job_id, False)
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        psycopg.connect(API_URL) as conn,
        conn.transaction(),
    ):
        conn.execute("set local role authenticated")
        conn.execute(
            "select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": FACULTY_B}),)
        )
        conn.execute(
            "select * from app.enqueue_job('viit:syllabus_extract', %s, '{}', %s, %s, %s, %s)",
            (OFFERING_A, "x", "other-key", TEST_QUEUE, doc_id),
        )
