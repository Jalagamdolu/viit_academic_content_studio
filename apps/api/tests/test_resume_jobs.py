"""Admin resume of jobs stopped by the AI service: same Procrastinate row back to todo."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
from fastapi.testclient import TestClient

from .conftest import TEST_QUEUE, WORKER_TEST_URL, headers_for
from .test_module1_api import call, cleanup_queue, locked_syllabus

__all__ = ["cleanup_queue"]


def worker_sql(query: str, *params: object) -> list[tuple[object, ...]]:
    with psycopg.connect(WORKER_TEST_URL, options="-c search_path=procrastinate") as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if cur.description else []


def park(execution_id: str, error_code: str, queue_status: str = "succeeded") -> int:
    """What the worker leaves behind for a parked job (the task returned normally)."""
    worker_sql(
        "update ops.workflow_executions set status = 'needs_attention', error_code = %s, "
        "ended_at = now() where id = %s",
        error_code,
        execution_id,
    )
    ((job_id,),) = worker_sql(
        "select job_id from ops.workflow_executions where id = %s", execution_id
    )
    worker_sql("update procrastinate.procrastinate_jobs set status = 'doing' where id = %s", job_id)
    worker_sql(
        "update procrastinate.procrastinate_jobs set status = %s, attempts = 1 where id = %s",
        queue_status,
        job_id,
    )
    assert isinstance(job_id, int)
    return job_id


def suggest_job(client: TestClient) -> str:
    sv = locked_syllabus()
    r = call(client, "faculty_a", "POST", f"/syllabus-versions/{sv}/co-po/suggest")
    assert r.status_code == 202
    return str(r.json()["job_id"])


def test_admin_resumes_a_parked_job_as_the_same_queue_row(
    db_client: TestClient,
    cleanup_queue: None,
    as_user: Callable[[str, str], list[tuple[Any, ...]]],
) -> None:
    ex = suggest_job(db_client)
    job_id = park(ex, "LLM_QUOTA_EXHAUSTED")

    listed = call(db_client, "admin_1", "GET", "/jobs/resumable").json()
    mine = [j for j in listed if j["execution_id"] == ex]
    assert len(mine) == 1
    assert mine[0]["queue_status"] == "succeeded" and mine[0]["course_code"]
    assert set(mine[0]) == {
        "execution_id",
        "graph",
        "status",
        "error_code",
        "ended_at",
        "course_code",
        "section",
        "requested_by_name",
        "queue_status",
    }  # no content

    for user in ("faculty_a", "hod_cse", "iqac_1"):
        assert call(db_client, user, "GET", "/jobs/resumable").status_code == 403
        assert call(db_client, user, "POST", f"/jobs/{ex}/resume").status_code == 403

    r = call(db_client, "admin_1", "POST", f"/jobs/{ex}/resume")
    assert r.status_code == 200, r.text
    assert r.json() == {"job_id": ex, "status": "queued"}

    # the SAME queue row is back to todo with fresh attempts; args (execution id) unchanged
    rows = worker_sql(
        "select id, status::text, attempts, queue_name, args->>'execution_id' "
        "from procrastinate.procrastinate_jobs where id = %s",
        job_id,
    )
    assert rows == [(job_id, "todo", 0, TEST_QUEUE, ex)]
    assert worker_sql(
        "select status, error_code from ops.workflow_executions where id = %s", ex
    ) == [("queued", None)]
    assert worker_sql(
        "select count(*) from procrastinate.procrastinate_jobs where args->>'execution_id' = %s",
        ex,
    ) == [(1,)]  # no second job
    audit = as_user(
        "admin_1",
        "select actor_id::text, details->>'queue_job_id' from ops.audit_log "
        f"where action = 'job.resume' and entity_id = '{ex}'",
    )
    assert audit == [("a0000000-0000-4000-8000-000000000006", str(job_id))]

    # resuming twice is refused: it is queued now
    assert call(db_client, "admin_1", "POST", f"/jobs/{ex}/resume").status_code == 409
    assert [
        j
        for j in call(db_client, "admin_1", "GET", "/jobs/resumable").json()
        if j["execution_id"] == ex
    ] == []


def test_unavailable_failed_job_can_be_resumed(
    db_client: TestClient,
    cleanup_queue: None,
) -> None:
    ex = suggest_job(db_client)
    worker_sql("update ops.workflow_executions set status = 'failed' where id = %s", ex)
    park(ex, "LLM_UNAVAILABLE", queue_status="failed")
    worker_sql("update ops.workflow_executions set status = 'failed' where id = %s", ex)
    assert call(db_client, "admin_1", "POST", f"/jobs/{ex}/resume").status_code == 200


def test_other_failures_cannot_be_resumed(
    db_client: TestClient,
    cleanup_queue: None,
) -> None:
    ex = suggest_job(db_client)
    park(ex, "INVALID_RESPONSE")
    r = call(db_client, "admin_1", "POST", f"/jobs/{ex}/resume")
    assert r.status_code == 409
    assert "INVALID_RESPONSE" not in r.text  # safe, fixed message
    assert worker_sql(
        "select status, error_code from ops.workflow_executions where id = %s", ex
    ) == [("needs_attention", "INVALID_RESPONSE")]


def test_unknown_job_is_404(db_client: TestClient) -> None:
    r = db_client.post(
        "/jobs/00000000-0000-4000-8000-000000000000/resume", headers=headers_for("admin_1")
    )
    assert r.status_code == 404


def test_admin_closes_a_stopped_job_keeping_its_history(
    db_client: TestClient,
    cleanup_queue: None,
    as_user: Callable[[str, str], list[tuple[Any, ...]]],
) -> None:
    ex = suggest_job(db_client)
    job_id = park(ex, "LLM_QUOTA_EXHAUSTED")
    for user in ("faculty_a", "hod_cse", "iqac_1"):
        assert call(db_client, user, "POST", f"/jobs/{ex}/close").status_code == 403
    r = call(db_client, "admin_1", "POST", f"/jobs/{ex}/close")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert worker_sql(
        "select status, error_code, ended_at is not null from ops.workflow_executions "
        "where id = %s",
        ex,
    ) == [("cancelled", "LLM_QUOTA_EXHAUSTED", True)]  # status change only
    assert worker_sql(
        "select status::text from procrastinate.procrastinate_jobs where id = %s", job_id
    ) == [("succeeded",)]  # queue row untouched
    assert [
        j
        for j in call(db_client, "admin_1", "GET", "/jobs/resumable").json()
        if j["execution_id"] == ex
    ] == []
    assert as_user(
        "admin_1",
        f"select count(*) from ops.audit_log where action = 'job.close' and entity_id = '{ex}'",
    ) == [(1,)]
    # closed: it can be neither closed again nor resumed
    assert call(db_client, "admin_1", "POST", f"/jobs/{ex}/close").status_code == 409
    assert call(db_client, "admin_1", "POST", f"/jobs/{ex}/resume").status_code == 409


def test_other_failures_cannot_be_closed(db_client: TestClient, cleanup_queue: None) -> None:
    ex = suggest_job(db_client)
    park(ex, "INVALID_RESPONSE")
    assert call(db_client, "admin_1", "POST", f"/jobs/{ex}/close").status_code == 409
    r = db_client.post(
        "/jobs/00000000-0000-4000-8000-000000000000/close", headers=headers_for("admin_1")
    )
    assert r.status_code == 404
