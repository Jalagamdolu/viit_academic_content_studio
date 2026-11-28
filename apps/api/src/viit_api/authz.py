"""The single authorisation check every route calls: authorize(user, action, resource).

The rule table itself lives in `viit_core.access` so the worker applies the same rules
before acting on a job. This module adds the HTTP behaviour (403).
"""

from __future__ import annotations

from viit_core.access import (
    APPROVAL_ACTIONS,
    FINAL_STATES,
    RULES,
    Action,
    Kind,
    Principal,
    Resource,
    Rule,
    Scope,
    can_list,
    is_allowed,
)

from viit_api.auth import forbidden

__all__ = [
    "APPROVAL_ACTIONS",
    "FINAL_STATES",
    "RULES",
    "Action",
    "Kind",
    "Resource",
    "Rule",
    "Scope",
    "authorize",
    "authorize_list",
    "can_list",
    "is_allowed",
]


def authorize(user: Principal, action: Action, resource: Resource) -> None:
    """Raise 403 unless `user` may perform `action` on `resource`."""
    if not is_allowed(user, action, resource):
        raise forbidden()


def authorize_list(user: Principal, kind: Kind) -> None:
    if not can_list(user, kind):
        raise forbidden()
