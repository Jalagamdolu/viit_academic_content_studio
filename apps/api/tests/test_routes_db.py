"""End-to-end API tests against the seeded local database (401/403/200 per route + RLS).

Needs `npx supabase db start` (or `db reset`). Skipped if the database is unreachable,
unless REQUIRE_DB=1.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from .conftest import (
    COURSE_CSE,
    COURSE_ECE,
    DEPT_CSE,
    DEPT_ECE,
    OFFERING_A,
    OFFERING_B,
    REGULATION,
    USERS,
    headers_for,
    unique,
)

AsUser = Callable[[str, str], list[tuple[Any, ...]]]


def call(client: TestClient, user: str, method: str, path: str, **kwargs: Any) -> Any:
    return client.request(method, path, headers=headers_for(user), **kwargs)


# ---------------------------------------------------------------- /me
@pytest.mark.parametrize(
    ("user", "expected_roles"),
    [
        ("faculty_a", {("faculty", "TST-CSE")}),
        ("faculty_b", {("faculty", "TST-ECE")}),
        ("hod_cse", {("hod", "TST-CSE"), ("faculty", "TST-CSE")}),
        ("hod_ece", {("hod", "TST-ECE")}),
        ("iqac_1", {("iqac", None)}),
        ("admin_1", {("admin", None)}),
    ],
)
def test_me_returns_profile_and_roles(
    db_client: TestClient, user: str, expected_roles: set[tuple[str, str | None]]
) -> None:
    response = call(db_client, user, "GET", "/me")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == USERS[user][0]
    assert body["email"] == USERS[user][1]
    assert {(r["role"], r["department_code"]) for r in body["roles"]} == expected_roles


def test_inactive_user_is_403(db_client: TestClient) -> None:
    response = call(db_client, "inactive_1", "GET", "/me")
    assert response.status_code == 403
    assert "inactive" in response.json()["detail"]


def test_wrong_domain_is_403(db_client: TestClient) -> None:
    assert call(db_client, "outsider_1", "GET", "/me").status_code == 403


def test_token_for_unknown_user_is_403(db_client: TestClient) -> None:
    from .conftest import make_token

    token = make_token("a0000000-0000-4000-8000-0000000000ee", "ghost@viit.test")
    response = db_client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


# ---------------------------------------------------------------- departments
def test_departments_read_by_everyone(db_client: TestClient) -> None:
    for user in ("faculty_a", "hod_ece", "iqac_1", "admin_1"):
        response = call(db_client, user, "GET", "/departments")
        assert response.status_code == 200
        assert {DEPT_CSE, DEPT_ECE} <= {d["id"] for d in response.json()}


@pytest.mark.parametrize("user", ["faculty_a", "hod_cse", "iqac_1"])
def test_departments_write_is_admin_only(db_client: TestClient, user: str) -> None:
    body = {"code": unique("X"), "name": "Nope"}
    assert call(db_client, user, "POST", "/departments", json=body).status_code == 403
    assert (
        call(db_client, user, "PATCH", f"/departments/{DEPT_CSE}", json={"name": "x"}).status_code
        == 403
    )
    assert call(db_client, user, "DELETE", f"/departments/{DEPT_CSE}").status_code == 403


def test_admin_department_crud_with_audit(db_client: TestClient, as_user: AsUser) -> None:
    code = unique("TST-TMP")
    created = db_client.post(
        "/departments",
        json={"code": code, "name": "Temporary (Test)"},
        headers={**headers_for("admin_1"), "X-Request-ID": "test-dept-create"},
    )
    assert created.status_code == 201
    dept_id = created.json()["id"]

    updated = call(
        db_client, "admin_1", "PATCH", f"/departments/{dept_id}", json={"name": "Renamed"}
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Renamed"

    assert call(db_client, "admin_1", "DELETE", f"/departments/{dept_id}").status_code == 204
    assert (
        call(
            db_client, "admin_1", "PATCH", f"/departments/{dept_id}", json={"name": "x"}
        ).status_code
        == 404
    )

    rows = as_user(
        "admin_1",
        "select action, correlation_id, actor_id::text from ops.audit_log "
        f"where entity_id = '{dept_id}' order by id",
    )
    assert [r[0] for r in rows] == ["department.create", "department.update", "department.delete"]
    assert rows[0][1] == "test-dept-create"
    assert {r[2] for r in rows} == {USERS["admin_1"][0]}


def test_duplicate_department_code_is_409(db_client: TestClient) -> None:
    response = call(
        db_client, "admin_1", "POST", "/departments", json={"code": "TST-CSE", "name": "Dup"}
    )
    assert response.status_code == 409


# ---------------------------------------------------------------- courses
@pytest.fixture
def temp_course(db_client: TestClient) -> Iterator[dict[str, Any]]:
    body = {
        "department_id": DEPT_CSE,
        "regulation_id": REGULATION,
        "code": unique("TC"),
        "title": "Temp",
    }
    response = call(db_client, "hod_cse", "POST", "/courses", json=body)
    assert response.status_code == 201
    course = response.json()
    yield course
    call(db_client, "admin_1", "DELETE", f"/courses/{course['id']}")


def test_courses_read_by_everyone(db_client: TestClient) -> None:
    for user in ("faculty_a", "iqac_1"):
        response = call(db_client, user, "GET", "/courses")
        assert response.status_code == 200
        assert {COURSE_CSE, COURSE_ECE} <= {c["id"] for c in response.json()}


def test_hod_manages_courses_in_own_department_only(
    db_client: TestClient, temp_course: dict[str, Any]
) -> None:
    ece_body = {
        "department_id": DEPT_ECE,
        "regulation_id": REGULATION,
        "code": unique("TC"),
        "title": "x",
    }
    assert call(db_client, "hod_cse", "POST", "/courses", json=ece_body).status_code == 403
    assert (
        call(
            db_client, "hod_cse", "PATCH", f"/courses/{temp_course['id']}", json={"title": "New"}
        ).status_code
        == 200
    )
    assert (
        call(
            db_client, "hod_ece", "PATCH", f"/courses/{temp_course['id']}", json={"title": "x"}
        ).status_code
        == 403
    )
    assert call(db_client, "hod_ece", "DELETE", f"/courses/{temp_course['id']}").status_code == 403
    assert (
        call(
            db_client, "faculty_a", "PATCH", f"/courses/{temp_course['id']}", json={"title": "x"}
        ).status_code
        == 403
    )
    assert call(db_client, "iqac_1", "DELETE", f"/courses/{temp_course['id']}").status_code == 403
    assert call(db_client, "hod_cse", "DELETE", f"/courses/{temp_course['id']}").status_code == 204


@pytest.mark.parametrize("user", ["faculty_a", "iqac_1"])
def test_courses_create_forbidden(db_client: TestClient, user: str) -> None:
    body = {
        "department_id": DEPT_CSE,
        "regulation_id": REGULATION,
        "code": unique("TC"),
        "title": "x",
    }
    assert call(db_client, user, "POST", "/courses", json=body).status_code == 403


# ---------------------------------------------------------------- offerings
@pytest.mark.parametrize(
    ("user", "expected"),
    [
        ("faculty_a", {OFFERING_A}),
        ("faculty_b", {OFFERING_B}),
        ("hod_cse", {OFFERING_A}),
        ("hod_ece", {OFFERING_B}),
        ("iqac_1", {OFFERING_A, OFFERING_B}),
        ("admin_1", {OFFERING_A, OFFERING_B}),
    ],
)
def test_offerings_list_is_scoped(db_client: TestClient, user: str, expected: set[str]) -> None:
    response = call(db_client, user, "GET", "/offerings")
    assert response.status_code == 200
    seeded = {o["id"] for o in response.json()} & {OFFERING_A, OFFERING_B}
    assert seeded == expected


@pytest.mark.parametrize(
    ("user", "offering", "status"),
    [
        ("faculty_a", OFFERING_A, 200),
        ("faculty_a", OFFERING_B, 404),  # invisible, not merely forbidden
        ("faculty_b", OFFERING_A, 404),
        ("hod_cse", OFFERING_B, 404),
        ("hod_ece", OFFERING_B, 200),
        ("iqac_1", OFFERING_B, 200),
        ("admin_1", OFFERING_A, 200),
    ],
)
def test_offering_get(db_client: TestClient, user: str, offering: str, status: int) -> None:
    assert call(db_client, user, "GET", f"/offerings/{offering}").status_code == status


def test_offering_lifecycle_and_permissions(db_client: TestClient, as_user: AsUser) -> None:
    body = {
        "course_id": COURSE_CSE,
        "academic_year": "2026-27",
        "semester": 3,
        "section": unique("S")[-4:],
    }
    assert call(db_client, "faculty_a", "POST", "/offerings", json=body).status_code == 403
    assert call(db_client, "hod_ece", "POST", "/offerings", json=body).status_code == 403
    assert call(db_client, "iqac_1", "POST", "/offerings", json=body).status_code == 403

    created = call(
        db_client,
        "hod_cse",
        "POST",
        "/offerings",
        json={**body, "faculty_id": USERS["faculty_a"][0]},
    )
    assert created.status_code == 201
    off_id = created.json()["id"]
    assert created.json()["department_id"] == DEPT_CSE

    # the assigned faculty can now see it but not edit it
    assert call(db_client, "faculty_a", "GET", f"/offerings/{off_id}").status_code == 200
    assert (
        call(
            db_client, "faculty_a", "PATCH", f"/offerings/{off_id}", json={"section": "Z"}
        ).status_code
        == 403
    )
    assert call(db_client, "faculty_a", "DELETE", f"/offerings/{off_id}").status_code == 403
    assert (
        call(
            db_client, "hod_ece", "PATCH", f"/offerings/{off_id}", json={"section": "Z"}
        ).status_code
        == 404
    )

    assert (
        call(
            db_client,
            "hod_cse",
            "PATCH",
            f"/offerings/{off_id}",
            json={"faculty_id": USERS["hod_cse"][0]},
        ).status_code
        == 200
    )
    assert call(db_client, "faculty_a", "GET", f"/offerings/{off_id}").status_code == 404
    assert call(db_client, "hod_cse", "DELETE", f"/offerings/{off_id}").status_code == 204

    actions = [
        r[0]
        for r in as_user(
            "admin_1", f"select action from ops.audit_log where entity_id = '{off_id}' order by id"
        )
    ]
    assert actions == ["offering.create", "offering.update", "offering.delete"]


def test_offering_with_unknown_course_is_422(db_client: TestClient) -> None:
    body = {
        "course_id": "c1000000-0000-4000-8000-0000000000ff",
        "academic_year": "2026-27",
        "semester": 3,
        "section": "Q",
    }
    assert call(db_client, "admin_1", "POST", "/offerings", json=body).status_code == 422


def test_failed_write_leaves_no_audit_row(db_client: TestClient, as_user: AsUser) -> None:
    before = as_user("admin_1", "select count(*) from ops.audit_log")[0][0]
    call(db_client, "faculty_a", "POST", "/departments", json={"code": unique("X"), "name": "x"})
    call(db_client, "admin_1", "POST", "/departments", json={"code": "TST-CSE", "name": "dup"})
    after = as_user("admin_1", "select count(*) from ops.audit_log")[0][0]
    assert after == before
