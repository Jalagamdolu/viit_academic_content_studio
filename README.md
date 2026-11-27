# VIIT Academic Content & Course File Studio

An AI assistant for faculty at Vignan's Institute of Information Technology (VIIT),
Visakhapatnam: lesson plans and course files, question papers, lecture material and
quizzes, and curated course resources, all in VIIT's own formats, with faculty and HoD
approval at every step.

> **Status: Phase 1 (skeleton).** The services start and the checks pass; no module logic yet.
> Project rules, architecture and conventions: [CLAUDE.md](CLAUDE.md). Decisions: [docs/adr](docs/adr).
> Open VIIT questions: [docs/open-questions.md](docs/open-questions.md).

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

## First-time setup

```powershell
Copy-Item .env.example .env        # then fill in values; never commit .env
uv sync                            # Python workspace (all apps and packages)
cd apps/web; pnpm install; cd ../..
npx supabase db start              # local Postgres on :54322 with migrations applied
```

`npx supabase db start` starts only Postgres. Use `npx supabase start` when you need
local Auth and Storage too (Auth is wired up in Phase 2).

## Running locally: two ways

### A. Everything in Docker (production-like)
```powershell
docker compose up --build
```
- http://localhost:8080 shows the web app (served by Caddy)
- http://localhost:8080/api/health returns `{"status":"ok"}` (Caddy strips `/api` and forwards to FastAPI)
- The worker connects to Postgres via `DATABASE_URL` (`host.docker.internal:54322` by default).
- Gotenberg runs on an internal network that only the worker can reach.

### B. Day-to-day development (hot reload)
Run each in its own terminal:
```powershell
# API on :8000 (use localhost in DATABASE_URL when running outside Docker)
uv run uvicorn viit_api.main:app --reload --port 8000

# Worker
uv run python -m viit_worker.main

# Web on :5173; the Vite proxy sends /api/* to http://localhost:8000
cd apps/web; pnpm dev
```
Open http://localhost:5173. Set `VITE_DEV_API_TARGET` to point the proxy somewhere else.

## Checks (same as CI)

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
cd apps/web; pnpm lint; pnpm typecheck; pnpm test; pnpm build; cd ../..
npx supabase test db               # pgTAP, needs `npx supabase db start`
```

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
