"""Small shared types. Placeholder."""

from enum import StrEnum


class DraftStatus(StrEnum):
    """Lifecycle of every generated artefact (rule 2: nothing leaves draft without a human)."""

    DRAFT = "draft"
    FACULTY_CONFIRMED = "faculty_confirmed"
    HOD_APPROVED = "hod_approved"
    REJECTED = "rejected"
