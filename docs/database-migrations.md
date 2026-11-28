# Database migrations

**Rule:** the database must be fully rebuildable from `supabase/migrations/` alone.
Nothing creates tables when the API or worker starts.

```
npx supabase migration new <name>   # create a file
npx supabase db reset               # rebuild local DB from migrations + seed.sql
npx supabase test db                # pgTAP (supabase/tests/database)
```

## Current migrations
| File | What |
|---|---|
| `20261127000000_create_schemas.sql` | `app`, `ops`, `exam` schemas |
| `20261128000100_app_core_tables.sql` | enums, departments, programs, regulations, profiles (+ auth.users trigger), user_roles, calendars, courses, offerings |
| `20261128000200_app_content_tables.sql` | source documents, syllabus/units/topics/COs, POs/PSOs, CO–PO, lesson plans/sessions, templates, output_versions, approvals (+ state-machine trigger), updated_at triggers |
| `20261128000300_ops_tables.sql` | audit_log (append-only), workflow_executions, llm_calls (append-only) |
| `20261128000400_db_roles_and_grants.sql` | `api_app`, `worker_app`, `worker_exam`; schema and table grants |
| `20261128000500_rls_policies.sql` | helper functions + RLS policies for every table |
| `20261128000600_procrastinate_schema.sql` | Procrastinate queue in the `procrastinate` schema |
| `20261129000100_hod_separation_of_duties.sql` | content writes = assigned faculty only; HoD read/review; `last_edited_by`, `edited_by[]`; editors cannot approve; job visibility |
| `20261129000200_syllabus_extraction.sql` | `course-files` bucket; source-document and syllabus-version columns; locked versions immutable; `llm_calls` reuse columns; job statuses; `app.enqueue_syllabus_extract()` |

## Procrastinate schema (done)
The migration was generated with:

```
uv run procrastinate schema --read
```

wrapped as `create schema if not exists procrastinate; set search_path to procrastinate, pg_catalog;`
… generated SQL … `reset search_path;` followed by the `worker_app` grants. The worker
connects with `search_path=procrastinate` (see `viit_worker/app.py`).

**On a Procrastinate upgrade:** never run `procrastinate schema --apply`. Instead:
1. `uv run procrastinate schema --migrations-path` prints the folder of upstream migration files.
2. Copy each new file (newer than the version in our migration header) into a new Supabase
   migration, wrapped with the same `set search_path to procrastinate, pg_catalog;` / `reset search_path;`.
3. Re-run the grants block at the end of `20261128000600_procrastinate_schema.sql` for new objects.

## TODO (with the first workflow): LangGraph checkpointer → migration
`PostgresSaver.setup()` creates its tables at runtime, which breaks the rule. Instead:
1. Run `setup()` once against a throwaway local database with `search_path=ops`.
2. `pg_dump --schema-only --schema=ops` and keep only the checkpointer tables and indexes.
3. Save that SQL as a migration, noting the `langgraph-checkpoint-postgres` version.
4. Application code never calls `setup()`. On upgrades, repeat and write a diff migration.

## Database roles and passwords
| Role | Login | Used by | Can do |
|---|---|---|---|
| `api_app` | yes | FastAPI | nothing directly; `SET LOCAL ROLE authenticated` + JWT claims per request, so RLS applies |
| `authenticated` | no | via api_app | table grants + RLS policies (see `20261128000500_rls_policies.sql`) |
| `worker_app` | yes | worker | reads app tables, writes drafts only, ops logs, the job queue; no exam, no approvals, no people |
| `worker_exam` | yes | Module 2 worker | nothing yet |
| `anon` | – | – | nothing (Data API off) |

The API and worker refuse to start a connection as `postgres`, `service_role`,
`supabase_admin` or any role with superuser/BYPASSRLS (`viit_core.db`).

Passwords are **not** in migrations.
- **Local/CI:** `supabase/seed.sql` sets throwaway passwords (`*-local-only`).
- **Staging/production:** the technical owner sets them once after the first `supabase db push`:
  ```sql
  alter role api_app password '<generated>';
  alter role worker_app password '<generated>';
  ```
  and stores them only in the VM's `.env` (`DATABASE_URL`, `WORKER_DATABASE_URL`). Through the
  Supavisor transaction pooler the user name is `api_app.<project-ref>` on port 6543.

## Notes for reviewers
- Roles are looked up in `app.user_roles` by the JWT `sub` on every request (not read from the
  token), so role changes and deactivation take effect immediately.
- `ops.audit_log`, `ops.llm_calls` and `app.approvals` are append-only: no UPDATE/DELETE grants,
  plus triggers that reject UPDATE/DELETE/TRUNCATE even for the table owner. A migration that
  must change history has to drop those triggers explicitly.
- Lesson plan `status` can only change by inserting into `app.approvals` (column-level grants +
  trigger); the trigger checks the current state/version and blocks self-approval.
