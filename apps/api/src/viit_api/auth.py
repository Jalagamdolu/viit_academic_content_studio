"""Supabase JWT verification and role loading.

TODO(phase-2): verify the JWT (Supabase signing keys), reject non-VIIT domains
(ALLOWED_EMAIL_DOMAIN), and load the user's roles (faculty, hod, iqac, admin)
from the `app` schema.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Role(StrEnum):
    FACULTY = "faculty"
    HOD = "hod"
    IQAC = "iqac"
    ADMIN = "admin"  # the VIIT technical owner


@dataclass(frozen=True)
class CurrentUser:
    user_id: str
    email: str
    roles: frozenset[Role] = field(default_factory=frozenset)
    department_ids: frozenset[str] = field(default_factory=frozenset)
