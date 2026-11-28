-- Phase 3 follow-ups: model fallback bookkeeping, busy status, generic enqueue with queues.

-- Which model answered vs which the task asked for, and the thinking level sent.
alter table ops.llm_calls
  add column requested_model text,
  add column thinking_level text check (thinking_level in ('minimal', 'low', 'medium', 'high'));

-- Live sub-status for the UI ("AI service busy, retrying").
alter table ops.workflow_executions
  add column status_detail text check (status_detail in ('llm_busy'));

-- ================================================================ one enqueue function for every task
-- The API runs as `authenticated` and has no access to the procrastinate schema; this is the
-- only way it can queue work. It allows a fixed list of tasks, checks the caller may write
-- the offering's content, records the execution (thread id = execution id, for LangGraph),
-- and defers exactly one job with the given queueing lock. Re-using an idempotency key
-- returns the existing job. `p_queue` lets tests use their own queue so a running worker
-- never picks their jobs up.
drop function app.enqueue_syllabus_extract(uuid, text);

create function app.enqueue_job(
  p_task text,
  p_offering_id uuid,
  p_args jsonb,
  p_lock text,
  p_idempotency_key text,
  p_queue text default 'default',
  p_source_document_id uuid default null
)
returns table (execution_id uuid, job_id bigint, created boolean)
language plpgsql
security definer
set search_path = procrastinate, pg_catalog
as $$
declare
  existing record;
  new_execution uuid;
  new_job bigint;
begin
  if p_task not in ('viit:syllabus_extract', 'viit:co_po_suggest', 'viit:lesson_plan_generate') then
    raise exception 'unknown task %', p_task using errcode = '22023';
  end if;
  if p_queue !~ '^[a-z0-9_]{1,63}$' then
    raise exception 'invalid queue name' using errcode = '22023';
  end if;
  if p_lock is null or length(p_lock) > 200 or p_idempotency_key is null or length(p_idempotency_key) > 200 then
    raise exception 'invalid lock or idempotency key' using errcode = '22023';
  end if;
  if not app.can_write_offering_content(p_offering_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if p_source_document_id is not null and not exists (
    select 1 from app.source_documents d where d.id = p_source_document_id and d.offering_id = p_offering_id
  ) then
    raise exception 'source document does not belong to the offering' using errcode = '23503';
  end if;

  select w.id, w.job_id into existing
    from ops.workflow_executions w where w.idempotency_key = p_idempotency_key;
  if found then
    return query select existing.id, existing.job_id, false;
    return;
  end if;

  new_execution := gen_random_uuid();
  insert into ops.workflow_executions
    (id, graph, status, requested_by, offering_id, source_document_id, idempotency_key, thread_id)
  values
    (new_execution, replace(p_task, 'viit:', ''), 'queued', app.current_user_id(), p_offering_id,
     p_source_document_id, p_idempotency_key, new_execution::text);

  select (procrastinate_defer_jobs_v2(array[
    row(p_queue, p_task, 0, p_lock, p_lock,
        coalesce(p_args, '{}'::jsonb) || jsonb_build_object('execution_id', new_execution),
        null, null)::procrastinate_job_to_defer_v2
  ]))[1] into new_job;

  update ops.workflow_executions set job_id = new_job where id = new_execution;
  return query select new_execution, new_job, true;
end;
$$;
revoke execute on function app.enqueue_job(text, uuid, jsonb, text, text, text, uuid) from public;
grant execute on function app.enqueue_job(text, uuid, jsonb, text, text, text, uuid) to authenticated;
