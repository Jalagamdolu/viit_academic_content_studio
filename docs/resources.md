# Module 4: course resource curator (Phase 6)

Status: **complete** (Phase 6). Flow: faculty press *Find resources* on a locked syllabus ->
worker gathers candidates from free sources, filters them (rules) and link-checks them ->
**one LLM call per unit** ranks them (model chain, `resource_rank/v1`) -> Python selects 3-6
per unit (>=1 text) -> faculty include/exclude, confirm titles, add URLs,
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
| OpenAlex | open-access papers, books, chapters | free key: **$1/day** (~1,000 searches), resets midnight UTC; 429 `daily_budget` | free account, no payment method | data CC0 |
| Wikipedia | concept articles | 200 req/min with an identifying User-Agent; **unidentified: ~10 searches, then 429** (2 Dec 2026). We send 2 topic searches per unit (6 results each; 10 per 5-unit run), 1 req/s; set `RESOURCES_CONTACT` | none | UA must identify the client + contact |
| arXiv | preprints | 1 request / 3 s | none | metadata CC0; link to the abstract page |
| Open Library | readable e-books (`public`/`borrowable`) | 3 req/s with UA + contact | none | no bulk download via API |
| Catalogue | rows seeded from `supabase/seed/app.resource_catalogue.csv` (NPTEL/SWAYAM/OCW/OpenStax pages; no admin UI) | no external calls | - | links only; NPTEL terms: #39 |

**No YouTube (college decision, 1 Dec 2026: no videos needed).** The YouTube client, its
30-day metadata refresh job and `YOUTUBE_API_KEY` were removed (migration
`20261201093020_remove_youtube`). The `video` type stays: faculty can still add a video link
by hand, and NPTEL catalogue rows are videos. Both go through the link checker.

Not used: Google Custom Search (closed to new customers, discontinued 1 Jan 2027), Brave
(credit card; storing results needs a custom plan), local SearXNG (scrapes engines).

The OpenAlex key lives in `.env` only (`OPENALEX_API_KEY`), sent in a header
(`Authorization: Bearer`), never in URLs or logs. Live smoke test:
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
- 5 s timeout (`LINKCHECK_TIMEOUT_S`), at most `LINKCHECK_MAX_BYTES` read, HEAD first then
  a `Range: bytes=0-0` GET; `trust_env=False` (no proxies, no .netrc), no cookies, no
  Authorization ever sent; robots.txt honoured.
- one run (a search or a Re-check) checks links in parallel: **8 at once, 2 per host**, at
  most 4 requests/s per host; a network failure is retried once; a host that timed out
  **twice** is skipped for the rest of the run (its links are `unreachable`).
- sources are searched side by side (each at its own pace, connect timeout 5 s); one HTTP
  429 halves that source's pace and is retried once after `Retry-After` (default 5 s,
  max 10 s). Target: a whole search under 60 s.

Refused URLs are **never fetched** and stored as `link_status = blocked`. Other states:
`ok`, `broken` (4xx), `unreachable` (DNS/timeout/429/5xx: try later),
`robots_disallowed`, `unchecked` (`gone` remains in the enum for old rows; nothing sets it now).
Only `ok` items may be offered or approved (`viit_rules.resources`).

## What documents show

Documents and the Sheet show only our own data: the `url` and the `confirmed_title` faculty
confirm at approval. Provider descriptions are never exported.

## Untrusted text (commit 2)

Provider titles, descriptions and abstracts are untrusted: `clean_text` strips HTML and
control characters and caps their length (titles 300, descriptions 1,000) before storage.
In the ranking prompt they will appear inside clearly marked untrusted-data blocks, with an
instruction to ignore any instructions inside them; the model returns candidate indexes,
scores and tags only (no URL field). The AI "reason" text is escaped in the UI.

## Rules (`viit_rules.resources`, assumptions #30-#38)

English only; 3-6 per unit with at least one text resource (book, notes, article); videos and
papers optional (no per-unit video requirement since 1 Dec 2026); videos at most 60 min;
duplicates (same video id, DOI, arXiv id or normalised URL) dropped; only `ok` links.

## Storage (migration `20261201000500_resources`)

`app.resource_catalogue` (admin writes; link columns written by the worker only),
`app.resource_lists` (versioned per offering + syllabus; approval wiring in commit 3),
`app.resource_items` (the worker can never write `confirmed_title`, `added_by` or
`removed`). Readers: the owner faculty and their HoD (no IQAC/admin for now, #34).
