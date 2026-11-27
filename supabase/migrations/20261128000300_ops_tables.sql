-- Phase 2: operations tables (audit, LLM call log, workflow executions).

-- ---------------------------------------------------------------- audit_log (append-only)
create table ops.audit_log (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  actor_id uuid references app.profiles (id) on delete set null,  -- null for system/worker actions
  actor_kind text not null default 'user' check (actor_kind in ('user', 'worker', 'system')),
  action text not null,  -- e.g. 'department.create', 'offering.update', 'lesson_plan.approve'
  entity_type text,
  entity_id text,
  department_id uuid,
  correlation_id text,
  details jsonb not null default '{}'::jsonb  -- ids and field names only; never document text
);
create index audit_log_entity_idx on ops.audit_log (entity_type, entity_id);
create index audit_log_actor_created_idx on ops.audit_log (actor_id, created_at);
create index audit_log_created_at_idx on ops.audit_log (created_at);

-- No UPDATE/DELETE/TRUNCATE for anyone, including table owners. A migration that
-- genuinely needs to change history must drop these triggers explicitly.
create trigger audit_log_append_only
  before update or delete on ops.audit_log
  for each row execute function app.forbid_mutation();
create trigger audit_log_no_truncate
  before truncate on ops.audit_log
  for each statement execute function app.forbid_mutation();

-- ---------------------------------------------------------------- workflow executions
create table ops.workflow_executions (
  id uuid primary key default gen_random_uuid(),
  job_id bigint,                -- procrastinate job id
  graph text not null,          -- LangGraph graph name
  thread_id text,               -- LangGraph checkpointer thread
  status text not null default 'queued'
    check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
  started_at timestamptz,
  ended_at timestamptz,
  error_code text,
  requested_by uuid references app.profiles (id) on delete set null,
  offering_id uuid references app.course_offerings (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index workflow_executions_requested_by_idx on ops.workflow_executions (requested_by);
create index workflow_executions_offering_id_idx on ops.workflow_executions (offering_id);
create index workflow_executions_job_id_idx on ops.workflow_executions (job_id);
create trigger set_updated_at before update on ops.workflow_executions
  for each row execute function app.set_updated_at();

-- ---------------------------------------------------------------- llm_calls (one row per call, rule 6)
create table ops.llm_calls (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  workflow_id uuid references ops.workflow_executions (id) on delete set null,
  node text,
  model text not null,
  prompt_name text not null,
  prompt_version text not null,
  input_tokens integer not null default 0 check (input_tokens >= 0),
  output_tokens integer not null default 0 check (output_tokens >= 0),
  thinking_tokens integer not null default 0 check (thinking_tokens >= 0),
  latency_ms integer check (latency_ms >= 0),
  cost_usd numeric(12, 6) not null default 0,
  schema_valid boolean not null,
  rules_passed boolean,
  error_code text,
  retry_count smallint not null default 0 check (retry_count >= 0),
  sealed boolean not null default false  -- true: exam lane, no text stored anywhere
);
create index llm_calls_workflow_id_idx on ops.llm_calls (workflow_id);
create index llm_calls_prompt_idx on ops.llm_calls (prompt_name, prompt_version);
create index llm_calls_created_at_idx on ops.llm_calls (created_at);

create trigger llm_calls_append_only
  before update or delete on ops.llm_calls
  for each row execute function app.forbid_mutation();
