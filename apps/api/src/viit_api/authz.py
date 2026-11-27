"""The single authorisation check every route calls.

Deny by default. Rules (to implement in Phase 2):
- faculty: create/edit their own courses and drafts
- hod: approve for their own department
- iqac: read approved course files only (never question papers)
- admin: system administration
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, status

from viit_api.auth import CurrentUser


@dataclass(frozen=True)
class Resource:
    kind: str
    id: str | None = None
    department_id: str | None = None
    owner_id: str | None = None


def authorize(user: CurrentUser, action: str, resource: Resource) -> None:
    """Raise 403 unless `user` may perform `action` on `resource`. Denies everything for now."""
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorised")
