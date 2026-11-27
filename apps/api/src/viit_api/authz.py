"""The single authorisation check every route calls: authorize(user, action, resource).

One explicit rule table: (role, action, resource kind) -> scope. Deny by default.
The database enforces the same rules with RLS as a backstop.

Scopes
  ANY            no further condition
  SELF           the resource is the user themself
  DEPARTMENT     resource.department_id is one of the user's departments for that role
  OWN            the user is the resource owner (faculty of the offering)
  APPROVED_ONLY  the resource is in a final state (approved/released, confirmed/locked)

Global rule: no self-approval. APPROVE / REQUEST_CHANGES / RELEASE are denied when the
user owns, created or submitted the resource, whatever their roles.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from viit_api.auth import CurrentUser, Role, forbidden


class Action(StrEnum):
    READ = "read"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    SUBMIT = "submit"
    APPROVE = "approve"
    REQUEST_CHANGES = "request_changes"
    RELEASE = "release"


class Kind(StrEnum):
    ME = "me"
    DEPARTMENT = "department"
    COURSE = "course"
    OFFERING = "offering"
    PROFILE = "profile"
    USER_ROLE = "user_role"
    CALENDAR = "calendar"
    TEMPLATE = "template"
    COURSE_CONTENT = "course_content"  # syllabus, units, topics, COs, CO-PO, lesson plans
    OUTPUT = "output"  # rendered DOCX/PDF versions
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
    owner_id: UUID | None = None  # faculty of the offering / the user for SELF
    created_by: UUID | None = None
    submitted_by: UUID | None = None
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
        # hod: their department(s)
        Rule(R.HOD, A.READ, K.OFFERING, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.PROFILE, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.USER_ROLE, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.CREATE, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.UPDATE, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.SUBMIT, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.APPROVE, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.REQUEST_CHANGES, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.RELEASE, K.COURSE_CONTENT, S.DEPARTMENT),
        Rule(R.HOD, A.READ, K.OUTPUT, S.DEPARTMENT),
        # faculty: their own offerings and everything under them
        Rule(R.FACULTY, A.READ, K.OFFERING, S.OWN),
        Rule(R.FACULTY, A.READ, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.CREATE, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.UPDATE, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.DELETE, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.SUBMIT, K.COURSE_CONTENT, S.OWN),
        Rule(R.FACULTY, A.READ, K.OUTPUT, S.OWN),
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


def _scope_ok(user: CurrentUser, rule: Rule, resource: Resource) -> bool:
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


def _is_self_approval(user: CurrentUser, resource: Resource) -> bool:
    return user.id in {resource.owner_id, resource.created_by, resource.submitted_by}


def is_allowed(user: CurrentUser, action: Action, resource: Resource) -> bool:
    """Pure decision function (no exceptions); used by authorize() and the tests."""
    if action in APPROVAL_ACTIONS and _is_self_approval(user, resource):
        return False
    for rule in RULES:
        if rule.action != action or rule.kind != resource.kind:
            continue
        if rule.role is not None and not user.has_role(rule.role):
            continue
        if _scope_ok(user, rule, resource):
            return True
    return False


def can_list(user: CurrentUser, kind: Kind) -> bool:
    """True if some rule could let the user read resources of this kind.

    List endpoints call this first, let RLS narrow the rows, then check each row
    with is_allowed().
    """
    return any(
        r.action == Action.READ and r.kind == kind and (r.role is None or user.has_role(r.role))
        for r in RULES
    )


def authorize(user: CurrentUser, action: Action, resource: Resource) -> None:
    """Raise 403 unless `user` may perform `action` on `resource`."""
    if not is_allowed(user, action, resource):
        raise forbidden()


def authorize_list(user: CurrentUser, kind: Kind) -> None:
    if not can_list(user, kind):
        raise forbidden()
