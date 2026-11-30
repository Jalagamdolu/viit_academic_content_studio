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
| `20261130000100_phase3_followups.sql` | `llm_calls.requested_model/thinking_level`, job `status_detail`, generic `app.enqueue_job()` with queues |
| `20261130000200_module1_core.sql` | timetable slots, `last_instruction_date`, CO–PO matrices (+ guards), lesson session content columns, column-level grants |
| `20261130000300_langgraph_checkpointer.sql` | LangGraph checkpoint tables in `ops` (generated) |
| `20261129000200_syllabus_extraction.sql` | `course-files` bucket; source-document and syllabus-version columns; locked versions immutable; `llm_calls` reuse columns; job statuses; `app.enqueue_syllabus_extract()` |

## Procrastinate schema (done)
The migration was generated with:

```
uv run procrastinate schema --read
```

On Windows set `PYTHONIOENCODING=utf-8` before piping it into a file, or the console code page
mangles non-ASCII characters (the first export had a Windows-1252 dash in a comment; fixed).

wrapped as `create schema if not exists procrastinate; set search_path to procrastinate, pg_catalog;`
… generated SQL … `reset search_path;` followed by the `worker_app` grants. The worker
connects with `search_path=procrastinate` (see `viit_worker/app.py`).

**On a Procrastinate upgrade:** never run `procrastinate schema --apply`. Instead:
1. `uv run procrastinate schema --migrations-path` prints the folder of upstream migration files.
2. Copy each new file (newer than the version in our migration header) into a new Supabase
   migration, wrapped with the same `set search_path to procrastinate, pg_catalog;` / `reset search_path;`.
3. Re-run the grants block at the end of `20261128000600_procrastinate_schema.sql` for new objects.

## LangGraph checkpointer (done, Phase 4)
`AsyncPostgresSaver.setup()` would create tables at runtime, which breaks the rule, so the
worker never calls it. The migration was generated from the library's own migration list:

```
uv run python supabase/scripts/export_langgraph_checkpointer.py > supabase/migrations/<ts>_langgraph_checkpointer.sql
```

The script takes `BasePostgresSaver.MIGRATIONS` (versions 0..9 for
langgraph-checkpoint-postgres 3.2.1), puts the tables in `ops`, turns
`CREATE INDEX CONCURRENTLY` into `CREATE INDEX` (migrations run in a transaction), records the
versions in `ops.checkpoint_migrations` (so a stray `setup()` is a no-op), and adds RLS +
grants for `worker_app` only. The worker's checkpointer pool connects as `worker_app` with
`search_path=ops`, autocommit, dict rows and prepared statements off; checkpoints use strict
msgpack (`LANGGRAPH_STRICT_MSGPACK=true`).

**On an upgrade:** re-run the script, diff it with the existing migration, and put only the
new versions into a new migration (never edit the applied one).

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
