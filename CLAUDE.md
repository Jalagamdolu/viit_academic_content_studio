# CLAUDE.md: VIIT Academic Content & Course File Studio

Read this before you change anything. It applies to every session, human or AI.

## What this is

An AI agent for **Vignan's Institute of Information Technology (VIIT), Visakhapatnam**,
built under a Vajra.ai proposal (23 Nov 2026). Faculty spend hours every semester on
repetitive academic paperwork: lesson plans, course files, CO–PO mapping, question papers
that must follow the exam blueprint, lecture notes, quizzes and resource lists. The work is
slow, easy to get slightly wrong, and must match VIIT's formats. Question papers must stay
confidential.

**Goal:** help faculty produce these faster and more consistently, in VIIT's own format,
without losing accuracy, control or confidentiality.

### Users and roles
| Role | Can do |
|---|---|
| Faculty | Create and edit their own courses and drafts |
| HoD | Approve for their own department |
| IQAC | Read-only, **approved/released only**: course files and lesson plans (+ their Word/PDF), locked syllabi and confirmed CO–PO. Never drafts, question papers, lecture material or answer keys (`docs/access-matrix.md`) |
| Admin | VIIT technical owner; administers the system |

### The four modules
1. **Lesson Plan & Course File Generator.** Syllabus PDF → extracted units/topics/hours/COs → faculty confirm → sessions allocated from the academic calendar → AI drafts each session → rule checks → faculty edit → HoD approval → VIIT Word template + PDF → Google Drive. Includes CO–PO mapping: AI suggests, faculty confirm, Python computes the averages.
2. **Question Paper Generator.** Blueprint (parts, marks, Bloom's levels, COs, units) stored as data → AI drafts per slot from the question bank + notes → a second AI call tags Bloom's/CO blind → Python validates totals and coverage → repair loop (max 3) → faculty → HoD. Papers go to a **sealed** storage bucket with a watermark and a download log. Never to Drive, email, WhatsApp, logs or LangSmith.
3. **Lecture Material & Quiz Generator.** Topic or PDF → retrieval over course PDFs (pgvector) → notes, slide outline, MCQs with cited sources → checks → approval → quiz to Google Forms, notes to Drive.
4. **Course Resource Curator.** Unit topics → search APIs → filter → Gemini ranks → Google Sheet + database, saved per course.

## Rules that never change
1. **AI drafts, code decides.** Maths, totals, coverage and allocation are plain Python in `viit_rules`.
2. **Nothing leaves draft without a human.** Faculty edit, HoD approves. Delivery happens only after approval.
3. **FastAPI is the only door to the data.** Supabase Data API is off. The browser uses Supabase for Auth only.
4. **Templates do the formatting; AI only fills data.** VIIT Word templates + docxtpl.
5. **Question paper text never goes into side channels.** Not logs, Sentry, LangSmith, Drive, email or WhatsApp. Log ids and counts only.
6. **Every AI call is logged.** Model, prompt name + version, tokens, cost, valid or not → `ops.llm_calls`.
7. **Paid Gemini API only in production.**
8. **Backups include files, not just the database.**

## Architecture (approved; ask before changing)
- **Web** (`apps/web`): Vite + React + TypeScript, React Router, TanStack Query, Tailwind, shadcn/ui. Built and served by Caddy.
- **API** (`apps/api`, `viit_api`): FastAPI + Pydantic + psycopg 3. Verifies the Supabase JWT, loads roles, and calls `authorize(user, action, resource)` on **every** route (deny by default). Creates jobs; never runs long work inside a request.
- **Worker** (`apps/worker`, `viit_worker`): Procrastinate (Postgres queue) + LangGraph with the Postgres checkpointer. **No LangChain abstractions.**
- **LLM** (`packages/llm`, `viit_llm`): every Gemini call goes through `llm.py` (Google Gen AI SDK, Pydantic response schemas, retries, logging, per-run token budget).
- **Rules** (`packages/rules`, `viit_rules`): pure Python. Hours, session allocation, marks, Bloom's mix, CO coverage, CO–PO maths. OR-Tools only if scheduling grows (ask first).
- **Documents** (`packages/documents`, `viit_documents`): pypdf (validation), pdfplumber (text layer), Gemini PDF input (extraction, including scans), docxtpl + python-docx (templates), Gotenberg (DOCX → PDF, internal network only).
- **Shared** (`packages/core`, `viit_core`): settings, structlog, DB/RLS helpers, storage. (`packages/schemas`, `viit_schemas`): shared Pydantic models.
- **Data**: Supabase (Mumbai). Postgres schemas `app` / `ops` / `exam` (+ `procrastinate` for the queue). RLS as a backstop via `SET LOCAL role` + JWT claims per transaction. Supabase Auth with Google, VIIT domain only. Private Storage buckets. pgvector arrives with Module 3.
- **Delivery**: Google Drive/Forms/Sheets APIs from the worker, only after approval. Alerts carry links only.
- **Quality**: Pytest, HTTPX, pgTAP (`supabase test db`), LangSmith evals on test data only, structlog JSON logs, `ops.llm_calls`.
- **Delivery pipeline**: GitHub Actions, Docker Compose, one VM, separate staging Supabase project, Supabase CLI migrations.

ADRs live in `docs/adr/`. Open VIIT questions live in `docs/open-questions.md`.

## Repository map
```
apps/web        Vite React app (pnpm)
apps/api        FastAPI service       -> src/viit_api
apps/worker     Procrastinate worker  -> src/viit_worker (tasks/, workflows/, delivery/)
packages/core   viit_core       settings, logging, db, storage
packages/schemas viit_schemas   shared Pydantic models; llm/<task>.py response schemas
packages/rules  viit_rules      deterministic checks and maths
packages/llm    viit_llm        llm.py wrapper; prompts/<task>/v<N>.md
packages/documents viit_documents  rendering, Gotenberg, PDF; templates/<name>/v<N>/
supabase/       migrations/, tests/ (pgTAP), config.jsonc
evals/          LangSmith eval scripts + synthetic datasets only
infra/          Caddy, backup/deploy scripts
docs/           ADRs, open questions, migration notes
```

## Coding conventions
**General**
- Keep it simple; a small student team must be able to maintain it. Prefer plain functions over frameworks.
- **Ask before adding any dependency or service** not listed in the architecture above.
- **Do not invent VIIT-specific details** (template layout, blueprint, calendar, CO/PO lists). Add `TODO(VIIT): ...` and list it in `docs/open-questions.md`.
- No secrets in the repo. New env vars go in `.env.example` **and** `viit_core.config`.

**Python** (3.12, uv workspace)
- Type hints everywhere; `mypy --strict` must pass. Ruff for lint + format (line length 100).
- Pydantic models for anything crossing a boundary (HTTP, jobs, LLM responses).
- Logging: `viit_core.logging.get_logger()`, structured key/values, never document text for exam data.
- Tests next to each package in `tests/`; pytest, `fastapi.testclient` for routes.
- API routes: thin. Authenticate → `authorize()` → read/write in one transaction → enqueue a job if work is long.
- Worker tasks: thin. Load inputs → run a LangGraph workflow → store results. Workflows call `viit_llm` for drafting and `viit_rules` for every decision.

**Prompts and evals**
- Prompt files: `packages/llm/src/viit_llm/prompts/<task>/v<N>.md`. Never edit a released version; add `v<N+1>`.
- Each prompt version has a response schema `viit_schemas.llm.<task>.<Task>V<N>`.
- `llm.py` records the prompt name and version on every call.
- Evals in `evals/` use synthetic or non-confidential data only. Never real question papers.

**Database**
- The database must be fully rebuildable from `supabase/migrations/` alone. **Nothing creates tables at startup** (not Procrastinate, not the LangGraph checkpointer). See `docs/database-migrations.md`.
- One migration per change: `npx supabase migration new <name>`. Add pgTAP tests in `supabase/tests/` for RLS and grants.
- Tests run on the separate `viit_test` database (rebuilt from migrations per run); never point tests at the dev database.
- Exam data lives only in the `exam` schema and the sealed bucket.

**Auth and access control** (Phase 2)
- Every route except `/health` takes `ctx: Ctx` (`viit_api.deps`): JWT verified against JWKS,
  domain checked, profile active, roles loaded from `app.user_roles`, one transaction as the user.
- Every route calls `authorize(user, action, Resource(...))` (or `authorize_list` + per-row
  `is_allowed`). New permissions go in the `RULES` table in `viit_api/authz.py` **and** in RLS
  policies, with a row in `tests/test_authz_matrix.py` and a pgTAP assertion.
- Every create/update/delete/approve writes `viit_api.audit.audit(...)` in the same transaction.
- No self-approval anywhere. Status changes only via `app.approvals`.
- The API connects as `api_app`, the worker as `worker_app`; never `postgres`/`service_role`.

**Web**
- TypeScript strict; ESLint must pass. Server state via TanStack Query; API calls through `src/lib/api.ts` to `/api/*`.
- Never query Supabase tables from the browser. Supabase client is for Auth only.
- UI components from shadcn/ui in `src/components/ui`.

**LangGraph workflows**
- Graph nodes are small async functions; Python nodes own every number (allocation, checks).
  Model output schemas never contain fields the model must not change (dates, counts, topics).
- Checkpointer: `AsyncPostgresSaver` on the worker's `ops` pool; tables come from a generated
  migration (never `setup()`); state holds JSON values only (strict msgpack).
- thread_id = workflow execution id; a requeued job resumes from its checkpoint. LLM calls use
  (workflow, node, item, attempt) for the reuse cache. Fan-out with `Send`; repairs only for
  failing items, with the validator's exact reasons in the prompt, max 2 rounds.
- Enqueue only through `app.enqueue_job()` (allow-listed tasks, queueing lock, idempotency key).

**Files**
- Uploads are validated by signature (`viit_documents.uploads`), stored under random paths in a private bucket via `viit_core.storage` (server-side key, ADR 0007). Browsers get short-lived signed URLs from the API, owner only.

**Documents**
- Templates: `packages/documents/templates/<name>/v<N>/`. A layout change is a new version.

## Commands
```
uv sync                                  # install Python workspace
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
cd apps/web && pnpm install && pnpm lint && pnpm typecheck && pnpm test
npx supabase db start                    # local Postgres with migrations applied
uv run python supabase/scripts/test_db.py --pgtap   # pgTAP on the test DB (viit_test)
docker compose up --build                # caddy :8080 (CADDY_HTTP_PORT), api, worker, gotenberg
REQUIRE_DB=1 uv run pytest               # include DB-backed API tests (fail if DB is down)
```

## Current phase
Phases 1-5 are done: skeleton; database, roles, sign-in and access control; syllabus upload ->
Gemini extraction -> faculty confirm; Module 1 core (CO-PO matrix, session allocation,
LangGraph lesson plan workflow, HoD approval); rendering (docxtpl + Gotenberg), course files,
Drive delivery on release (docs/documents.md). Do not start further
feature work without the project lead's go-ahead.

**The AI feature pattern (follow it for every module):** API authorises + stores the input
(private bucket, `source_documents`) + queues a job via an `app.enqueue_*` SQL function ->
worker re-checks access, prepares input, calls `LlmClient.generate` (docs/llm.md), runs
`viit_rules`, saves a **draft** with the validation report and `llm_call_id` -> UI shows
issues inline, faculty edit (server re-runs the rules) -> confirm/approve only when rules
pass -> the version locks; changes create a new version.
