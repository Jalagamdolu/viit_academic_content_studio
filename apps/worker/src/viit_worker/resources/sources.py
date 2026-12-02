"""Free resource sources (docs/resources.md). Each returns Candidates whose URLs come from
the provider's structured response, never from a model.

| source      | endpoint                                  | free limit (checked 2026-11-30)        |
|-------------|-------------------------------------------|----------------------------------------|
| OpenAlex    | /works (open-access only)                 | free key: $1/day (~1,000 searches)     |
| Wikipedia   | Action API list=search                    | 200 req/min with an identifying UA     |
| arXiv       | export.arxiv.org/api/query                | 1 request every 3 s                    |
| Open Library| /search.json (public/borrowable e-books)  | 3 req/s with UA + contact              |
| catalogue   | app.resource_catalogue (admin rows)       | no external calls                      |

Provider text (titles, descriptions, abstracts) is UNTRUSTED: `clean_text` strips HTML and
control characters and caps the length before it is stored or shown to a model.
"""

from __future__ import annotations

import asyncio
import html
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import date
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from psycopg_pool import AsyncConnectionPool
from viit_schemas.resources import Candidate, ResourceType, Source

MAX_RESPONSE_BYTES = 2_000_000
TITLE_MAX = 300
DESCRIPTION_MAX = 1_000
_TAGS = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


class SourceError(RuntimeError):
    """A source could not answer (network, 5xx, malformed). Try again later."""


class SourceQuotaError(SourceError):
    """The source's free quota for today is used up."""


def clean_text(value: Any, limit: int) -> str:
    """Untrusted provider text -> plain, single-spaced, printable, at most `limit` chars."""
    if not value:
        return ""
    text = html.unescape(_TAGS.sub(" ", str(value)))
    text = "".join(ch for ch in text if ch in "\n\t " or unicodedata.category(ch)[0] not in ("C",))
    text = _SPACE.sub(" ", text).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


class Throttle:
    """Minimum interval between requests to one source."""

    def __init__(self, interval_s: float) -> None:
        self._interval = interval_s
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            at = max(now, self._next)
            self._next = at + self._interval
        if at > now:
            await asyncio.sleep(at - now)

    def slow_down(self) -> None:
        """After a 429: half the pace for the rest of this client's life (at most 1 per 4 s)."""
        self._interval = min(max(self._interval * 2, 1.0), 4.0)


class SourceClient(Protocol):
    source: Source

    async def search(self, query: str, limit: int) -> list[Candidate]: ...


class _Http:
    def __init__(
        self,
        *,
        user_agent: str,
        interval_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        self._ua = user_agent
        self._throttle = Throttle(interval_s)
        self._transport = transport
        self._timeout = timeout_s

    async def _get(
        self, url: str, params: dict[str, Any], headers: dict[str, str] | None = None
    ) -> httpx.Response:
        """GET with the source's pace; one HTTP 429 (not a daily budget) slows the source down
        and is retried once after Retry-After (default 5 s, at most 10 s). Connecting gets 5 s,
        so a dead source fails fast."""
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
            trust_env=False,
            headers={"User-Agent": self._ua, **(headers or {})},
        ) as client:
            for attempt in range(2):
                await self._throttle.wait()
                try:
                    response = await client.get(url, params=params)
                except httpx.HTTPError as exc:
                    raise SourceError(f"{type(exc).__name__}") from exc
                if (
                    attempt == 0
                    and response.status_code == 429
                    and "daily_budget" not in response.text[:2000]
                ):
                    self._throttle.slow_down()
                    await asyncio.sleep(_retry_after(response.headers.get("retry-after")))
                    continue
                break
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise SourceError("response too large")
        return response


def _retry_after(value: str | None) -> float:
    try:
        return min(max(float(value or 5.0), 0.0), 10.0)
    except ValueError:
        return 5.0


# ---------------------------------------------------------------- OpenAlex (open access only)
OPENALEX_TYPES = {
    "book": ResourceType.BOOK,
    "book-chapter": ResourceType.BOOK,
    "article": ResourceType.PAPER,
    "preprint": ResourceType.PAPER,
    "review": ResourceType.PAPER,
}


def _abstract(inverted: dict[str, list[int]] | None) -> str:
    if not inverted:
        return ""
    positions = [(p, word) for word, ps in inverted.items() for p in ps]
    return " ".join(word for _, word in sorted(positions))


class OpenAlexClient(_Http):
    source = Source.OPENALEX
    API = "https://api.openalex.org/works"

    def __init__(self, api_key: str = "", **kw: Any) -> None:
        super().__init__(interval_s=kw.pop("interval_s", 0.15), **kw)
        self._key = api_key

    async def search(self, query: str, limit: int) -> list[Candidate]:
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        response = await self._get(
            self.API,
            {
                "search": query,
                "filter": "is_oa:true,language:en",
                "per_page": min(limit, 25),
                "select": "id,display_name,doi,type,publication_year,language,open_access,"
                "best_oa_location,authorships,abstract_inverted_index",
            },
            headers=headers,
        )
        if response.status_code == 429 and "daily_budget" in response.text:
            raise SourceQuotaError("openalex daily budget spent")
        if response.status_code >= 400:
            raise SourceError(f"openalex HTTP {response.status_code}")
        out = []
        for w in response.json().get("results", []):
            kind = OPENALEX_TYPES.get(str(w.get("type")))
            best = w.get("best_oa_location") or {}
            url = best.get("landing_page_url") or (w.get("open_access") or {}).get("oa_url")
            if kind is None or not url or not str(url).startswith(("http://", "https://")):
                continue
            authors = ", ".join(
                a.get("author", {}).get("display_name", "")
                for a in (w.get("authorships") or [])[:3]
            )
            out.append(
                Candidate(
                    source=Source.OPENALEX,
                    external_id=str(w.get("id", "")).rsplit("/", 1)[-1],
                    url=str(url),
                    type=kind,
                    title=clean_text(w.get("display_name"), TITLE_MAX),
                    description=clean_text(
                        _abstract(w.get("abstract_inverted_index")), DESCRIPTION_MAX
                    ),
                    author=clean_text(authors, 200),
                    language=w.get("language"),
                    published=_date(f"{w['publication_year']}-01-01")
                    if w.get("publication_year")
                    else None,
                    licence=best.get("license"),
                    query=query,
                )
            )
        return out


# ---------------------------------------------------------------- Wikipedia (English)
class WikipediaClient(_Http):
    source = Source.WIKIPEDIA
    # Wikimedia allows an unidentified client ~10 searches a minute (HTTP 429 after that,
    # seen 2 Dec 2026): 2 topic searches per unit keep a 5-unit run at 10. RESOURCES_CONTACT
    # (an identified User-Agent) is the real fix.
    queries_per_unit = 2
    API = "https://en.wikipedia.org/w/api.php"

    def __init__(self, **kw: Any) -> None:
        super().__init__(interval_s=kw.pop("interval_s", 1.0), **kw)  # 1 req/s (429 seen at 2.5/s)

    async def search(self, query: str, limit: int) -> list[Candidate]:
        response = await self._get(
            self.API,
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": min(limit, 10),
                "srprop": "snippet",
                "format": "json",
                "formatversion": 2,
            },
        )
        if response.status_code >= 400:
            raise SourceError(f"wikipedia HTTP {response.status_code}")
        out = []
        for page in response.json().get("query", {}).get("search", []):
            title = str(page.get("title", ""))
            out.append(
                Candidate(
                    source=Source.WIKIPEDIA,
                    external_id=str(page.get("pageid")),
                    url="https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_")),
                    type=ResourceType.ARTICLE,
                    title=clean_text(title, TITLE_MAX),
                    description=clean_text(page.get("snippet"), DESCRIPTION_MAX),
                    author="Wikipedia",
                    language="en",
                    licence="CC BY-SA 4.0",
                    query=query,
                )
            )
        return out


# ---------------------------------------------------------------- arXiv
_ATOM = {"a": "http://www.w3.org/2005/Atom"}


class ArxivClient(_Http):
    source = Source.ARXIV
    API = "https://export.arxiv.org/api/query"

    def __init__(self, **kw: Any) -> None:
        super().__init__(interval_s=kw.pop("interval_s", 3.1), **kw)  # 1 request / 3 s

    async def search(self, query: str, limit: int) -> list[Candidate]:
        response = await self._get(
            self.API,
            {"search_query": f'all:"{query}"', "start": 0, "max_results": min(limit, 10)},
        )
        if response.status_code >= 400:
            raise SourceError(f"arxiv HTTP {response.status_code}")
        if b"<!DOCTYPE" in response.content or b"<!ENTITY" in response.content:
            raise SourceError("arxiv: unexpected DTD")  # never expand entities
        try:
            root = ET.fromstring(response.content)  # noqa: S314 - size-capped, DTD refused
        except ET.ParseError as exc:
            raise SourceError("arxiv: malformed XML") from exc
        out = []
        for entry in root.findall("a:entry", _ATOM):
            raw_id = entry.findtext("a:id", default="", namespaces=_ATOM)
            arxiv_id = re.sub(r"v\d+$", "", raw_id.rsplit("/abs/", 1)[-1])
            if not arxiv_id:
                continue
            authors = ", ".join(
                (a.findtext("a:name", default="", namespaces=_ATOM) or "")
                for a in entry.findall("a:author", _ATOM)[:3]
            )
            out.append(
                Candidate(
                    source=Source.ARXIV,
                    external_id=arxiv_id,
                    url=f"https://arxiv.org/abs/{arxiv_id}",
                    type=ResourceType.PAPER,
                    title=clean_text(
                        entry.findtext("a:title", default="", namespaces=_ATOM), TITLE_MAX
                    ),
                    description=clean_text(
                        entry.findtext("a:summary", default="", namespaces=_ATOM), DESCRIPTION_MAX
                    ),
                    author=clean_text(authors, 200),
                    language="en",
                    published=_date(entry.findtext("a:published", default="", namespaces=_ATOM)),
                    query=query,
                )
            )
        return out


# ---------------------------------------------------------------- Open Library
class OpenLibraryClient(_Http):
    source = Source.OPENLIBRARY
    API = "https://openlibrary.org/search.json"
    READABLE = frozenset({"public", "borrowable"})  # free to read (borrowable needs a login)

    def __init__(self, **kw: Any) -> None:
        super().__init__(interval_s=kw.pop("interval_s", 0.4), **kw)  # <= 3 req/s

    async def search(self, query: str, limit: int) -> list[Candidate]:
        response = await self._get(
            self.API,
            {
                "q": query,
                "limit": min(limit * 3, 30),
                "fields": "key,title,author_name,first_publish_year,language,ebook_access",
            },
        )
        if response.status_code >= 400:
            raise SourceError(f"openlibrary HTTP {response.status_code}")
        out = []
        for doc in response.json().get("docs", []):
            if doc.get("ebook_access") not in self.READABLE or not str(
                doc.get("key", "")
            ).startswith("/works/"):
                continue
            langs = doc.get("language") or []
            out.append(
                Candidate(
                    source=Source.OPENLIBRARY,
                    external_id=str(doc["key"]),
                    url=f"https://openlibrary.org{doc['key']}",
                    type=ResourceType.BOOK,
                    title=clean_text(doc.get("title"), TITLE_MAX),
                    author=clean_text(", ".join((doc.get("author_name") or [])[:3]), 200),
                    language="en" if "eng" in langs else (langs[0][:2] if langs else None),
                    published=_date(f"{doc['first_publish_year']}-01-01")
                    if doc.get("first_publish_year")
                    else None,
                    licence=None,
                    query=query,
                )
            )
            if len(out) >= limit:
                break
        return out


# ---------------------------------------------------------------- admin catalogue
class CatalogueSource:
    """Seeded rows (supabase/seed/app.resource_catalogue.csv: NPTEL/SWAYAM/OCW/OpenStax
    course pages): no external calls. Like every candidate, they are link-checked before
    anyone sees them; rows already found broken/blocked are skipped."""

    source = Source.CATALOGUE

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def search(self, query: str, limit: int) -> list[Candidate]:
        words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2]
        if not words:
            return []
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "select id::text, url, type::text, title, publisher, language, licence "
                "from app.resource_catalogue where link_status in ('unchecked', 'ok') and ("
                "exists (select 1 from unnest(keywords) k where lower(k) = any(%s)) "
                "or lower(title) like any(%s)) order by title limit %s",
                (words, [f"%{w}%" for w in words], limit),
            )
            rows = await cur.fetchall()
        return [
            Candidate(
                source=Source.CATALOGUE,
                external_id=r[0],
                url=r[1],
                type=ResourceType(r[2]),
                title=clean_text(r[3], TITLE_MAX),
                author=clean_text(r[4], 200),
                language=r[5],
                licence=r[6],
                query=query,
            )
            for r in rows
        ]
