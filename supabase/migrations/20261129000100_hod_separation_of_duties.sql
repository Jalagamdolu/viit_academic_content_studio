-- Separation of duties for HoDs, plus editor tracking.
--
-- Before: a HoD could edit any draft in their department and then approve it.
-- After:
--   * WRITE access to course content = the offering's assigned faculty only (a HoD writes
--     only where they are the assigned faculty).
--   * Department level, a HoD can read, comment (approval comments), request changes,
--     approve and release. No edits.
--   * Every editable content row records last_edited_by (set by trigger, unforgeable).
--   * Lesson plans and syllabus versions accumulate edited_by[]; apply_approval() refuses an
--     approval by anyone who edited the version being approved.

-- ================================================================ read vs write helpers
-- Policies reference functions by OID, so renaming keeps every existing write policy
-- attached; the body is then narrowed to "assigned faculty only".
alter function app.can_access_offering_content(uuid) rename to can_write_offering_content;

create or replace function app.can_write_offering_content(offering uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
      from app.course_offerings o
     where o.id = offering
       and o.faculty_id = app.current_user_id()
       and app.has_role('faculty')
  );
$$;

create function app.can_read_offering_content(offering uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select app.can_write_offering_content(offering)
      or app.is_hod_of(app.offering_department_id(offering));
$$;
revoke execute on function app.can_read_offering_content(uuid) from public;
grant execute on function app.can_read_offering_content(uuid) to authenticated, worker_app;

-- Read policies: owner faculty OR HoD of the department (OR IQAC on final states).
alter policy source_documents_read on app.source_documents
  using (app.can_read_offering_content(offering_id));

alter policy syllabus_versions_read on app.syllabus_versions
  using (
    app.can_read_offering_content(offering_id)
    or ((select app.has_role('iqac')) and status in ('confirmed', 'locked'))
  );

alter policy units_read on app.units
  using (
    app.can_read_offering_content(app.syllabus_offering_id(syllabus_version_id))
    or ((select app.has_role('iqac'))
        and app.syllabus_status_of(syllabus_version_id) in ('confirmed', 'locked'))
  );

alter policy course_outcomes_read on app.course_outcomes
  using (
    app.can_read_offering_content(app.syllabus_offering_id(syllabus_version_id))
    or ((select app.has_role('iqac'))
        and app.syllabus_status_of(syllabus_version_id) in ('confirmed', 'locked'))
  );

alter policy topics_read on app.topics
  using (
    app.can_read_offering_content(app.syllabus_offering_id(app.unit_syllabus_version_id(unit_id)))
    or ((select app.has_role('iqac'))
        and app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) in ('confirmed', 'locked'))
  );

alter policy co_po_mappings_read on app.co_po_mappings
  using (
    app.can_read_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    or ((select app.has_role('iqac'))
        and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('confirmed', 'locked'))
  );

alter policy lesson_plans_read on app.lesson_plans
  using (
    app.can_read_offering_content(offering_id)
    or ((select app.has_role('iqac')) and status in ('approved', 'released'))
  );

alter policy lesson_sessions_read on app.lesson_sessions
  using (
    app.can_read_offering_content(app.lesson_plan_offering_id(lesson_plan_id))
    or ((select app.has_role('iqac')) and app.lesson_plan_status_of(lesson_plan_id) in ('approved', 'released'))
  );

alter policy output_versions_read on app.output_versions
  using (
    app.can_read_offering_content(offering_id)
    or ((select app.has_role('iqac')) and app.entity_state(entity_type, entity_id) in ('approved', 'released'))
  );

alter policy approvals_read on app.approvals
  using (app.can_read_offering_content(offering_id));

-- Submitting is an owner action (unchanged expression, now owner-only via the rename);
-- approve / request changes / release stays with the HoD of the department.

-- ================================================================ editor tracking
alter table app.source_documents   add column last_edited_by uuid references app.profiles (id) on delete set null;
alter table app.syllabus_versions  add column last_edited_by uuid references app.profiles (id) on delete set null,
                                   add column edited_by uuid[] not null default '{}';
alter table app.units              add column last_edited_by uuid references app.profiles (id) on delete set null;
alter table app.topics             add column last_edited_by uuid references app.profiles (id) on delete set null;
alter table app.course_outcomes    add column last_edited_by uuid references app.profiles (id) on delete set null;
alter table app.co_po_mappings     add column last_edited_by uuid references app.profiles (id) on delete set null;
alter table app.lesson_plans       add column last_edited_by uuid references app.profiles (id) on delete set null,
                                   add column edited_by uuid[] not null default '{}';
alter table app.lesson_sessions    add column last_edited_by uuid references app.profiles (id) on delete set null;

-- Stamps the signed-in user (from the JWT claims) on every insert/update. Worker writes
-- have no claims and keep whatever the worker set (NULL = drafted by the system/AI).
-- Skipped while app.apply_approval() moves a status, so approvers are not "editors".
create function app.stamp_last_edited_by()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  uid uuid := app.current_user_id();
begin
  if current_setting('app.applying_approval', true) = 'on' then
    return new;
  end if;
  if uid is not null then
    new.last_edited_by := uid;
  end if;
  return new;
end;
$$;

-- Same for the versioned parents, which also accumulate every editor.
create function app.stamp_version_editor()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  uid uuid := app.current_user_id();
begin
  if current_setting('app.applying_approval', true) = 'on' then
    return new;
  end if;
  if uid is not null then
    new.last_edited_by := uid;
    if not (uid = any (new.edited_by)) then
      new.edited_by := new.edited_by || uid;
    end if;
  end if;
  return new;
end;
$$;

-- Child edits mark the parent version as edited by the same person.
create function app.note_syllabus_editor()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := app.current_user_id();
  sv uuid;
begin
  if uid is null then
    return null;
  end if;
  if tg_table_name in ('units', 'course_outcomes') then
    if tg_op = 'DELETE' then sv := old.syllabus_version_id; else sv := new.syllabus_version_id; end if;
  elsif tg_table_name = 'topics' then
    if tg_op = 'DELETE' then sv := app.unit_syllabus_version_id(old.unit_id);
    else sv := app.unit_syllabus_version_id(new.unit_id); end if;
  elsif tg_table_name = 'co_po_mappings' then
    if tg_op = 'DELETE' then sv := app.course_outcome_syllabus_version_id(old.course_outcome_id);
    else sv := app.course_outcome_syllabus_version_id(new.course_outcome_id); end if;
  end if;
  update app.syllabus_versions
     set edited_by = edited_by || uid, last_edited_by = uid
   where id = sv and not (uid = any (edited_by));
  return null;
end;
$$;

create function app.note_lesson_plan_editor()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := app.current_user_id();
  lp uuid;
begin
  if uid is null then
    return null;
  end if;
  if tg_op = 'DELETE' then lp := old.lesson_plan_id; else lp := new.lesson_plan_id; end if;
  update app.lesson_plans
     set edited_by = edited_by || uid, last_edited_by = uid
   where id = lp and not (uid = any (edited_by));
  return null;
end;
$$;
revoke execute on function app.note_syllabus_editor() from public;
revoke execute on function app.note_lesson_plan_editor() from public;

create trigger stamp_last_edited_by before insert or update on app.source_documents
  for each row execute function app.stamp_last_edited_by();
create trigger stamp_last_edited_by before insert or update on app.units
  for each row execute function app.stamp_last_edited_by();
create trigger stamp_last_edited_by before insert or update on app.topics
  for each row execute function app.stamp_last_edited_by();
create trigger stamp_last_edited_by before insert or update on app.course_outcomes
  for each row execute function app.stamp_last_edited_by();
create trigger stamp_last_edited_by before insert or update on app.co_po_mappings
  for each row execute function app.stamp_last_edited_by();
create trigger stamp_last_edited_by before insert or update on app.lesson_sessions
  for each row execute function app.stamp_last_edited_by();
create trigger stamp_version_editor before insert or update on app.syllabus_versions
  for each row execute function app.stamp_version_editor();
create trigger stamp_version_editor before insert or update on app.lesson_plans
  for each row execute function app.stamp_version_editor();

create trigger note_syllabus_editor after insert or update or delete on app.units
  for each row execute function app.note_syllabus_editor();
create trigger note_syllabus_editor after insert or update or delete on app.topics
  for each row execute function app.note_syllabus_editor();
create trigger note_syllabus_editor after insert or update or delete on app.course_outcomes
  for each row execute function app.note_syllabus_editor();
create trigger note_syllabus_editor after insert or update or delete on app.co_po_mappings
  for each row execute function app.note_syllabus_editor();
create trigger note_lesson_plan_editor after insert or update or delete on app.lesson_sessions
  for each row execute function app.note_lesson_plan_editor();

-- ================================================================ apply_approval: editors cannot approve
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
  end if;
  perform set_config('app.applying_approval', 'off', true);
  return new;
end;
$$;
revoke execute on function app.apply_approval() from public;

-- ================================================================ jobs: owner and their HoD (not admin)
create function app.can_read_job(requested_by uuid, offering uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select requested_by = app.current_user_id()
      or (offering is not null and app.is_hod_of(app.offering_department_id(offering)));
$$;
revoke execute on function app.can_read_job(uuid, uuid) from public;
grant execute on function app.can_read_job(uuid, uuid) to authenticated;

alter policy workflow_executions_read on ops.workflow_executions
  using (app.can_read_job(requested_by, offering_id));
