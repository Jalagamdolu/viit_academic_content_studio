-- Admin "Resume" for jobs stopped by the AI service (quota used up, or unavailable after
-- all retries). It requeues the SAME Procrastinate job row, so the
-- run keeps its execution id = LangGraph thread id and continues from its checkpoint.

-- Admins see only the minimum about stopped jobs (no course content).
create function app.resumable_jobs()
returns table (
  execution_id uuid, graph text, status text, error_code text, ended_at timestamptz,
  course_code text, section text, requested_by_name text, queue_status text
)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if not app.has_role('admin') then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  return query
    select w.id, w.graph, w.status, w.error_code, w.ended_at, c.code, o.section,
           p.full_name, j.status::text
      from ops.workflow_executions w
      left join app.course_offerings o on o.id = w.offering_id
      left join app.courses c on c.id = o.course_id
      left join app.profiles p on p.id = w.requested_by
      left join procrastinate.procrastinate_jobs j on j.id = w.job_id
     where w.status in ('needs_attention', 'failed')
       and w.error_code in ('LLM_QUOTA_EXHAUSTED', 'LLM_UNAVAILABLE')
     order by w.ended_at desc nulls last;
end;
$$;
revoke execute on function app.resumable_jobs() from public;
grant execute on function app.resumable_jobs() to authenticated;

create function app.resume_job(p_execution_id uuid)
returns bigint
language plpgsql
security definer
set search_path = procrastinate, pg_catalog
as $$
declare
  w record;
  queue_status procrastinate_job_status;
begin
  if not app.has_role('admin') then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select ex.id, ex.status, ex.error_code, ex.job_id into w
    from ops.workflow_executions ex where ex.id = p_execution_id for update;
  if not found then
    raise exception 'job not found' using errcode = '23503';
  end if;
  if w.status not in ('needs_attention', 'failed')
     or w.error_code is distinct from 'LLM_QUOTA_EXHAUSTED' and w.error_code is distinct from 'LLM_UNAVAILABLE' then
    raise exception 'only jobs stopped by LLM_QUOTA_EXHAUSTED or LLM_UNAVAILABLE can be resumed'
      using errcode = '22023';
  end if;
  select j.status into queue_status from procrastinate_jobs j where j.id = w.job_id for update;
  if queue_status is null then
    raise exception 'queue job is missing; nothing to resume' using errcode = '22023';
  end if;
  -- A parked or given-up job returned normally, so Procrastinate recorded it as succeeded
  -- (or failed if it raised). Either way the same row goes back to todo with fresh attempts;
  -- its args still carry the execution id, i.e. the LangGraph thread id.
  if queue_status not in ('succeeded', 'failed') then
    raise exception 'queue job is %, not finished; nothing to resume', queue_status::text
      using errcode = '22023';
  end if;
  begin
    update procrastinate_jobs
       set status = 'todo', attempts = 0, scheduled_at = now(), abort_requested = false
     where id = w.job_id;
  exception when unique_violation then
    raise exception 'another job with the same queueing lock is already queued'
      using errcode = '22023';
  end;
  insert into procrastinate_events (job_id, type) values (w.job_id, 'retried');
  perform pg_notify('procrastinate_queue_v1#' || (select queue_name from procrastinate_jobs where id = w.job_id),
                    json_build_object('type', 'job_inserted', 'job_id', w.job_id)::text);
  perform pg_notify('procrastinate_any_queue_v1',
                    json_build_object('type', 'job_inserted', 'job_id', w.job_id)::text);
  update ops.workflow_executions
     set status = 'queued', error_code = null, status_detail = null, ended_at = null
   where id = p_execution_id;
  return w.job_id;
end;
$$;
revoke execute on function app.resume_job(uuid) from public;
grant execute on function app.resume_job(uuid) to authenticated;
