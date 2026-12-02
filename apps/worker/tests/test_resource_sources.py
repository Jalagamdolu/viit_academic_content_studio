"""Source clients against recorded (Wikipedia, arXiv, Open Library) and hand-made, documented-
shape (OpenAlex) responses; no network. Live smoke tests: RUN_LIVE_SOURCES=1."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from viit_schemas.resources import ResourceType, Source
from viit_worker.resources.sources import (
    ArxivClient,
    OpenAlexClient,
    OpenLibraryClient,
    SourceError,
    SourceQuotaError,
    WikipediaClient,
    clean_text,
)

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

FIX = Path(__file__).parent / "fixtures" / "resources"
UA = "VIIT-Content-Studio/0.1 (test)"


def transport(
    routes: dict[str, tuple[int, bytes]], seen: list[httpx.Request]
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        for prefix, (status, body) in routes.items():
            if str(request.url).startswith(prefix):
                return httpx.Response(status, content=body)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def fixture(name: str) -> bytes:
    return (FIX / name).read_bytes()


def search(client: Any, query: str = "AVL tree", limit: int = 5) -> Any:
    return asyncio.run(client.search(query, limit))


def test_clean_text_strips_markup_control_chars_and_caps_length() -> None:
    assert clean_text("<b>AVL</b> &amp; trees\x07\x1b[31m", 100) == "AVL & trees[31m"
    assert clean_text("x" * 50, 10) == "x" * 9 + "…"
    assert clean_text(None, 10) == ""


def test_wikipedia_recorded_response() -> None:
    seen: list[httpx.Request] = []
    client = WikipediaClient(
        user_agent=UA,
        interval_s=0,
        transport=transport(
            {"https://en.wikipedia.org/w/api.php": (200, fixture("wikipedia_search.json"))}, seen
        ),
    )
    results = search(client)
    assert results and results[0].title == "AVL tree"
    assert results[0].url == "https://en.wikipedia.org/wiki/AVL_tree"
    assert results[0].type == ResourceType.ARTICLE and results[0].source == Source.WIKIPEDIA
    assert "<span" not in results[0].description and results[0].licence == "CC BY-SA 4.0"
    assert seen[0].headers["user-agent"] == UA


def test_arxiv_recorded_response() -> None:
    seen: list[httpx.Request] = []
    client = ArxivClient(
        user_agent=UA,
        interval_s=0,
        transport=transport(
            {"https://export.arxiv.org/api/query": (200, fixture("arxiv_query.xml"))}, seen
        ),
    )
    results = search(client)
    assert len(results) == 3
    for r in results:
        assert r.type == ResourceType.PAPER
        assert r.url.startswith("https://arxiv.org/abs/") and not r.url.rstrip(
            "0123456789"
        ).endswith("v")
        assert r.title and "\n" not in r.title


def test_arxiv_refuses_xml_with_a_dtd() -> None:
    evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><feed xmlns="http://www.w3.org/2005/Atom"/>'
    client = ArxivClient(
        user_agent=UA,
        interval_s=0,
        transport=transport({"https://export.arxiv.org": (200, evil)}, []),
    )
    with pytest.raises(SourceError):
        search(client)


def test_openlibrary_recorded_response_keeps_only_readable_books() -> None:
    raw = json.loads(fixture("openlibrary_search.json"))
    readable = [d for d in raw["docs"] if d.get("ebook_access") in ("public", "borrowable")]
    client = OpenLibraryClient(
        user_agent=UA,
        interval_s=0,
        transport=transport(
            {"https://openlibrary.org/search.json": (200, fixture("openlibrary_search.json"))}, []
        ),
    )
    results = search(client)
    assert len(results) == len(readable)
    assert all(r.url.startswith("https://openlibrary.org/works/") for r in results)


def test_openalex_documented_shape_and_bearer_key() -> None:
    seen: list[httpx.Request] = []
    client = OpenAlexClient(
        "oa-key",
        user_agent=UA,
        interval_s=0,
        transport=transport(
            {"https://api.openalex.org/works": (200, fixture("openalex_works.json"))}, seen
        ),
    )
    results = search(client)
    assert [(r.type, r.url) for r in results] == [
        (ResourceType.PAPER, "https://example.org/landing/1"),
        (ResourceType.BOOK, "https://example.org/landing/book"),
    ]  # the dataset is skipped
    assert results[0].description == "AVL trees stay balanced."
    assert seen[0].headers["authorization"] == "Bearer oa-key" and "oa-key" not in str(seen[0].url)
    assert "is_oa:true" in seen[0].url.params["filter"]


def test_openalex_daily_budget_is_a_quota_error() -> None:
    client = OpenAlexClient(
        "k",
        user_agent=UA,
        interval_s=0,
        transport=transport({"https://api.openalex.org": (429, b'{"reason": "daily_budget"}')}, []),
    )
    with pytest.raises(SourceQuotaError):
        search(client)


# ---------------------------------------------------------------- live smoke (gated)
LIVE = os.environ.get("RUN_LIVE_SOURCES") == "1"


@pytest.mark.skipif(not LIVE, reason="live sources: set RUN_LIVE_SOURCES=1 (and an OpenAlex key)")
def test_live_sources_smoke() -> None:
    contact = os.environ.get("RESOURCES_CONTACT", "")
    ua = f"VIIT-Content-Studio/0.1 (live smoke; {contact})"
    clients: list[Any] = [
        WikipediaClient(user_agent=ua),
        ArxivClient(user_agent=ua),
        OpenLibraryClient(user_agent=ua),
    ]
    if os.environ.get("OPENALEX_API_KEY"):
        clients.append(OpenAlexClient(os.environ["OPENALEX_API_KEY"], user_agent=ua))
    for client in clients:
        results = search(client, "binary search tree", 3)
        assert results, client.source
        assert all(r.url.startswith("https://") for r in results)


def test_one_429_is_retried_after_retry_after_then_a_second_429_fails() -> None:
    calls: list[httpx.Request] = []
    answers = [httpx.Response(429, headers={"retry-after": "0"})]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if answers:
            return answers.pop(0)
        return httpx.Response(200, content=fixture("wikipedia_search.json"))

    client = WikipediaClient(user_agent=UA, interval_s=0, transport=httpx.MockTransport(handler))
    assert search(client)[0].title == "AVL tree" and len(calls) == 2  # retried once, fine

    calls.clear()

    def busy(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, headers={"retry-after": "0"})

    always = httpx.MockTransport(busy)
    client = WikipediaClient(user_agent=UA, interval_s=0, transport=always)
    with pytest.raises(SourceError, match="429"):
        search(client)
    assert len(calls) == 2  # one retry only
