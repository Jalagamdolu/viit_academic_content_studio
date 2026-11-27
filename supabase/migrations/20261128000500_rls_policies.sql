-- Phase 2: RLS as the backstop behind FastAPI's authorize().
--
-- Identity comes from `request.jwt.claims` (set per transaction by the API). Roles are
-- looked up in app.user_roles for that user id, so a role change or deactivation takes
-- effect on the next request without waiting for a new token.
--
-- Who sees what (authenticated):
--   faculty : own course_offerings and everything under them
--   hod     : everything in their department(s); approves (never their own work)
--   iqac    : read-only; confirmed/locked syllabi, approved/released plans and outputs
--   admin   : profiles, user_roles, departments, calendars, templates, courses/offerings;
--             no course content
-- worker_app: reads app tables, writes drafts only, never approvals or people.

-- ================================================================ helper functions
create function app.current_user_id()
returns uuid
language sql
stable
set search_path = ''
as $$
  select nullif(nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub', '')::uuid;
$$;

create function app.current_user_roles()
returns table (role app.user_role, department_id uuid)
language sql
stable
security definer
set search_path = ''
as $$
  select ur.role, ur.department_id
    from app.user_roles ur
    join app.profiles p on p.id = ur.user_id
   where ur.user_id = app.current_user_id()
     and p.active;
$$;

create function app.is_active_user()
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (select 1 from app.profiles p where p.id = app.current_user_id() and p.active);
$$;

create function app.has_role(r app.user_role)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (select 1 from app.current_user_roles() cr where cr.role = r);
$$;

create function app.is_hod_of(dept uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from app.current_user_roles() cr where cr.role = 'hod' and cr.department_id = dept
  );
$$;

create function app.course_department_id(course uuid)
returns uuid
language sql
stable
security definer
set search_path = ''
as $$
  select c.department_id from app.courses c where c.id = course;
$$;

create function app.offering_department_id(offering uuid)
returns uuid
language sql
stable
security definer
set search_path = ''
as $$
  select c.department_id
    from app.course_offerings o
    join app.courses c on c.id = o.course_id
   where o.id = offering;
$$;

-- Faculty who teaches the offering, or HoD of its department.
create function app.can_access_offering_content(offering uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
      from app.course_offerings o
      join app.courses c on c.id = o.course_id
     where o.id = offering
       and (
         (o.faculty_id = app.current_user_id() and app.has_role('faculty'))
         or app.is_hod_of(c.department_id)
       )
  );
$$;

-- Parent lookups (security definer so policies do not recurse through RLS).
create function app.syllabus_offering_id(sv uuid) returns uuid
language sql stable security definer set search_path = '' as $$
  select s.offering_id from app.syllabus_versions s where s.id = sv;
$$;
create function app.syllabus_status_of(sv uuid) returns app.syllabus_status
language sql stable security definer set search_path = '' as $$
  select s.status from app.syllabus_versions s where s.id = sv;
$$;
create function app.unit_syllabus_version_id(u uuid) returns uuid
language sql stable security definer set search_path = '' as $$
  select un.syllabus_version_id from app.units un where un.id = u;
$$;
create function app.course_outcome_syllabus_version_id(co uuid) returns uuid
language sql stable security definer set search_path = '' as $$
  select c.syllabus_version_id from app.course_outcomes c where c.id = co;
$$;
create function app.lesson_plan_offering_id(lp uuid) returns uuid
language sql stable security definer set search_path = '' as $$
  select l.offering_id from app.lesson_plans l where l.id = lp;
$$;
create function app.lesson_plan_status_of(lp uuid) returns app.approval_state
language sql stable security definer set search_path = '' as $$
  select l.status from app.lesson_plans l where l.id = lp;
$$;
create function app.entity_state(et app.entity_type, eid uuid) returns app.approval_state
language sql stable security definer set search_path = '' as $$
  select case et when 'lesson_plan' then (select l.status from app.lesson_plans l where l.id = eid) end;
$$;

-- HoD can see people who hold any role in one of their departments.
create function app.is_in_my_hod_department(profile uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
      from app.user_roles ur
      join app.current_user_roles() cr on cr.role = 'hod' and cr.department_id = ur.department_id
     where ur.user_id = profile
  );
$$;

create function app.profile_active(profile uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select p.active from app.profiles p where p.id = profile;
$$;

revoke execute on all functions in schema app from public;
grant execute on all functions in schema app to authenticated, worker_app;

-- ================================================================ enable RLS everywhere
do $$
declare
  t record;
begin
  for t in
    select schemaname, tablename from pg_tables where schemaname in ('app', 'ops', 'exam')
  loop
    execute format('alter table %I.%I enable row level security', t.schemaname, t.tablename);
  end loop;
end;
$$;

-- ================================================================ reference data
-- Read by every active user; written by admin only.
do $$
declare
  t text;
begin
  foreach t in array array[
    'departments', 'programs', 'regulations', 'academic_calendars', 'calendar_days',
    'templates', 'program_outcomes', 'pso'
  ]
  loop
    execute format(
      'create policy %I on app.%I for select to authenticated using ((select app.is_active_user()))',
      t || '_read', t);
    execute format(
      'create policy %I on app.%I for insert to authenticated with check ((select app.has_role(''admin'')))',
      t || '_admin_insert', t);
    execute format(
      'create policy %I on app.%I for update to authenticated using ((select app.has_role(''admin''))) with check ((select app.has_role(''admin'')))',
      t || '_admin_update', t);
    execute format(
      'create policy %I on app.%I for delete to authenticated using ((select app.has_role(''admin'')))',
      t || '_admin_delete', t);
  end loop;
end;
$$;

-- ================================================================ people
create policy profiles_read on app.profiles for select to authenticated
  using (
    id = (select app.current_user_id())
    or (select app.has_role('admin'))
    or app.is_in_my_hod_department(id)
  );
create policy profiles_admin_update on app.profiles for update to authenticated
  using ((select app.has_role('admin')))
  with check ((select app.has_role('admin')));
-- A user may edit their own name but cannot (re)activate themselves.
create policy profiles_self_update on app.profiles for update to authenticated
  using (id = (select app.current_user_id()))
  with check (id = (select app.current_user_id()) and active = app.profile_active(id));

create policy user_roles_read on app.user_roles for select to authenticated
  using (
    user_id = (select app.current_user_id())
    or (select app.has_role('admin'))
    or app.is_hod_of(department_id)
  );
create policy user_roles_admin_insert on app.user_roles for insert to authenticated
  with check ((select app.has_role('admin')));
create policy user_roles_admin_update on app.user_roles for update to authenticated
  using ((select app.has_role('admin'))) with check ((select app.has_role('admin')));
create policy user_roles_admin_delete on app.user_roles for delete to authenticated
  using ((select app.has_role('admin')));

-- ================================================================ courses and offerings
create policy courses_read on app.courses for select to authenticated
  using ((select app.is_active_user()));
create policy courses_insert on app.courses for insert to authenticated
  with check ((select app.has_role('admin')) or app.is_hod_of(department_id));
create policy courses_update on app.courses for update to authenticated
  using ((select app.has_role('admin')) or app.is_hod_of(department_id))
  with check ((select app.has_role('admin')) or app.is_hod_of(department_id));
create policy courses_delete on app.courses for delete to authenticated
  using ((select app.has_role('admin')) or app.is_hod_of(department_id));

create policy course_offerings_read on app.course_offerings for select to authenticated
  using (
    (select app.has_role('admin'))
    or (select app.has_role('iqac'))
    or (faculty_id = (select app.current_user_id()) and (select app.has_role('faculty')))
    or app.is_hod_of(app.course_department_id(course_id))
  );
create policy course_offerings_insert on app.course_offerings for insert to authenticated
  with check ((select app.has_role('admin')) or app.is_hod_of(app.course_department_id(course_id)));
create policy course_offerings_update on app.course_offerings for update to authenticated
  using ((select app.has_role('admin')) or app.is_hod_of(app.course_department_id(course_id)))
  with check ((select app.has_role('admin')) or app.is_hod_of(app.course_department_id(course_id)));
create policy course_offerings_delete on app.course_offerings for delete to authenticated
  using ((select app.has_role('admin')) or app.is_hod_of(app.course_department_id(course_id)));

-- ================================================================ course content (authenticated)
-- source_documents: owners and HoD only (no IQAC)
create policy source_documents_read on app.source_documents for select to authenticated
  using (app.can_access_offering_content(offering_id));
create policy source_documents_insert on app.source_documents for insert to authenticated
  with check (app.can_access_offering_content(offering_id) and uploaded_by = (select app.current_user_id()));
create policy source_documents_update on app.source_documents for update to authenticated
  using (app.can_access_offering_content(offering_id))
  with check (app.can_access_offering_content(offering_id));
create policy source_documents_delete on app.source_documents for delete to authenticated
  using (app.can_access_offering_content(offering_id));

-- syllabus_versions: editable until locked; IQAC sees confirmed/locked
create policy syllabus_versions_read on app.syllabus_versions for select to authenticated
  using (
    app.can_access_offering_content(offering_id)
    or ((select app.has_role('iqac')) and status in ('confirmed', 'locked'))
  );
create policy syllabus_versions_insert on app.syllabus_versions for insert to authenticated
  with check (app.can_access_offering_content(offering_id) and status = 'draft');
create policy syllabus_versions_update on app.syllabus_versions for update to authenticated
  using (app.can_access_offering_content(offering_id) and status <> 'locked')
  with check (app.can_access_offering_content(offering_id));
create policy syllabus_versions_delete on app.syllabus_versions for delete to authenticated
  using (app.can_access_offering_content(offering_id) and status = 'draft');

-- units and course_outcomes: children of a syllabus; editable only while it is draft
do $$
declare
  t text;
begin
  foreach t in array array['units', 'course_outcomes']
  loop
    execute format($f$
      create policy %1$I on app.%2$I for select to authenticated using (
        app.can_access_offering_content(app.syllabus_offering_id(syllabus_version_id))
        or ((select app.has_role('iqac'))
            and app.syllabus_status_of(syllabus_version_id) in ('confirmed', 'locked')))
    $f$, t || '_read', t);
    execute format($f$
      create policy %1$I on app.%2$I for insert to authenticated with check (
        app.can_access_offering_content(app.syllabus_offering_id(syllabus_version_id))
        and app.syllabus_status_of(syllabus_version_id) = 'draft')
    $f$, t || '_insert', t);
    execute format($f$
      create policy %1$I on app.%2$I for update to authenticated using (
        app.can_access_offering_content(app.syllabus_offering_id(syllabus_version_id))
        and app.syllabus_status_of(syllabus_version_id) = 'draft')
      with check (
        app.can_access_offering_content(app.syllabus_offering_id(syllabus_version_id))
        and app.syllabus_status_of(syllabus_version_id) = 'draft')
    $f$, t || '_update', t);
    execute format($f$
      create policy %1$I on app.%2$I for delete to authenticated using (
        app.can_access_offering_content(app.syllabus_offering_id(syllabus_version_id))
        and app.syllabus_status_of(syllabus_version_id) = 'draft')
    $f$, t || '_delete', t);
  end loop;
end;
$$;

-- topics: grandchildren of a syllabus (via unit)
create policy topics_read on app.topics for select to authenticated
  using (
    app.can_access_offering_content(app.syllabus_offering_id(app.unit_syllabus_version_id(unit_id)))
    or ((select app.has_role('iqac'))
        and app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) in ('confirmed', 'locked'))
  );
create policy topics_insert on app.topics for insert to authenticated
  with check (
    app.can_access_offering_content(app.syllabus_offering_id(app.unit_syllabus_version_id(unit_id)))
    and app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) = 'draft'
  );
create policy topics_update on app.topics for update to authenticated
  using (
    app.can_access_offering_content(app.syllabus_offering_id(app.unit_syllabus_version_id(unit_id)))
    and app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) = 'draft'
  )
  with check (
    app.can_access_offering_content(app.syllabus_offering_id(app.unit_syllabus_version_id(unit_id)))
    and app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) = 'draft'
  );
create policy topics_delete on app.topics for delete to authenticated
  using (
    app.can_access_offering_content(app.syllabus_offering_id(app.unit_syllabus_version_id(unit_id)))
    and app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) = 'draft'
  );

-- co_po_mappings: editable while the syllabus is draft or confirmed (faculty confirm after AI)
create policy co_po_mappings_read on app.co_po_mappings for select to authenticated
  using (
    app.can_access_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    or ((select app.has_role('iqac'))
        and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('confirmed', 'locked'))
  );
create policy co_po_mappings_insert on app.co_po_mappings for insert to authenticated
  with check (
    app.can_access_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('draft', 'confirmed')
  );
create policy co_po_mappings_update on app.co_po_mappings for update to authenticated
  using (
    app.can_access_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('draft', 'confirmed')
  )
  with check (
    app.can_access_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('draft', 'confirmed')
  );
create policy co_po_mappings_delete on app.co_po_mappings for delete to authenticated
  using (
    app.can_access_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('draft', 'confirmed')
  );

-- lesson_plans: IQAC sees approved/released; editable while draft or changes_requested
create policy lesson_plans_read on app.lesson_plans for select to authenticated
  using (
    app.can_access_offering_content(offering_id)
    or ((select app.has_role('iqac')) and status in ('approved', 'released'))
  );
create policy lesson_plans_insert on app.lesson_plans for insert to authenticated
  with check (app.can_access_offering_content(offering_id) and status = 'draft');
create policy lesson_plans_update on app.lesson_plans for update to authenticated
  using (app.can_access_offering_content(offering_id) and status in ('draft', 'changes_requested'))
  with check (app.can_access_offering_content(offering_id));
create policy lesson_plans_delete on app.lesson_plans for delete to authenticated
  using (app.can_access_offering_content(offering_id) and status = 'draft');

create policy lesson_sessions_read on app.lesson_sessions for select to authenticated
  using (
    app.can_access_offering_content(app.lesson_plan_offering_id(lesson_plan_id))
    or ((select app.has_role('iqac')) and app.lesson_plan_status_of(lesson_plan_id) in ('approved', 'released'))
  );
create policy lesson_sessions_insert on app.lesson_sessions for insert to authenticated
  with check (
    app.can_access_offering_content(app.lesson_plan_offering_id(lesson_plan_id))
    and app.lesson_plan_status_of(lesson_plan_id) in ('draft', 'changes_requested')
  );
create policy lesson_sessions_update on app.lesson_sessions for update to authenticated
  using (
    app.can_access_offering_content(app.lesson_plan_offering_id(lesson_plan_id))
    and app.lesson_plan_status_of(lesson_plan_id) in ('draft', 'changes_requested')
  )
  with check (
    app.can_access_offering_content(app.lesson_plan_offering_id(lesson_plan_id))
    and app.lesson_plan_status_of(lesson_plan_id) in ('draft', 'changes_requested')
  );
create policy lesson_sessions_delete on app.lesson_sessions for delete to authenticated
  using (
    app.can_access_offering_content(app.lesson_plan_offering_id(lesson_plan_id))
    and app.lesson_plan_status_of(lesson_plan_id) in ('draft', 'changes_requested')
  );

-- output_versions: read-only for users; IQAC only for approved/released entities
create policy output_versions_read on app.output_versions for select to authenticated
  using (
    app.can_access_offering_content(offering_id)
    or ((select app.has_role('iqac')) and app.entity_state(entity_type, entity_id) in ('approved', 'released'))
  );

-- approvals: submit = owner side; approve / request changes / release = HoD of the
-- department. Self-approval is blocked in app.apply_approval().
create policy approvals_read on app.approvals for select to authenticated
  using (app.can_access_offering_content(offering_id));
create policy approvals_insert on app.approvals for insert to authenticated
  with check (
    actor_id = (select app.current_user_id())
    and case
      when to_state = 'submitted' then app.can_access_offering_content(offering_id)
      else app.is_hod_of(app.offering_department_id(offering_id))
    end
  );

-- ================================================================ ops (authenticated)
create policy audit_log_insert on ops.audit_log for insert to authenticated
  with check (actor_id = (select app.current_user_id()) and actor_kind = 'user');
create policy audit_log_admin_read on ops.audit_log for select to authenticated
  using ((select app.has_role('admin')));

create policy workflow_executions_read on ops.workflow_executions for select to authenticated
  using (requested_by = (select app.current_user_id()) or (select app.has_role('admin')));

create policy llm_calls_admin_read on ops.llm_calls for select to authenticated
  using ((select app.has_role('admin')));

-- ================================================================ worker_app
-- Reads every app table.
do $$
declare
  t record;
begin
  for t in select tablename from pg_tables where schemaname = 'app'
  loop
    execute format('create policy worker_read on app.%I for select to worker_app using (true)', t.tablename);
  end loop;
end;
$$;

create policy worker_update on app.source_documents for update to worker_app
  using (true) with check (true);

create policy worker_insert on app.syllabus_versions for insert to worker_app
  with check (status = 'draft');
create policy worker_update on app.syllabus_versions for update to worker_app
  using (status = 'draft') with check (status = 'draft');

do $$
declare
  t text;
begin
  foreach t in array array['units', 'course_outcomes']
  loop
    execute format($f$create policy worker_insert on app.%I for insert to worker_app
      with check (app.syllabus_status_of(syllabus_version_id) = 'draft')$f$, t);
    execute format($f$create policy worker_update on app.%I for update to worker_app
      using (app.syllabus_status_of(syllabus_version_id) = 'draft')
      with check (app.syllabus_status_of(syllabus_version_id) = 'draft')$f$, t);
    execute format($f$create policy worker_delete on app.%I for delete to worker_app
      using (app.syllabus_status_of(syllabus_version_id) = 'draft')$f$, t);
  end loop;
end;
$$;

create policy worker_insert on app.topics for insert to worker_app
  with check (app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) = 'draft');
create policy worker_update on app.topics for update to worker_app
  using (app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) = 'draft')
  with check (app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) = 'draft');
create policy worker_delete on app.topics for delete to worker_app
  using (app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) = 'draft');

-- The worker may only write AI suggestions; faculty confirm them.
create policy worker_insert on app.co_po_mappings for insert to worker_app
  with check (
    set_by = 'ai'
    and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('draft', 'confirmed')
  );
create policy worker_update on app.co_po_mappings for update to worker_app
  using (
    set_by = 'ai'
    and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('draft', 'confirmed')
  )
  with check (set_by = 'ai');
create policy worker_delete on app.co_po_mappings for delete to worker_app
  using (
    set_by = 'ai'
    and app.syllabus_status_of(app.course_outcome_syllabus_version_id(course_outcome_id)) in ('draft', 'confirmed')
  );

create policy worker_insert on app.lesson_plans for insert to worker_app
  with check (status = 'draft');
create policy worker_update on app.lesson_plans for update to worker_app
  using (status in ('draft', 'changes_requested'))
  with check (status in ('draft', 'changes_requested'));

create policy worker_insert on app.lesson_sessions for insert to worker_app
  with check (app.lesson_plan_status_of(lesson_plan_id) in ('draft', 'changes_requested'));
create policy worker_update on app.lesson_sessions for update to worker_app
  using (app.lesson_plan_status_of(lesson_plan_id) in ('draft', 'changes_requested'))
  with check (app.lesson_plan_status_of(lesson_plan_id) in ('draft', 'changes_requested'));
create policy worker_delete on app.lesson_sessions for delete to worker_app
  using (app.lesson_plan_status_of(lesson_plan_id) in ('draft', 'changes_requested'));

create policy worker_insert on app.output_versions for insert to worker_app
  with check (true);

create policy worker_insert on ops.audit_log for insert to worker_app
  with check (actor_kind in ('worker', 'system'));
create policy worker_read on ops.llm_calls for select to worker_app using (true);
create policy worker_insert on ops.llm_calls for insert to worker_app with check (true);
create policy worker_read on ops.workflow_executions for select to worker_app using (true);
create policy worker_insert on ops.workflow_executions for insert to worker_app with check (true);
create policy worker_update on ops.workflow_executions for update to worker_app
  using (true) with check (true);
