"""Module 4 (course resource curator): shared types.

A Candidate is what a source API returned for a query: every URL comes from a provider's
structured response (or the admin-maintained catalogue, or a faculty member), never from
a model. Link status is decided by the link checker (viit_worker.resources.linkcheck).
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class ResourceType(StrEnum):
    VIDEO = "video"
    BOOK = "book"
    NOTES = "notes"
    ARTICLE = "article"
    PAPER = "paper"
    COURSE = "course"


TEXT_TYPES = frozenset({ResourceType.BOOK, ResourceType.NOTES, ResourceType.ARTICLE})


class Source(StrEnum):
    YOUTUBE = "youtube"
    OPENALEX = "openalex"
    WIKIPEDIA = "wikipedia"
    ARXIV = "arxiv"
    OPENLIBRARY = "openlibrary"
    CATALOGUE = "catalogue"
    FACULTY = "faculty"


class LinkStatus(StrEnum):
    UNCHECKED = "unchecked"
    OK = "ok"
    BROKEN = "broken"  # 4xx/5xx after redirects
    BLOCKED = "blocked"  # refused by the SSRF guard (never fetched)
    UNREACHABLE = "unreachable"  # DNS failure, timeout, connection error, 429
    ROBOTS_DISALLOWED = "robots_disallowed"  # robots.txt forbids our user agent
    GONE = "gone"  # provider says it no longer exists / is private (YouTube)


class Candidate(BaseModel):
    """One resource found by a source. Provider text is UNTRUSTED data."""

    source: Source
    external_id: str  # video id, OpenAlex id, Wikipedia page id, arXiv id, OL key, ...
    url: str
    type: ResourceType
    title: str
    description: str = ""
    author: str = ""  # channel / authors / publisher
    language: str | None = None  # ISO 639-1 when the provider says
    duration_s: int | None = None  # videos
    published: date | None = None
    licence: str | None = None
    query: str = ""  # the query that found it (for traceability)


class LinkResult(BaseModel):
    status: LinkStatus
    http_status: int | None = None
    final_url: str | None = None
    reason: str = ""  # short, no page content
    hops: int = 0
    checked_at: datetime = Field(default_factory=lambda: datetime.now().astimezone())
