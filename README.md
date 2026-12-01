# VIIT Academic Content & Course File Studio

An AI assistant for faculty at Vignan's Institute of Information Technology (VIIT),
Visakhapatnam: lesson plans and course files, question papers, lecture material and
quizzes, and curated course resources, all in VIIT's own formats, with faculty and HoD
approval at every step.

> **Status: Phase 2.** Database, roles, sign-in and access control are in place; no module features or AI calls yet.
> Project rules, architecture and conventions: [CLAUDE.md](CLAUDE.md). Decisions: [docs/adr](docs/adr).
> Open VIIT questions: [docs/open-questions.md](docs/open-questions.md).

Guides: [user guide](docs/user-guide.md) (faculty, HoD, IQAC, admin) and
[runbook](docs/runbook.md) (start, stop, resume jobs, add a model). Modules:
[question papers](docs/question-papers.md), [lecture material](docs/materials.md),
[resources](docs/resources.md), [documents](docs/documents.md).

## Prerequisites

| Tool | Version | Install (Windows) |
|---|---|---|
| Docker Desktop | recent | docker.com |
| Node.js | 24 | nodejs.org |
| pnpm | via corepack | `corepack enable --install-directory "$env:APPDATA\npm" pnpm` (or `corepack enable pnpm` as admin) |
| uv | 0.13+ | `winget install astral-sh.uv` |
| Python | 3.12 | `uv python install 3.12` (uv picks it up from `.python-version`) |
| Supabase CLI | 3.x | no install needed: use `npx supabase ...` |

On macOS/Linux use the usual installers (`brew install uv`, `corepack enable pnpm`, `brew install supabase/tap/supabase`).

### Disk space

Keep **15–20 GB free** on the drive that holds Docker's data (Docker Desktop → Settings →
Resources → Advanced → disk image location) and a few GB on the system drive for the
uv/pnpm caches and the virtual environment. To reclaim space safely:

1. `docker builder prune -f`: unused build cache only (no images, containers or volumes).
2. `uv cache prune`, `pnpm store prune`, `npm cache clean --force`.
3. With the WSL2 backend, the virtual disk (`docker_data.vhdx`) does not shrink by itself.
   Quit Docker Desktop, run `wsl --shutdown`, then in an admin `diskpart`:
   `select vdisk file="<path>\docker_data.vhdx"`, `attach vdisk readonly`, `compact vdisk`,
   `detach vdisk`, `exit`.

**Never** use Docker Desktop's "Clean / Purge data" or `docker volume prune`: the local
Supabase database and storage live in Docker volumes.

## First-time setup

```powershell
Copy-Item .env.example .env        # local defaults work as-is; never commit .env
uv sync                            # Python workspace (all apps and packages)
cd apps/web; pnpm install; cd ../..
# Local Supabase: Postgres (:54322) + Auth + Storage (:54321). Migrations and seed.sql are applied.
npx supabase start -x studio,imgproxy,edge-runtime,logflare,vector,realtime,postgres-meta,supavisor,mailpit
npx supabase status -o env         # copy PUBLISHABLE_KEY -> VITE_SUPABASE_PUBLISHABLE_KEY
                                   #      SECRET_KEY      -> SUPABASE_STORAGE_KEY (server-side only)
```

Rebuild the database from migrations at any time with `npx supabase db reset`.

For syllabus extraction, set `GEMINI_API_KEY` in `.env` (synthetic syllabi only until VIIT
approves real documents; see [docs/llm.md](docs/llm.md) for models and prices). Without a key
the job fails with `LLM_NOT_CONFIGURED`; all tests use a fake Gemini client and need no key.

> **Use a paid-tier Gemini key for development.** The free tier allows about 20 requests per
> model per day, which is only enough for a couple of test runs (one lesson plan alone is about
> 5 calls). When a daily quota runs out, the job is parked as `needs_attention` with
> `LLM_QUOTA_EXHAUSTED` (no retries, no fallback) and can be resumed after the reset
> ([docs/llm.md](docs/llm.md#quota-guard)).

### Test users (local only)
`supabase/seed.sql` creates synthetic users that sign in with email + password. The shared
local password is in that file. Google sign-in is for production only (TODO(VIIT) #6).

| Email | Roles |
|---|---|
| `faculty_a@viit.test` | faculty, TST-CSE (teaches offering A) |
| `faculty_b@viit.test` | faculty, TST-ECE (teaches offering B) |
| `hod_cse@viit.test` | HoD + faculty, TST-CSE |
| `hod_ece@viit.test` | HoD, TST-ECE |
| `iqac_1@viit.test` | IQAC |
| `admin_1@viit.test` | admin |
| `inactive_1@viit.test` | inactive (API returns 403) |
| `outsider_1@elsewhere.test` | wrong domain (API returns 403) |

## Running locally: two ways

### A. Everything in Docker (production-like)
```powershell
docker compose up --build
```
- http://localhost:8080 shows the web app (served by Caddy). Change the port with `CADDY_HTTP_PORT`.
- http://localhost:8080/api/health returns `{"status":"ok"}` (Caddy strips `/api` and forwards to FastAPI).
- The API connects as `api_app` (`DATABASE_URL`) and the worker as `worker_app`
  (`WORKER_DATABASE_URL`), both via `host.docker.internal:54322`.
- Gotenberg runs on an internal network that only the worker can reach.

### B. Day-to-day development (hot reload)
Run each in its own terminal. Outside Docker, replace `host.docker.internal` with `127.0.0.1`
in `DATABASE_URL`, `WORKER_DATABASE_URL` and `SUPABASE_URL` (e.g. in your shell environment).
```powershell
# API on :8000. The selector loop is required by psycopg's async driver on Windows.
uv run uvicorn viit_api.main:app --reload --port 8000 --loop asyncio:SelectorEventLoop

# Worker
uv run python -m viit_worker.main

# Web on :5173; the Vite proxy sends /api/* to http://localhost:8000.
# Vite reads VITE_* variables from the repo-root .env.
cd apps/web; pnpm dev
```
Open http://localhost:5173. Set `VITE_DEV_API_TARGET` to point the proxy somewhere else.

## Checks (same as CI)

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest                      # DB-backed API tests skip if local Supabase is down
$env:REQUIRE_DB="1"; uv run pytest # ...or fail instead of skipping
# DB-backed tests never touch the dev database: pytest rebuilds a separate `viit_test`
# database from supabase/migrations + seed.sql at the start of every run.
# Tests queue jobs on their own Procrastinate queue, so they can run while the stack is up.
cd apps/web; pnpm lint; pnpm typecheck; pnpm test; pnpm build; cd ../..
uv run python supabase/scripts/test_db.py --pgtap   # pgTAP on the separate test DB
uv run python evals/run_eval.py --fake   # eval pipeline self-check (no key)
uv run python evals/run_eval.py          # real Gemini on the synthetic syllabi
$env:RUN_LIVE_GEMINI="1"; uv run pytest packages/llm/tests/test_live_gemini.py   # optional live test
```

## Documents and course files (Phase 5)
HoD **approves** a lesson plan or course file → the worker renders the active Word template
(DOCX) and Gotenberg converts it (PDF) → **Documents** panel with downloads → HoD **Releases** →
delivered to Drive (locally `./var/drive`) and an email with links is sent (local mail catcher:
http://127.0.0.1:54324). **Course file** page per offering: checklist (done / pending / missing,
with fix links) → create → submit → approve → release. Admins upload and activate Word templates
on **Templates**. Details: [docs/documents.md](docs/documents.md).

## Module 1 flow (Phase 4)
Locked syllabus → **CO–PO matrix** (AI suggests levels with reasons, faculty edits, confirms;
averages computed in Python) → **Lesson plans → Generate** (sessions allocated from the calendar
and timetable; Gemini drafts each unit's content; rules check; failing units repaired) → edit
content (dates and topics stay fixed) → **Submit** → HoD **Approve / Request changes**.

```powershell
uv run python evals/run_lesson_plan_eval.py --fake          # self-check, no key
$env:RUN_LIVE_GEMINI="1"; uv run python evals/run_lesson_plan_eval.py   # live (~5 calls per syllabus)
```

## Syllabus flow (Phase 3)
Faculty: **Offerings → an offering → drop a PDF/DOCX** → the job goes queued → running →
done / needs attention → **Review** (units, topics, hours, COs editable; issues shown inline; source
PDF alongside) → **Save** (rules re-run on the server) → **Confirm syllabus** (only when every error is
fixed; the version locks). Later changes: **Make changes (new version)**.

## Access control at a glance
Every request: Supabase JWT (verified against JWKS) → domain + active-profile check → roles
from `app.user_roles` → `authorize(user, action, resource)` → one transaction as
`SET LOCAL ROLE authenticated` with the JWT claims, so Postgres RLS enforces the same rules.
Details: [CLAUDE.md](CLAUDE.md), [docs/database-migrations.md](docs/database-migrations.md).

## Repository layout

```
apps/web          Vite + React + TS web app (pnpm)
apps/api          FastAPI service, the only door to the data
apps/worker       Procrastinate worker + LangGraph workflows
packages/core     settings, logging, DB and storage helpers
packages/schemas  shared Pydantic models (incl. LLM response schemas)
packages/rules    deterministic rules: hours, marks, Bloom's, CO coverage, CO-PO
packages/llm      the single Gemini wrapper + versioned prompts
packages/documents VIIT Word templates, rendering, Gotenberg, PDF helpers
supabase/         migrations, pgTAP tests, local config
evals/            LangSmith evals on synthetic data only
infra/            Caddy and ops scripts
docs/             ADRs, open questions, migration notes
```

## Database migrations

The database is rebuilt from `supabase/migrations/` only; nothing creates tables at startup.
```powershell
npx supabase migration new <name>
npx supabase db reset
```
See [docs/database-migrations.md](docs/database-migrations.md) for how the Procrastinate and
LangGraph checkpointer tables will be brought into migrations.
