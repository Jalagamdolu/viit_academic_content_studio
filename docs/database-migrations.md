# Database migrations

**Rule:** the database must be fully rebuildable from `supabase/migrations/` alone.
Nothing creates tables when the API or worker starts.

## Current state (Phase 1)
- `20261127000000_create_schemas.sql` creates the `app`, `ops` and `exam` schemas only.
- The worker connects through Procrastinate and, if the queue tables are missing, logs
  `worker.queue_schema_missing` and retries every 30 s. It never creates them itself.

## TODO(phase-2): Procrastinate schema -> migration
1. Add a migration `<ts>_procrastinate_schema.sql` that starts with
   `create schema if not exists procrastinate; set local search_path to procrastinate;`
2. Append the output of `uv run procrastinate schema --read` (the SQL for the installed
   Procrastinate version) unchanged.
3. Grant the worker role usage on the schema; revoke from `anon`/`authenticated`.
4. Record the Procrastinate version in the migration header.
5. On every Procrastinate upgrade, copy the matching files from
   `procrastinate/sql/migrations/` into new Supabase migrations (wrapped with the same
   `search_path`). Never run `procrastinate schema --apply` against a real database.

The worker connects with `search_path=procrastinate` (see `viit_worker/app.py`).

## TODO(phase-2): LangGraph checkpointer -> migration
`PostgresSaver.setup()` creates its tables at runtime, which breaks the rule. Instead:
1. Run `setup()` once against a throwaway local database with `search_path=ops`.
2. `pg_dump --schema-only --schema=ops` and keep only the checkpointer tables and indexes.
3. Save that SQL as `<ts>_langgraph_checkpointer.sql`, noting the
   `langgraph-checkpoint-postgres` version in the header.
4. Application code never calls `setup()`.
5. On upgrades, repeat steps 1–3 and write a diff migration.

## Everyday workflow
```
npx supabase migration new <name>   # create a file
npx supabase db reset               # rebuild local DB from migrations + seed
npx supabase test db                # pgTAP
```
