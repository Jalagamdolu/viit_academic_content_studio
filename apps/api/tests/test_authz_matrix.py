"""authorize() decision matrix, generated from one table of cases.

Each row: (who, action, resource, expected). `who` names a user defined below.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from viit_api.auth import CurrentUser, Role, RoleGrant
from viit_api.authz import (
    RULES,
    Action,
    Kind,
    Resource,
    Scope,
    authorize,
    can_list,
    is_allowed,
)

CSE, ECE = uuid4(), uuid4()


def _user(*grants: tuple[Role, UUID | None]) -> CurrentUser:
    return CurrentUser(
        id=uuid4(),
        email="x@viit.test",
        grants=frozenset(RoleGrant(r, d) for r, d in grants),
    )


FACULTY_A = _user((Role.FACULTY, CSE))
FACULTY_B = _user((Role.FACULTY, ECE))
HOD_CSE = _user((Role.HOD, CSE), (Role.FACULTY, CSE))  # HoD who also teaches
HOD_ECE = _user((Role.HOD, ECE))
IQAC = _user((Role.IQAC, None))
ADMIN = _user((Role.ADMIN, None))
NO_ROLES = _user()
USERS = {
    "faculty_a": FACULTY_A,
    "faculty_b": FACULTY_B,
    "hod_cse": HOD_CSE,
    "hod_ece": HOD_ECE,
    "iqac": IQAC,
    "admin": ADMIN,
    "no_roles": NO_ROLES,
}

OFF_A = Resource(Kind.OFFERING, department_id=CSE, owner_id=FACULTY_A.id)
OFF_B = Resource(Kind.OFFERING, department_id=ECE, owner_id=FACULTY_B.id)
DRAFT_A = Resource(Kind.COURSE_CONTENT, department_id=CSE, owner_id=FACULTY_A.id, state="draft")
SUBMITTED_A = Resource(
    Kind.COURSE_CONTENT,
    department_id=CSE,
    owner_id=FACULTY_A.id,
    created_by=FACULTY_A.id,
    submitted_by=FACULTY_A.id,
    state="submitted",
)
SUBMITTED_BY_HOD = Resource(
    Kind.COURSE_CONTENT,
    department_id=CSE,
    owner_id=HOD_CSE.id,
    created_by=HOD_CSE.id,
    submitted_by=HOD_CSE.id,
    state="submitted",
)
HOD_OWN_DRAFT = Resource(Kind.COURSE_CONTENT, department_id=CSE, owner_id=HOD_CSE.id, state="draft")
EDITED_BY_HOD = Resource(
    Kind.COURSE_CONTENT,
    department_id=CSE,
    owner_id=FACULTY_A.id,
    created_by=FACULTY_A.id,
    submitted_by=FACULTY_A.id,
    edited_by=frozenset({FACULTY_A.id, HOD_CSE.id}),
    state="submitted",
)
JOB_A = Resource(Kind.JOB, department_id=CSE, owner_id=FACULTY_A.id)
EXAM_A = Resource(Kind.EXAM, department_id=CSE, owner_id=FACULTY_A.id, state="submitted")
EXAM_A_APPROVED = Resource(Kind.EXAM, department_id=CSE, owner_id=FACULTY_A.id, state="approved")
FILE_A = Resource(Kind.SOURCE_FILE, department_id=CSE, owner_id=FACULTY_A.id)
APPROVED_B = Resource(
    Kind.COURSE_CONTENT, department_id=ECE, owner_id=FACULTY_B.id, state="approved"
)
OUTPUT_DRAFT_A = Resource(Kind.OUTPUT, department_id=CSE, owner_id=FACULTY_A.id, state="draft")
OUTPUT_RELEASED_B = Resource(
    Kind.OUTPUT, department_id=ECE, owner_id=FACULTY_B.id, state="released"
)
DEPT = Resource(Kind.DEPARTMENT)
COURSE_CSE = Resource(Kind.COURSE, department_id=CSE)
COURSE_ECE = Resource(Kind.COURSE, department_id=ECE)
NEW_OFF_CSE = Resource(Kind.OFFERING, department_id=CSE)

A = Action
CASES: list[tuple[str, Action, Resource, bool]] = [
    # --- /me: any active user, only themselves
    *[(u, A.READ, Resource(Kind.ME, owner_id=USERS[u].id), True) for u in USERS],
    ("faculty_a", A.READ, Resource(Kind.ME, owner_id=FACULTY_B.id), False),
    # --- reference data: everyone reads, admin writes
    *[(u, A.READ, DEPT, True) for u in USERS],
    ("admin", A.CREATE, DEPT, True),
    ("admin", A.UPDATE, DEPT, True),
    ("admin", A.DELETE, DEPT, True),
    *[(u, A.CREATE, DEPT, False) for u in ("faculty_a", "hod_cse", "iqac", "no_roles")],
    ("hod_cse", A.DELETE, DEPT, False),
    ("admin", A.CREATE, Resource(Kind.TEMPLATE), True),
    ("hod_cse", A.CREATE, Resource(Kind.TEMPLATE), False),
    ("admin", A.UPDATE, Resource(Kind.CALENDAR), True),
    ("faculty_a", A.UPDATE, Resource(Kind.CALENDAR), False),
    # --- courses: admin anywhere, HoD in own department
    ("admin", A.CREATE, COURSE_ECE, True),
    ("hod_cse", A.CREATE, COURSE_CSE, True),
    ("hod_cse", A.CREATE, COURSE_ECE, False),
    ("hod_ece", A.UPDATE, COURSE_ECE, True),
    ("hod_ece", A.DELETE, COURSE_CSE, False),
    ("faculty_a", A.CREATE, COURSE_CSE, False),
    ("iqac", A.UPDATE, COURSE_CSE, False),
    # --- offerings
    ("faculty_a", A.READ, OFF_A, True),
    ("faculty_a", A.READ, OFF_B, False),
    ("faculty_b", A.READ, OFF_A, False),
    ("faculty_a", A.UPDATE, OFF_A, False),
    ("faculty_a", A.CREATE, NEW_OFF_CSE, False),
    ("hod_cse", A.READ, OFF_A, True),
    ("hod_cse", A.READ, OFF_B, False),
    ("hod_cse", A.CREATE, NEW_OFF_CSE, True),
    ("hod_ece", A.CREATE, NEW_OFF_CSE, False),
    ("hod_cse", A.UPDATE, OFF_A, True),
    ("hod_cse", A.DELETE, OFF_B, False),
    ("iqac", A.READ, OFF_B, True),
    ("iqac", A.UPDATE, OFF_B, False),
    ("admin", A.READ, OFF_B, True),
    ("admin", A.DELETE, OFF_A, True),
    ("no_roles", A.READ, OFF_A, False),
    # --- course content
    ("faculty_a", A.READ, DRAFT_A, True),
    ("faculty_a", A.UPDATE, DRAFT_A, True),
    ("faculty_a", A.SUBMIT, DRAFT_A, True),
    ("faculty_b", A.READ, DRAFT_A, False),
    ("faculty_b", A.UPDATE, DRAFT_A, False),
    ("hod_cse", A.READ, DRAFT_A, True),
    # separation of duties: department HoD reads and reviews, never edits
    ("hod_cse", A.CREATE, DRAFT_A, False),
    ("hod_cse", A.UPDATE, DRAFT_A, False),
    ("hod_cse", A.DELETE, DRAFT_A, False),
    ("hod_cse", A.SUBMIT, DRAFT_A, False),
    ("hod_cse", A.CONFIRM, DRAFT_A, False),
    ("hod_cse", A.COMMENT, DRAFT_A, True),
    # ...but writes where they are the assigned faculty
    ("hod_cse", A.UPDATE, HOD_OWN_DRAFT, True),
    ("hod_cse", A.CONFIRM, HOD_OWN_DRAFT, True),
    ("hod_ece", A.READ, DRAFT_A, False),
    ("faculty_a", A.CONFIRM, DRAFT_A, True),
    ("faculty_b", A.CONFIRM, DRAFT_A, False),
    ("iqac", A.READ, DRAFT_A, False),
    ("iqac", A.READ, APPROVED_B, True),
    ("iqac", A.UPDATE, APPROVED_B, False),
    ("admin", A.READ, DRAFT_A, False),
    ("admin", A.UPDATE, DRAFT_A, False),
    # --- approvals: HoD of the department, never their own work
    ("faculty_a", A.APPROVE, SUBMITTED_A, False),
    ("hod_cse", A.APPROVE, SUBMITTED_A, True),
    ("hod_cse", A.REQUEST_CHANGES, SUBMITTED_A, True),
    ("hod_cse", A.RELEASE, SUBMITTED_A, True),
    ("hod_ece", A.APPROVE, SUBMITTED_A, False),
    ("hod_cse", A.APPROVE, SUBMITTED_BY_HOD, False),  # no self-approval
    ("hod_cse", A.APPROVE, EDITED_BY_HOD, False),  # an editor cannot approve
    ("hod_cse", A.RELEASE, EDITED_BY_HOD, False),
    ("hod_cse", A.RELEASE, SUBMITTED_BY_HOD, False),
    ("hod_cse", A.REQUEST_CHANGES, SUBMITTED_BY_HOD, False),
    ("admin", A.APPROVE, SUBMITTED_A, False),
    ("iqac", A.APPROVE, SUBMITTED_A, False),
    # --- outputs
    ("faculty_a", A.READ, OUTPUT_DRAFT_A, True),
    ("iqac", A.READ, OUTPUT_DRAFT_A, False),
    ("iqac", A.READ, OUTPUT_RELEASED_B, True),
    ("hod_cse", A.READ, OUTPUT_RELEASED_B, False),
    ("admin", A.READ, OUTPUT_RELEASED_B, False),
    # --- jobs: owner and their HoD only
    ("faculty_a", A.READ, JOB_A, True),
    ("faculty_b", A.READ, JOB_A, False),
    ("hod_cse", A.READ, JOB_A, True),
    ("hod_ece", A.READ, JOB_A, False),
    ("admin", A.READ, JOB_A, False),
    ("iqac", A.READ, JOB_A, False),
    # --- question papers: owner + their HoD only; never IQAC or admin, even when approved
    ("faculty_a", A.READ, EXAM_A, True),
    ("faculty_a", A.UPDATE, EXAM_A, True),
    ("faculty_b", A.READ, EXAM_A, False),
    ("hod_cse", A.READ, EXAM_A, True),
    ("hod_cse", A.UPDATE, EXAM_A, False),
    ("hod_ece", A.READ, EXAM_A, False),
    ("iqac", A.READ, EXAM_A_APPROVED, False),
    ("admin", A.READ, EXAM_A_APPROVED, False),
    ("faculty_a", A.APPROVE, EXAM_A, False),
    ("hod_cse", A.APPROVE, EXAM_A, True),
    # --- resume a job stopped by the AI service: admin only (not even the owner)
    ("admin", A.RESUME, JOB_A, True),
    ("faculty_a", A.RESUME, JOB_A, False),
    ("hod_cse", A.RESUME, JOB_A, False),
    ("iqac", A.RESUME, JOB_A, False),
    # --- the uploaded file: owner only
    ("faculty_a", A.READ, FILE_A, True),
    ("hod_cse", A.READ, FILE_A, False),
    ("admin", A.READ, FILE_A, False),
    # --- people and audit
    ("admin", A.READ, Resource(Kind.AUDIT_LOG), True),
    ("hod_cse", A.READ, Resource(Kind.AUDIT_LOG), False),
    ("admin", A.CREATE, Resource(Kind.USER_ROLE), True),
    ("hod_cse", A.CREATE, Resource(Kind.USER_ROLE, department_id=CSE), False),
    ("hod_cse", A.READ, Resource(Kind.PROFILE, department_id=CSE), True),
    ("hod_cse", A.READ, Resource(Kind.PROFILE, department_id=ECE), False),
    ("faculty_a", A.READ, Resource(Kind.PROFILE, department_id=CSE), False),
    ("admin", A.UPDATE, Resource(Kind.PROFILE), True),
]


def _case_id(i: int, who: str, action: Action, resource: Resource, expected: bool) -> str:
    verdict = "allow" if expected else "deny"
    return f"{i:02d}-{who}-{action}-{resource.kind}-{verdict}"


@pytest.mark.parametrize(
    ("who", "action", "resource", "expected"),
    CASES,
    ids=[_case_id(i, *case) for i, case in enumerate(CASES)],
)
def test_authorize_matrix(who: str, action: Action, resource: Resource, expected: bool) -> None:
    user = USERS[who]
    assert is_allowed(user, action, resource) is expected
    if expected:
        authorize(user, action, resource)
    else:
        with pytest.raises(HTTPException) as exc:
            authorize(user, action, resource)
        assert exc.value.status_code == 403


def test_unknown_action_kind_pairs_are_denied() -> None:
    """Deny by default: a pair with no rule is denied even for admin."""
    assert not is_allowed(ADMIN, Action.SUBMIT, Resource(Kind.DEPARTMENT))
    assert not is_allowed(ADMIN, Action.DELETE, Resource(Kind.AUDIT_LOG))


def test_rule_table_invariants() -> None:
    for rule in RULES:
        # nobody may modify the audit log through the API
        assert not (rule.kind == Kind.AUDIT_LOG and rule.action != Action.READ)
        # approvals are always scoped to a department
        if rule.action in (Action.APPROVE, Action.RELEASE, Action.REQUEST_CHANGES):
            assert rule.role == Role.HOD and rule.scope == Scope.DEPARTMENT
        # admin never touches course content
        if rule.role == Role.ADMIN:
            assert rule.kind not in (Kind.COURSE_CONTENT, Kind.OUTPUT, Kind.SOURCE_FILE, Kind.EXAM)
        # question papers never reach IQAC (rule: IQAC reads approved course files only)
        if rule.role == Role.IQAC:
            assert rule.kind != Kind.EXAM
            # jobs: only the operational "resume", never reading them
            assert rule.kind != Kind.JOB or rule.action == Action.RESUME
        # HoD department scope never includes content edits
        if rule.role == Role.HOD and rule.kind == Kind.COURSE_CONTENT:
            assert rule.action not in (
                Action.CREATE,
                Action.UPDATE,
                Action.DELETE,
                Action.SUBMIT,
                Action.CONFIRM,
            )


def test_can_list() -> None:
    assert can_list(NO_ROLES, Kind.DEPARTMENT)
    assert not can_list(NO_ROLES, Kind.OFFERING)
    assert can_list(FACULTY_A, Kind.OFFERING)
    assert not can_list(FACULTY_A, Kind.AUDIT_LOG)
