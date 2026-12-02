-- Admin "Close" for jobs stopped by the AI service that nobody will resume (e.g. superseded by
-- a newer run). Status change only: the execution becomes 'cancelled'; its error code, times,
-- queue row and checkpoint stay as they were (history). It leaves app.resumable_jobs().

create function app.close_job(p_execution_id uuid)
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  w record;
begin
  if not app.has_role('admin') then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select ex.id, ex.status, ex.error_code into w
    from ops.workflow_executions ex where ex.id = p_execution_id for update;
  if not found then
    raise exception 'job not found' using errcode = '23503';
  end if;
  if w.status not in ('needs_attention', 'failed')
     or w.error_code is distinct from 'LLM_QUOTA_EXHAUSTED' and w.error_code is distinct from 'LLM_UNAVAILABLE' then
    raise exception 'only jobs stopped by LLM_QUOTA_EXHAUSTED or LLM_UNAVAILABLE can be closed'
      using errcode = '22023';
  end if;
  update ops.workflow_executions set status = 'cancelled' where id = p_execution_id;
end;
$$;
revoke execute on function app.close_job(uuid) from public;
grant execute on function app.close_job(uuid) to authenticated;
