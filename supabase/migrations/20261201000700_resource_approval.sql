-- Module 4: resource lists through the approval state machine, client writes for review,
-- IQAC reads approved/released lists, curate/re-check jobs allowed.

-- ================================================================ enqueue allow-list
-- (also lists the Module 2/3 tasks so the allow-list changes once)
create or replace function app.enqueue_job(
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
  if p_task not in ('viit:syllabus_extract', 'viit:co_po_suggest', 'viit:lesson_plan_generate',
                    'viit:resource_curate', 'viit:resource_recheck',
                    'viit:paper_generate', 'viit:material_ingest', 'viit:material_generate') then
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

-- ================================================================ approvals
create or replace function app.entity_state(et app.entity_type, eid uuid) returns app.approval_state
language sql stable security definer set search_path = '' as $$
  select case et
    when 'lesson_plan' then (select l.status from app.lesson_plans l where l.id = eid)
    when 'course_file' then (select f.status from app.course_files f where f.id = eid)
    when 'resource_list' then (select r.status from app.resource_lists r where r.id = eid)
  end;
$$;

create or replace function app.apply_approval()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  current_state app.approval_state;
  current_version integer;
  entity_offering uuid;
  entity_creator uuid;
  entity_editors uuid[];
  entity_last_editor uuid;
  entity_checklist jsonb;
  offering_faculty uuid;
  last_submitter uuid;
begin
  if not app.is_valid_transition(new.from_state, new.to_state) then
    raise exception 'invalid transition % -> %', new.from_state, new.to_state using errcode = '23514';
  end if;

  if new.entity_type = 'lesson_plan' then
    select lp.status, lp.version, lp.offering_id, lp.created_by, lp.edited_by, lp.last_edited_by
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor
      from app.lesson_plans lp
     where lp.id = new.entity_id
       for update;
  elsif new.entity_type = 'course_file' then
    select cf.status, cf.version, cf.offering_id, cf.created_by, cf.edited_by, cf.last_edited_by, cf.checklist
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor,
           entity_checklist
      from app.course_files cf
     where cf.id = new.entity_id
       for update;
  elsif new.entity_type = 'resource_list' then
    select rl.status, rl.version, rl.offering_id, rl.created_by, rl.edited_by, rl.last_edited_by,
           rl.validation_report
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor,
           entity_checklist
      from app.resource_lists rl
     where rl.id = new.entity_id
       for update;
  else
    raise exception 'unsupported entity_type %', new.entity_type using errcode = '22023';
  end if;

  if not found then
    raise exception 'entity not found' using errcode = '23503';
  end if;
  if entity_offering <> new.offering_id then
    raise exception 'offering mismatch' using errcode = '23514';
  end if;
  if current_version <> new.entity_version or current_state <> new.from_state then
    raise exception 'stale approval: entity is % v%', current_state, current_version
      using errcode = '40001';
  end if;
  -- Backstop for the server's rules: the stored report must have passed.
  if new.entity_type = 'resource_list' and new.to_state = 'submitted'
     and coalesce(entity_checklist ->> 'passed', 'false') <> 'true' then
    raise exception 'the resource list does not pass the rules' using errcode = '23514';
  end if;
  -- Backstop for the server's completeness check: no missing required section.
  if new.entity_type = 'course_file' and new.to_state = 'submitted'
     and coalesce(entity_checklist ->> 'complete', 'false') <> 'true' then
    raise exception 'the course file has missing sections' using errcode = '23514';
  end if;

  if new.to_state in ('approved', 'changes_requested', 'released') then
    select o.faculty_id into offering_faculty
      from app.course_offerings o where o.id = new.offering_id;
    select a.actor_id into last_submitter
      from app.approvals a
     where a.entity_type = new.entity_type and a.entity_id = new.entity_id
       and a.to_state = 'submitted'
     order by a.created_at desc
     limit 1;
    if new.actor_id in (entity_creator, offering_faculty, last_submitter) then
      raise exception 'self-approval is not allowed' using errcode = '42501';
    end if;
    if new.actor_id = entity_last_editor or new.actor_id = any (entity_editors) then
      raise exception 'an editor of this version cannot approve it' using errcode = '42501';
    end if;
  end if;

  perform set_config('app.applying_approval', 'on', true);
  if new.entity_type = 'lesson_plan' then
    update app.lesson_plans set status = new.to_state where id = new.entity_id;
  elsif new.entity_type = 'course_file' then
    update app.course_files set status = new.to_state where id = new.entity_id;
  else
    update app.resource_lists set status = new.to_state where id = new.entity_id;
    if new.to_state = 'approved' then
      -- what documents and the Sheet show: our own title, confirmed at approval
      update app.resource_items
         set confirmed_title = coalesce(confirmed_title, left(source_title, 300), url)
       where resource_list_id = new.entity_id and not removed;
    end if;
  end if;
  perform set_config('app.applying_approval', 'off', true);
  return new;
end;
$$;
revoke execute on function app.apply_approval() from public;

-- Approval renders documents for plans and course files; a resource list has no document.
-- Release still queues delivery (the Sheet + a link-only email).
create or replace function app.enqueue_output_jobs()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if new.to_state = 'approved' and new.entity_type <> 'resource_list' then
    perform app.defer_output_job('viit:render_output', new.offering_id, new.entity_type,
                                 new.entity_id, new.entity_version);
  elsif new.to_state = 'released' then
    perform app.defer_output_job('viit:deliver_output', new.offering_id, new.entity_type,
                                 new.entity_id, new.entity_version);
  end if;
  return null;
end;
$$;
revoke execute on function app.enqueue_output_jobs() from public;

-- ================================================================ review writes (owner, draft only)
create function app.resource_list_status_of(rl uuid) returns app.approval_state
language sql stable security definer set search_path = '' as $$
  select l.status from app.resource_lists l where l.id = rl;
$$;
revoke execute on function app.resource_list_status_of(uuid) from public;
grant execute on function app.resource_list_status_of(uuid) to authenticated, worker_app;

grant update (validation_report) on app.resource_lists to authenticated;
grant update (removed, position, confirmed_title, type, co_codes, unit_id) on app.resource_items to authenticated;
-- faculty-added URLs: link status always starts 'unchecked' (column not granted)
grant insert (resource_list_id, unit_id, url, type, confirmed_title, source, added_by, position, co_codes)
  on app.resource_items to authenticated;

create policy resource_lists_update on app.resource_lists for update to authenticated
  using (app.can_write_offering_content(offering_id) and status in ('draft', 'changes_requested'))
  with check (app.can_write_offering_content(offering_id));
create policy resource_items_update on app.resource_items for update to authenticated
  using (
    app.can_write_offering_content(app.resource_list_offering_id(resource_list_id))
    and app.resource_list_status_of(resource_list_id) in ('draft', 'changes_requested')
  )
  with check (app.can_write_offering_content(app.resource_list_offering_id(resource_list_id)));
create policy resource_items_insert on app.resource_items for insert to authenticated
  with check (
    source = 'faculty' and added_by = 'faculty'
    and app.can_write_offering_content(app.resource_list_offering_id(resource_list_id))
    and app.resource_list_status_of(resource_list_id) in ('draft', 'changes_requested')
  );

-- IQAC: approved/released lists only
alter policy resource_lists_read on app.resource_lists
  using (
    app.can_read_offering_content(offering_id)
    or ((select app.has_role('iqac')) and status in ('approved', 'released'))
  );
alter policy resource_items_read on app.resource_items
  using (
    app.can_read_offering_content(app.resource_list_offering_id(resource_list_id))
    or ((select app.has_role('iqac'))
        and app.resource_list_status_of(resource_list_id) in ('approved', 'released'))
  );

-- editing an item marks the list as edited by that person (editors cannot approve)
create function app.note_resource_list_editor()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := app.current_user_id();
  rl uuid;
begin
  if uid is null or current_setting('app.applying_approval', true) = 'on' then
    return null;
  end if;
  if tg_op = 'DELETE' then rl := old.resource_list_id; else rl := new.resource_list_id; end if;
  update app.resource_lists
     set edited_by = edited_by || uid, last_edited_by = uid
   where id = rl and not (uid = any (edited_by));
  return null;
end;
$$;
revoke execute on function app.note_resource_list_editor() from public;
create trigger note_resource_list_editor after insert or update on app.resource_items
  for each row execute function app.note_resource_list_editor();

-- ================================================================ delivery on release (Sheet)
alter table app.resource_lists
  add column sheet_file_id text,
  add column sheet_link text,
  add column delivered_at timestamptz;
grant update (sheet_file_id, sheet_link, delivered_at) on app.resource_lists to worker_app;
-- the worker may record delivery on a released list (its update policy otherwise covers drafts)
create policy worker_deliver on app.resource_lists for update to worker_app
  using (status = 'released') with check (status = 'released');

-- "drafted by <model>" for readers of the list (ops.llm_calls stays admin-only)
create function app.resource_list_draft_models(p_list uuid)
returns table (model text, calls integer)
language sql
stable
security definer
set search_path = ''
as $$
  select c.model, count(*)::integer
    from app.resource_lists l
    join ops.llm_calls c on c.workflow_id = l.workflow_execution_id and c.schema_valid
   where l.id = p_list
     and (
       app.can_read_offering_content(l.offering_id)
       or ((select app.has_role('iqac')) and l.status in ('approved', 'released'))
     )
   group by c.model
   order by count(*) desc, c.model;
$$;
revoke execute on function app.resource_list_draft_models(uuid) from public;
grant execute on function app.resource_list_draft_models(uuid) to authenticated;
