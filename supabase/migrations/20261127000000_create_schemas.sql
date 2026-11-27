-- Phase 1: create the three application schemas only. No tables yet.
--   app  : courses, lesson plans, course files, materials, resources, users/roles
--   ops  : jobs metadata, llm_calls, audit, LangGraph checkpointer (later)
--   exam : question papers and blueprints (sealed lane)
-- The Data API is off; FastAPI is the only door. Grants are added per table later.

create schema if not exists app;
create schema if not exists ops;
create schema if not exists exam;

revoke all on schema app, ops, exam from public;
revoke all on schema app, ops, exam from anon;

comment on schema app is 'Academic content: courses, plans, course files, materials, resources.';
comment on schema ops is 'Operations: jobs, LLM call log, audit, workflow checkpoints.';
comment on schema exam is 'Sealed lane: blueprints and question papers. Never exported to side channels.';
