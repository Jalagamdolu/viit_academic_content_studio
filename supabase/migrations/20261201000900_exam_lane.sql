-- Module 2: question papers in the sealed lane.
-- Everything about a paper lives in the `exam` schema and the private `sealed-papers` bucket.
-- Reads: the owner faculty and their HoD only (never IQAC, never admin). The worker touches
-- exam data only as worker_exam; worker_app has no exam access. Downloads are watermarked
-- and logged (exam.download_log). Synthetic data only until a paid key is configured.

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('sealed-papers', 'sealed-papers', false, 20971520,
        array['application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'])
on conflict (id) do update set public = false;

-- ================================================================ tables
create table exam.blueprints (
  id uuid primary key default gen_random_uuid(),
  name text not null unique,
  spec jsonb not null,  -- viit_rules.blueprint.BlueprintSpec
  synthetic boolean not null default true,
  created_at timestamptz not null default now()
);

create table exam.question_bank (
  id uuid primary key default gen_random_uuid(),
  course_code text not null,
  unit_number integer not null check (unit_number > 0),
  co_code text,
  bloom_level text check (bloom_level in ('L1', 'L2', 'L3', 'L4', 'L5', 'L6')),
  marks integer check (marks > 0),
  text text not null check (length(text) between 5 and 2000),
  synthetic boolean not null default true,
  created_at timestamptz not null default now()
);
create index question_bank_course_idx on exam.question_bank (course_code, unit_number);

create table exam.question_papers (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  syllabus_version_id uuid not null references app.syllabus_versions (id) on delete restrict,
  blueprint_id uuid not null references exam.blueprints (id) on delete restrict,
  version integer not null default 1 check (version > 0),
  status app.approval_state not null default 'draft',  -- changed only by app.approvals
  synthetic boolean not null default true,
  validation_report jsonb,
  workflow_execution_id uuid unique references ops.workflow_executions (id) on delete set null,
  created_by uuid references app.profiles (id) on delete set null,
  last_edited_by uuid references app.profiles (id) on delete set null,
  edited_by uuid[] not null default '{}',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint question_papers_offering_version_key unique (offering_id, version)
);
create index question_papers_syllabus_idx on exam.question_papers (syllabus_version_id);
create index question_papers_blueprint_idx on exam.question_papers (blueprint_id);
create index question_papers_created_by_idx on exam.question_papers (created_by);
create index question_papers_last_edited_by_idx on exam.question_papers (last_edited_by);
create trigger set_updated_at before update on exam.question_papers
  for each row execute function app.set_updated_at();
create trigger stamp_version_editor before insert or update on exam.question_papers
  for each row execute function app.stamp_version_editor();

create table exam.paper_questions (
  id uuid primary key default gen_random_uuid(),
  paper_id uuid not null references exam.question_papers (id) on delete cascade,
  part text not null,
  slot integer not null check (slot > 0),
  position integer not null default 0,
  text text not null check (length(text) between 1 and 2000),
  marks integer not null check (marks > 0),  -- from the blueprint, never from the model
  unit_number integer,
  co_code text,
  bloom_level text check (bloom_level in ('L1', 'L2', 'L3', 'L4', 'L5', 'L6')),
  tagged_bloom text check (tagged_bloom in ('L1', 'L2', 'L3', 'L4', 'L5', 'L6')),  -- blind tagger
  tagged_co text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint paper_questions_slot_key unique (paper_id, part, slot)
);
create trigger set_updated_at before update on exam.paper_questions
  for each row execute function app.set_updated_at();

create table exam.paper_outputs (
  id uuid primary key default gen_random_uuid(),
  paper_id uuid not null references exam.question_papers (id) on delete cascade,
  version integer not null,
  docx_path text not null,
  pdf_path text not null,
  docx_sha256 text not null check (docx_sha256 ~ '^[0-9a-f]{64}$'),
  pdf_sha256 text not null check (pdf_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now(),
  constraint paper_outputs_version_key unique (paper_id, version)
);

create table exam.download_log (
  id bigint generated always as identity primary key,
  paper_id uuid not null references exam.question_papers (id) on delete cascade,
  output_id uuid not null references exam.paper_outputs (id) on delete cascade,
  user_id uuid not null references app.profiles (id) on delete restrict,
  format text not null check (format in ('pdf')),
  downloaded_at timestamptz not null default now()
);
create index download_log_paper_idx on exam.download_log (paper_id);
create index download_log_user_idx on exam.download_log (user_id);
create index download_log_output_idx on exam.download_log (output_id);

-- ================================================================ helpers (in app: no exam usage needed)
create function app.question_paper_offering_id(p uuid) returns uuid
language sql stable security definer set search_path = '' as $$
  select q.offering_id from exam.question_papers q where q.id = p;
$$;
create function app.question_paper_status_of(p uuid) returns app.approval_state
language sql stable security definer set search_path = '' as $$
  select q.status from exam.question_papers q where q.id = p;
$$;
revoke execute on function app.question_paper_offering_id(uuid), app.question_paper_status_of(uuid) from public;
grant execute on function app.question_paper_offering_id(uuid), app.question_paper_status_of(uuid)
  to authenticated, worker_exam;

create function app.note_question_paper_editor()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := app.current_user_id();
begin
  if uid is null or current_setting('app.applying_approval', true) = 'on' then
    return null;
  end if;
  update exam.question_papers
     set edited_by = edited_by || uid, last_edited_by = uid
   where id = new.paper_id and not (uid = any (edited_by));
  return null;
end;
$$;
revoke execute on function app.note_question_paper_editor() from public;
create trigger note_question_paper_editor after update on exam.paper_questions
  for each row execute function app.note_question_paper_editor();

-- ================================================================ grants + RLS
alter table exam.blueprints enable row level security;
alter table exam.question_bank enable row level security;
alter table exam.question_papers enable row level security;
alter table exam.paper_questions enable row level security;
alter table exam.paper_outputs enable row level security;
alter table exam.download_log enable row level security;

grant usage on schema exam to authenticated, worker_exam;
-- users (via the API): read their papers; edit question text/tags while a draft; log downloads.
-- No access to the question bank or blueprints' internals beyond reading the blueprint list.
grant select on exam.blueprints, exam.question_papers, exam.paper_questions, exam.paper_outputs,
  exam.download_log to authenticated;
grant update (validation_report) on exam.question_papers to authenticated;
grant update (text, unit_number, co_code, bloom_level) on exam.paper_questions to authenticated;
grant insert (paper_id, output_id, user_id, format) on exam.download_log to authenticated;
-- worker_exam: the whole exam lane, nothing else (no app/ops/procrastinate grants)
grant select on all tables in schema exam to worker_exam;
grant insert on exam.question_papers, exam.paper_questions, exam.paper_outputs to worker_exam;
grant update (validation_report) on exam.question_papers to worker_exam;
grant update (text, unit_number, co_code, bloom_level, tagged_bloom, tagged_co, position)
  on exam.paper_questions to worker_exam;
grant delete on exam.paper_questions to worker_exam;

create policy blueprints_read on exam.blueprints for select to authenticated
  using ((select app.is_active_user()));
create policy papers_read on exam.question_papers for select to authenticated
  using (app.can_read_offering_content(offering_id));
create policy papers_update on exam.question_papers for update to authenticated
  using (app.can_write_offering_content(offering_id) and status in ('draft', 'changes_requested'))
  with check (app.can_write_offering_content(offering_id));
create policy questions_read on exam.paper_questions for select to authenticated
  using (app.can_read_offering_content(app.question_paper_offering_id(paper_id)));
create policy questions_update on exam.paper_questions for update to authenticated
  using (
    app.can_write_offering_content(app.question_paper_offering_id(paper_id))
    and app.question_paper_status_of(paper_id) in ('draft', 'changes_requested')
  )
  with check (app.can_write_offering_content(app.question_paper_offering_id(paper_id)));
create policy outputs_read on exam.paper_outputs for select to authenticated
  using (app.can_read_offering_content(app.question_paper_offering_id(paper_id)));
create policy downloads_read on exam.download_log for select to authenticated
  using (app.can_read_offering_content(app.question_paper_offering_id(paper_id)));
create policy downloads_insert on exam.download_log for insert to authenticated
  with check (
    user_id = (select app.current_user_id())
    and app.can_read_offering_content(app.question_paper_offering_id(paper_id))
    and app.question_paper_status_of(paper_id) in ('approved', 'released')
  );

do $$
declare
  t text;
begin
  foreach t in array array['blueprints', 'question_bank', 'question_papers', 'paper_questions', 'paper_outputs', 'download_log']
  loop
    execute format('create policy worker_exam_read on exam.%I for select to worker_exam using (true)', t);
  end loop;
end;
$$;
create policy worker_exam_insert on exam.question_papers for insert to worker_exam with check (true);
create policy worker_exam_update on exam.question_papers for update to worker_exam
  using (status in ('draft', 'changes_requested')) with check (true);
create policy worker_exam_insert on exam.paper_questions for insert to worker_exam with check (true);
create policy worker_exam_update on exam.paper_questions for update to worker_exam
  using (app.question_paper_status_of(paper_id) in ('draft', 'changes_requested')) with check (true);
create policy worker_exam_delete on exam.paper_questions for delete to worker_exam
  using (app.question_paper_status_of(paper_id) in ('draft', 'changes_requested'));
create policy worker_exam_insert on exam.paper_outputs for insert to worker_exam
  with check (app.question_paper_status_of(paper_id) in ('approved', 'released'));

-- ================================================================ approvals
create or replace function app.entity_state(et app.entity_type, eid uuid) returns app.approval_state
language sql stable security definer set search_path = '' as $$
  select case et
    when 'lesson_plan' then (select l.status from app.lesson_plans l where l.id = eid)
    when 'course_file' then (select f.status from app.course_files f where f.id = eid)
    when 'resource_list' then (select r.status from app.resource_lists r where r.id = eid)
    when 'question_paper' then (select q.status from exam.question_papers q where q.id = eid)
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
  elsif new.entity_type = 'question_paper' then
    select qp.status, qp.version, qp.offering_id, qp.created_by, qp.edited_by, qp.last_edited_by,
           qp.validation_report
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor,
           entity_checklist
      from exam.question_papers qp
     where qp.id = new.entity_id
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
  if new.entity_type in ('resource_list', 'question_paper') and new.to_state = 'submitted'
     and coalesce(entity_checklist ->> 'passed', 'false') <> 'true' then
    raise exception 'the % does not pass the rules', replace(new.entity_type::text, '_', ' ')
      using errcode = '23514';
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
  elsif new.entity_type = 'question_paper' then
    update exam.question_papers set status = new.to_state where id = new.entity_id;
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

-- approval queues the sealed render (worker_exam); release delivers nothing anywhere.
create or replace function app.defer_output_job(
  p_task text, p_offering_id uuid, p_entity_type app.entity_type, p_entity_id uuid, p_version integer
)
returns uuid
language plpgsql
security definer
set search_path = procrastinate, pg_catalog
as $$
declare
  q text := coalesce(nullif(current_setting('app.job_queue', true), ''), 'default');
  kind text := replace(p_task, 'viit:', '');
  key text := kind || ':' || p_entity_type || ':' || p_entity_id || ':v' || p_version;
  ex uuid;
  job bigint;
begin
  if p_task not in ('viit:render_output', 'viit:deliver_output', 'viit:paper_render') then
    raise exception 'unknown task %', p_task using errcode = '22023';
  end if;
  if q !~ '^[a-z0-9_]{1,63}$' then
    raise exception 'invalid queue name' using errcode = '22023';
  end if;
  select w.id into ex from ops.workflow_executions w where w.idempotency_key = key;
  if found then
    return ex;
  end if;
  ex := gen_random_uuid();
  insert into ops.workflow_executions
    (id, graph, status, requested_by, offering_id, idempotency_key, thread_id)
  values (ex, kind, 'queued', app.current_user_id(), p_offering_id, key, ex::text);
  select (procrastinate_defer_jobs_v2(array[
    row(q, p_task, 0, 'output:' || p_entity_id, key,
        jsonb_build_object('entity_type', p_entity_type, 'entity_id', p_entity_id,
                           'entity_version', p_version, 'execution_id', ex),
        null, null)::procrastinate_job_to_defer_v2
  ]))[1] into job;
  update ops.workflow_executions set job_id = job where id = ex;
  return ex;
end;
$$;
revoke execute on function app.defer_output_job(text, uuid, app.entity_type, uuid, integer) from public;

create or replace function app.enqueue_output_jobs()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if new.entity_type = 'question_paper' then
    if new.to_state = 'approved' then
      perform app.defer_output_job('viit:paper_render', new.offering_id, new.entity_type,
                                   new.entity_id, new.entity_version);
    end if;
    return null;  -- papers are never delivered (no Drive, no email)
  end if;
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
