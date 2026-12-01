"""The access rule table shared by the API (authorize) and the worker (re-checks before acting).

One explicit table: (role, action, resource kind) -> scope. Deny by default.
The database enforces the same rules with RLS as a backstop.

Scopes
  ANY            no further condition
  SELF           the resource is the user themself
  DEPARTMENT     resource.department_id is one of the user's departments for that role
  OWN            the user is the resource owner (assigned faculty of the offering, or the
                 user who requested a job)
  APPROVED_ONLY  the resource is in a final state (approved/released, confirmed/locked)

Separation of duties
  * Course content is written only by the offering's assigned faculty (a HoD writes only
    where they are the assigned faculty, through the FACULTY rules).
  * At department level a HoD reads, comments, requests changes, approves and releases.
  * APPROVE / REQUEST_CHANGES / RELEASE are denied when the user owns, created, submitted
    or edited the resource, whatever their roles.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID


class Role(StrEnum):
    FACULTY = "faculty"
    HOD = "hod"
    IQAC = "iqac"
    ADMIN = "admin"  # the VIIT technical owner


@dataclass(frozen=True)
class RoleGrant:
    role: Role
    department_id: UUID | None = None


@dataclass(frozen=True)
class Principal:
    """A signed-in, active user with their role grants."""

    id: UUID
    email: str
    full_name: str = ""
    grants: frozenset[RoleGrant] = field(default_factory=frozenset)

    @property
    def roles(self) -> frozenset[Role]:
        return frozenset(g.role for g in self.grants)

    def has_role(self, role: Role) -> bool:
        return role in self.roles

    def departments_for(self, role: Role) -> frozenset[UUID]:
        return frozenset(
            g.department_id for g in self.grants if g.role == role and g.department_id is not None
        )


class Action(StrEnum):
    READ = "read"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    SUBMIT = "submit"
    CONFIRM = "confirm"
    COMMENT = "comment"
    APPROVE = "approve"
    REQUEST_CHANGES = "request_changes"
    RELEASE = "release"
    RESUME = "resume"  # requeue a job stopped by the AI service


class Kind(StrEnum):
    ME = "me"
    DEPARTMENT = "department"
    COURSE = "course"
    OFFERING = "offering"
    PROFILE = "profile"
    USER_ROLE = "user_role"
    CALENDAR = "calendar"
    TEMPLATE = "template"
    COURSE_CONTENT = "course_content"  # source docs, syllabus, units, topics, COs, CO-PO, plans
    SOURCE_FILE = "source_file"  # the uploaded file itself (signed URL)
    JOB = "job"  # a workflow execution
    OUTPUT = "output"  # rendered DOCX/PDF versions
    EXAM = "exam"  # question papers (sealed lane): owner faculty + their HoD only
    AUDIT_LOG = "audit_log"


class Scope(StrEnum):
    ANY = "any"
    SELF = "self"
    DEPARTMENT = "department"
    OWN = "own"
    APPROVED_ONLY = "approved_only"


FINAL_STATES = frozenset({"approved", "released", "confirmed", "locked"})
APPROVAL_ACTIONS = frozenset({Action.APPROVE, Action.REQUEST_CHANGES, Action.RELEASE})


@dataclass(frozen=True)
class Resource:
    kind: Kind
    id: UUID | None = None
    department_id: UUID | None = None
    owner_id: UUID | None = None  # assigned faculty / job requester / the user for SELF
    created_by: UUID | None = None
    submitted_by: UUID | None = None
    edited_by: frozenset[UUID] = frozenset()
    state: str | None = None


@dataclass(frozen=True)
class Rule:
    role: Role | None  # None = any active, signed-in user
    action: Action
    kind: Kind
    scope: Scope


A, K, S, R = Action, Kind, Scope, Role
_CRUD = (A.CREATE, A.UPDATE, A.DELETE)


def _rules() -> tuple[Rule, ...]:
    rules: list[Rule] = [
        # everyone who is signed in and active
        Rule(None, A.READ, K.ME, S.SELF),
        Rule(None, A.READ, K.DEPARTMENT, S.ANY),
        Rule(None, A.READ, K.COURSE, S.ANY),
        Rule(None, A.READ, K.CALENDAR, S.ANY),
        Rule(None, A.READ, K.TEMPLATE, S.ANY),
        # admin: people, reference data and structure; never course content
        Rule(R.ADMIN, A.READ, K.OFFERING, S.ANY),
        Rule(R.ADMIN, A.READ, K.PROFILE, S.ANY),
        Rule(R.ADMIN, A.UPDATE, K.PROFILE, S.ANY),
        Rule(R.ADMIN, A.READ, K.USER_ROLE, S.ANY),
        Rule(R.ADMIN, A.READ, K.AUDIT_LOG, S.ANY),
        # admin may requeue a job the AI service stopped (quota/unavailable); it sees only
        # ids, status and the course code (app.resumable_jobs), never the job's content
        Rule(R.ADMIN, A.RESUME, K.JOB, S.ANY),
        # hod: department-level oversight, no content edits
        Rule(R.HOD, A.READ, K.OFFERING, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.PROFILE, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.USER_ROLE, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.COMMENT, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.REQUEST_CHANGES, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.APPROVE, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.RELEASE, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.OUTPUT, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.JOB, S.DEPARTMENT),
        # question papers: HoD reads/reviews in the department (never IQAC or admin)
        Rule(R.HOD, A.READ, K.EXAM, S.DEPARTMENT),
        Rule(R.HOD, A.REQUEST_CHANGES, K.EXAM, S.DEPARTMENT),
        Rule(R.HOD, A.APPROVE, K.EXAM, S.DEPARTMENT),
        Rule(R.HOD, A.RELEASE, K.EXAM, S.DEPARTMENT),
        # faculty: their own offerings and everything under them
        Rule(R.FACULTY, A.READ, K.OFFERING, S.OWN),
        Rule(R.FACULTY, A.READ, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.CREATE, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.UPDATE, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.DELETE, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.SUBMIT, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.CONFIRM, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.COMMENT, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.READ, K.SOURCE_FILE, S.OWN),
        Rule(R.FACULTY, A.READ, K.OUTPUT, S.OWN),
        Rule(R.FACULTY, A.READ, K.JOB, S.OWN),
        Rule(R.FACULTY, A.READ, K.EXAM, S.OWN),
        Rule(R.FACULTY, A.CREATE, K.EXAM, S.OWN),
        Rule(R.FACULTY, A.UPDATE, K.EXAM, S.OWN),
        Rule(R.FACULTY, A.SUBMIT, K.EXAM, S.OWN),
        # iqac: read-only, final states only
        Rule(R.IQAC, A.READ, K.OFFERING, S.ANY),
        Rule(R.IQAC, A.READ, K.COURSE_CONTENT, S.APPROVED_ONLY),
        Rule(R.IQAC, A.READ, K.OUTPUT, S.APPROVED_ONLY),
    ]
    for kind in (K.DEPARTMENT, K.COURSE, K.OFFERING, K.USER_ROLE, K.CALENDAR, K.TEMPLATE):
        rules += [Rule(R.ADMIN, action, kind, S.ANY) for action in _CRUD]
    for kind in (K.COURSE, K.OFFERING):
        rules += [Rule(R.HOD, action, kind, S.DEPARTMENT) for action in _CRUD]
    return tuple(rules)


RULES: tuple[Rule, ...] = _rules()


def _scope_ok(user: Principal, rule: Rule, resource: Resource) -> bool:
    match rule.scope:
        case Scope.ANY:
            return True
        case Scope.SELF:
            return resource.owner_id == user.id
        case Scope.OWN:
            return resource.owner_id is not None and resource.owner_id == user.id
        case Scope.DEPARTMENT:
            return (
                rule.role is not None
                and resource.department_id is not None
                and resource.department_id in user.departments_for(rule.role)
            )
        case Scope.APPROVED_ONLY:
            return resource.state in FINAL_STATES
    return False  # pragma: no cover


def _has_a_hand_in(user: Principal, resource: Resource) -> bool:
    return (
        user.id in {resource.owner_id, resource.created_by, resource.submitted_by}
        or user.id in resource.edited_by
    )


def is_allowed(user: Principal, action: Action, resource: Resource) -> bool:
    """Pure decision function (no exceptions)."""
    if action in APPROVAL_ACTIONS and _has_a_hand_in(user, resource):
        return False
    for rule in RULES:
        if rule.action != action or rule.kind != resource.kind:
            continue
        if rule.role is not None and not user.has_role(rule.role):
            continue
        if _scope_ok(user, rule, resource):
            return True
    return False


def can_list(user: Principal, kind: Kind) -> bool:
    """True if some rule could let the user read resources of this kind."""
    return any(
        r.action == Action.READ and r.kind == kind and (r.role is None or user.has_role(r.role))
        for r in RULES
    )
