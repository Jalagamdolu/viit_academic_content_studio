"""Free resource sources (docs/resources.md). Each returns Candidates whose URLs come from
the provider's structured response, never from a model.

| source      | endpoint                                  | free limit (checked 2026-11-30)        |
|-------------|-------------------------------------------|----------------------------------------|
| YouTube     | search.list + videos.list (Data API v3)   | search: 100 calls/day; videos: 1 unit  |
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
from dataclasses import dataclass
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
    """The source's free quota for today is used up (e.g. YouTube quotaExceeded)."""


def clean_text(value: Any, limit: int) -> str:
    """Untrusted provider text -> plain, single-spaced, printable, at most `limit` chars."""
    if not value:
        return ""
    text = html.unescape(_TAGS.sub(" ", str(value)))
    text = "".join(ch for ch in text if ch in "\n\t " or unicodedata.category(ch)[0] not in ("C",))
    text = _SPACE.sub(" ", text).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def iso_duration_s(value: str | None) -> int | None:
    """YouTube's ISO 8601 duration (PT1H2M3S) -> seconds."""
    m = _DURATION.match(value or "")
    if not m:
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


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
        await self._throttle.wait()
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=self._timeout,
            trust_env=False,
            headers={"User-Agent": self._ua, **(headers or {})},
        ) as client:
            try:
                response = await client.get(url, params=params)
            except httpx.HTTPError as exc:
                raise SourceError(f"{type(exc).__name__}") from exc
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise SourceError("response too large")
        return response


# ---------------------------------------------------------------- YouTube Data API v3
@dataclass(frozen=True)
class VideoInfo:
    video_id: str
    title: str
    description: str
    channel: str
    published: date | None
    duration_s: int | None
    language: str | None
    public: bool
    embeddable: bool
    licence: str | None


class YouTubeClient(_Http):
    source = Source.YOUTUBE
    API = "https://www.googleapis.com/youtube/v3"

    def __init__(self, api_key: str, **kw: Any) -> None:
        super().__init__(interval_s=kw.pop("interval_s", 0.2), **kw)
        if not api_key:
            raise ValueError("YOUTUBE_API_KEY is not set")
        self._key = api_key

    async def _call(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        # The key goes in a header, never in a URL that could end up in a log.
        response = await self._get(
            f"{self.API}/{endpoint}", params, headers={"x-goog-api-key": self._key}
        )
        if response.status_code == 403 and "quota" in response.text.lower():
            raise SourceQuotaError("youtube quota exceeded")
        if response.status_code >= 400:
            raise SourceError(f"youtube {endpoint} HTTP {response.status_code}")
        data: dict[str, Any] = response.json()
        return data

    async def videos(self, video_ids: list[str]) -> dict[str, VideoInfo]:
        """videos.list (1 unit per call, up to 50 ids). Missing ids = gone or not visible."""
        found: dict[str, VideoInfo] = {}
        for start in range(0, len(video_ids), 50):
            batch = video_ids[start : start + 50]
            data = await self._call(
                "videos",
                {"part": "snippet,contentDetails,status", "id": ",".join(batch), "maxResults": 50},
            )
            for item in data.get("items", []):
                snippet = item.get("snippet", {})
                status = item.get("status", {})
                found[item["id"]] = VideoInfo(
                    video_id=item["id"],
                    title=clean_text(snippet.get("title"), TITLE_MAX),
                    description=clean_text(snippet.get("description"), DESCRIPTION_MAX),
                    channel=clean_text(snippet.get("channelTitle"), 200),
                    published=_date(snippet.get("publishedAt")),
                    duration_s=iso_duration_s(item.get("contentDetails", {}).get("duration")),
                    language=(
                        snippet.get("defaultAudioLanguage") or snippet.get("defaultLanguage")
                    ),
                    public=status.get("privacyStatus") == "public",
                    embeddable=bool(status.get("embeddable", False)),
                    licence=status.get("license"),
                )
        return found

    async def search(self, query: str, limit: int) -> list[Candidate]:
        data = await self._call(
            "search",
            {
                "part": "snippet",
                "q": query,
                "type": "video",
                "maxResults": min(limit, 25),
                "relevanceLanguage": "en",
                "safeSearch": "strict",
                "videoEmbeddable": "true",
            },
        )
        ids = [i["id"]["videoId"] for i in data.get("items", []) if i.get("id", {}).get("videoId")]
        info = await self.videos(ids) if ids else {}
        out = []
        for vid in ids:
            v = info.get(vid)
            if v is None or not v.public:
                continue
            out.append(
                Candidate(
                    source=Source.YOUTUBE,
                    external_id=vid,
                    url=f"https://www.youtube.com/watch?v={vid}",
                    type=ResourceType.VIDEO,
                    title=v.title,
                    description=v.description,
                    author=v.channel,
                    language=(v.language or "")[:2] or None,
                    duration_s=v.duration_s,
                    published=v.published,
                    licence=v.licence,
                    query=query,
                )
            )
        return out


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
    API = "https://en.wikipedia.org/w/api.php"

    def __init__(self, **kw: Any) -> None:
        super().__init__(interval_s=kw.pop("interval_s", 0.4), **kw)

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
