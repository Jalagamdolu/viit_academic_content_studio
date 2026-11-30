# Module 4: course resource curator (Phase 6)

Status: **complete** (Phase 6). Flow: faculty press *Find resources* on a locked syllabus ->
worker gathers candidates from free sources, filters them (rules) and link-checks them ->
**one LLM call per unit** ranks them (model chain, `resource_rank/v1`) -> Python selects 3-6
per unit (>=1 video, >=1 text) -> faculty include/exclude, confirm titles, add URLs,
**Re-check** -> submit -> HoD approves (same SoD) -> release -> Sheet (local: CSV in the Drive
folder) + link-only email; the course file's *Resources* section is done. IQAC reads
approved/released lists. If ranking fails for a unit (e.g. every model out of quota), its
verified candidates are offered **unranked** for faculty to pick by hand.

Budget: **₹0**. Free sources only, no billing anywhere. Every resource URL comes from a
provider's structured response, the admin catalogue, or a faculty member, **never from a
model**, and every URL is checked by the guarded link checker before anyone sees it.

## Sources (free limits checked 2026-11-30 on the providers' own pages)

| Source | What | Free limit | Key | Terms that shape the design |
|---|---|---|---|---|
| YouTube Data API v3 | videos | `search.list`: own bucket, **100 calls/day**; `videos.list`: 1 unit of 10,000/day | free Google Cloud key, no billing | API data refreshed/deleted **within 30 days**; credit YouTube |
| OpenAlex | open-access papers, books, chapters | free key: **$1/day** (~1,000 searches), resets midnight UTC; 429 `daily_budget` | free account, no payment method | data CC0 |
| Wikipedia | concept articles | 200 req/min with an identifying User-Agent | none | UA must identify the client + contact |
| arXiv | preprints | 1 request / 3 s | none | metadata CC0; link to the abstract page |
| Open Library | readable e-books (`public`/`borrowable`) | 3 req/s with UA + contact | none | no bulk download via API |
| Catalogue | rows seeded from `supabase/seed/app.resource_catalogue.csv` (NPTEL/SWAYAM/OCW/OpenStax pages; no admin UI) | no external calls | - | links only; NPTEL terms: #39 |

Not used: Google Custom Search (closed to new customers, discontinued 1 Jan 2027), Brave
(credit card; storing results needs a custom plan), local SearXNG (scrapes engines).

Keys live in `.env` only (`YOUTUBE_API_KEY`, `OPENALEX_API_KEY`), sent in headers
(`x-goog-api-key`, `Authorization: Bearer`), never in URLs or logs. Live smoke test:
`RUN_LIVE_SOURCES=1 uv run pytest apps/worker/tests/test_resource_sources.py -k live`
(skipped in CI).

## Guarded link checker (`viit_worker.resources.linkcheck`)

Applies to API results, catalogue rows and faculty-added URLs alike. Links are checked when a
list is drafted, when faculty add a URL, and when someone presses **Re-check** (no scheduled
re-check job, no automatic retries). On **every hop**:
- `http`/`https` only; ports **80/443** only; no `user:password@`;
- single-label hosts (`gotenberg`, `db`), `localhost` and internal suffixes are refused
  before DNS;
- DNS is resolved by us; if **any** answer is not public (private, loopback, link-local
  incl. 169.254.169.254, CGNAT 100.64/10, multicast, reserved, unspecified, IPv6 loopback /
  link-local / ULA, IPv4-mapped or 6to4-wrapped private) the URL is refused;
- the request goes to the **IP we checked** (Host header + TLS SNI keep the name): a
  second DNS answer cannot swap in a private address;
- redirects are followed by hand, **max 5**, each hop re-checked;
- connect 5 s / read 10 s timeouts, at most `LINKCHECK_MAX_BYTES` read, HEAD first then
  a `Range: bytes=0-0` GET; `trust_env=False` (no proxies, no .netrc), no cookies, no
  Authorization ever sent; robots.txt honoured; one request per host per second.

Refused URLs are **never fetched** and stored as `link_status = blocked`. Other states:
`ok`, `broken` (4xx), `unreachable` (DNS/timeout/429/5xx: try later),
`robots_disallowed`, `gone` (YouTube: deleted or not public), `unchecked`.
Only `ok` items may be offered or approved (`viit_rules.resources`).

## YouTube 30-day rule

YouTube API data (title, description, channel, duration, licence) is stored only in the
`source_*` columns of `app.resource_items`. A daily job (`viit:refresh_youtube_metadata`,
03:17 UTC) refreshes items whose metadata is 25+ days old with `videos.list` (1 unit per
50 videos). Deleted or non-public videos: the provider metadata is **deleted** (nulled) and
the item marked `gone`. Documents and the Sheet show only our own data: the `url` and the
`confirmed_title` faculty confirm at approval (commit 3).

## Untrusted text (commit 2)

Provider titles, descriptions and abstracts are untrusted: `clean_text` strips HTML and
control characters and caps their length (titles 300, descriptions 1,000) before storage.
In the ranking prompt they will appear inside clearly marked untrusted-data blocks, with an
instruction to ignore any instructions inside them; the model returns candidate indexes,
scores and tags only (no URL field). The AI "reason" text is escaped in the UI.

## Rules (`viit_rules.resources`, assumptions #30-#38)

English only; 3-6 per unit, at least one video and one text (book, notes, article); papers
optional; videos at most 60 min; duplicates (same YouTube id, DOI, arXiv id or normalised
URL) dropped; only `ok` links.

## Storage (migration `20261201000500_resources`)

`app.resource_catalogue` (admin writes; link columns written by the worker only),
`app.resource_lists` (versioned per offering + syllabus; approval wiring in commit 3),
`app.resource_items` (the worker can never write `confirmed_title`, `added_by` or
`removed`). Readers: the owner faculty and their HoD (no IQAC/admin for now, #34).
