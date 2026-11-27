# 0003. Procrastinate over Celery

- Status: Accepted
- Date: 2026-11-27

## Context
Long work (extraction, drafting, rendering, delivery) must run outside API requests. We already run Postgres and want as few services as possible on one VM.

## Decision
Use Procrastinate, a Postgres-backed job queue, in its own `procrastinate` schema. Its tables are created by `supabase/migrations` only, never at startup (see `docs/database-migrations.md`).

## Consequences
- No Redis or RabbitMQ to run, back up or secure.
- Jobs can be enqueued in the same transaction as the data they refer to.
- Throughput is lower than Celery, which is fine at VIIT's scale.
- Procrastinate upgrades require copying its schema migrations into ours.
