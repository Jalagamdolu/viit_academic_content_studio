-- What each user role can and cannot read/write (seed data, see supabase/seed.sql).
-- Pattern: set the JWT claims, SET LOCAL ROLE authenticated (as the API does), assert, RESET ROLE.
\set faculty_a  '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set faculty_b  '{"sub":"a0000000-0000-4000-8000-000000000002","role":"authenticated"}'
\set hod_cse    '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set hod_ece    '{"sub":"a0000000-0000-4000-8000-000000000004","role":"authenticated"}'
\set iqac_1     '{"sub":"a0000000-0000-4000-8000-000000000005","role":"authenticated"}'
\set admin_1    '{"sub":"a0000000-0000-4000-8000-000000000006","role":"authenticated"}'
\set inactive_1 '{"sub":"a0000000-0000-4000-8000-000000000007","role":"authenticated"}'

begin;
-- Test helper: run a statement as the current role and return the affected row count.
create function public.affected_rows(stmt text) returns integer language plpgsql as $fn$
declare n integer;
begin
  execute stmt;
  get diagnostics n = row_count;
  return n;
end;
$fn$;
grant execute on function public.affected_rows(text) to authenticated, worker_app;
select plan(68);

-- ================================================================ faculty_a (CSE, teaches A)
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select is((select count(*)::int from app.departments), 2, 'faculty_a reads departments');
select is((select count(*)::int from app.courses), 2, 'faculty_a reads course catalogue');
select is((select count(*)::int from app.course_offerings), 1, 'faculty_a sees only own offering');
select is((select count(*)::int from app.course_offerings where id = 'e0000000-0000-4000-8000-000000000002'), 0,
  'faculty_a cannot see faculty_b''s offering');
select is((select count(*)::int from app.syllabus_versions where offering_id <> 'e0000000-0000-4000-8000-000000000001'), 0,
  'faculty_a sees own syllabus only');
select is((select count(*)::int from app.units
  where app.syllabus_offering_id(syllabus_version_id) <> 'e0000000-0000-4000-8000-000000000001'), 0,
  'faculty_a sees own units only');
select is((select count(*)::int from app.lesson_plans where offering_id <> 'e0000000-0000-4000-8000-000000000001'), 0,
  'faculty_a sees own lesson plans only');
select is((select count(*)::int from app.lesson_sessions
  where app.lesson_plan_offering_id(lesson_plan_id) <> 'e0000000-0000-4000-8000-000000000001'), 0, 'faculty_a sees own sessions only');
select is((select count(*)::int from app.output_versions), 0, 'faculty_a sees no ECE outputs');
select is((select count(*)::int from app.profiles), 1, 'faculty_a sees only own profile');
select is((select count(*)::int from app.user_roles), 1, 'faculty_a sees only own role');
select is((select count(*)::int from ops.audit_log), 0, 'faculty_a cannot read audit log');
select lives_ok($$insert into app.units (syllabus_version_id, number, title)
  values ('5a000000-0000-4000-8000-000000000001', 2, 'Unit by faculty_a')$$, 'faculty_a adds a unit to own draft syllabus');
select throws_ok($$insert into app.units (syllabus_version_id, number, title)
  values ('5a000000-0000-4000-8000-000000000002', 9, 'x')$$, '42501', null, 'faculty_a cannot write into another offering');
select throws_ok($$insert into app.departments (code, name) values ('X', 'x')$$, '42501', null,
  'faculty_a cannot create departments');
select throws_ok($$insert into app.course_offerings (course_id, academic_year, semester, section)
  values ('c1000000-0000-4000-8000-000000000001', '2026-27', 3, 'Z')$$, '42501', null, 'faculty_a cannot create offerings');
select throws_ok($$update app.lesson_plans set status = 'approved'$$, '42501', null,
  'faculty_a cannot set lesson plan status directly');
select is(public.affected_rows($q$update app.course_offerings set section = 'Q'$q$), 0,
  'faculty_a cannot edit offering metadata');
select throws_ok($$insert into ops.audit_log (actor_id, action) values ('a0000000-0000-4000-8000-000000000002', 'forged')$$,
  '42501', null, 'faculty_a cannot write audit rows as someone else');
select lives_ok($$insert into ops.audit_log (actor_id, action) values ('a0000000-0000-4000-8000-000000000001', 'test.ok')$$,
  'faculty_a can write own audit row');
reset role;

-- ================================================================ faculty_b (ECE, teaches B)
select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select is((select count(*)::int from app.course_offerings), 1, 'faculty_b sees only own offering');
select is((select count(*)::int from app.lesson_plans where offering_id = 'e0000000-0000-4000-8000-000000000001'), 0,
  'faculty_b cannot see faculty_a''s lesson plan');
select is((select count(*)::int from app.output_versions), 1, 'faculty_b sees own output');
select is(public.affected_rows($q$update app.units set title = 'changed'$q$), 0,
  'faculty_b cannot edit units of a locked syllabus');
reset role;

-- ================================================================ hod_cse
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select is((select count(*)::int from app.course_offerings), 1, 'hod_cse sees CSE offerings only');
select is((select count(*)::int from app.course_offerings where id = 'e0000000-0000-4000-8000-000000000002'), 0,
  'hod_cse cannot see ECE offering');
select is((select count(*)::int from app.lesson_plans where offering_id = 'e0000000-0000-4000-8000-000000000002'), 0,
  'hod_cse sees CSE lesson plans only');
select is((select count(*)::int from app.output_versions), 0, 'hod_cse sees no ECE outputs');
select is((select count(*)::int from app.profiles), 3, 'hod_cse sees people in CSE');
select lives_ok($$insert into app.course_offerings (course_id, academic_year, semester, section, faculty_id)
  values ('c1000000-0000-4000-8000-000000000001', '2026-27', 3, 'B', 'a0000000-0000-4000-8000-000000000001')$$,
  'hod_cse creates a CSE offering');
select throws_ok($$insert into app.course_offerings (course_id, academic_year, semester, section)
  values ('c1000000-0000-4000-8000-000000000002', '2026-27', 3, 'B')$$, '42501', null, 'hod_cse cannot create ECE offering');
select throws_ok($$insert into app.courses (department_id, regulation_id, code, title)
  values ('d0000000-0000-4000-8000-000000000002', 'c0000000-0000-4000-8000-000000000001', 'X1', 'x')$$,
  '42501', null, 'hod_cse cannot create ECE course');
select is(public.affected_rows($q$update app.courses set title = title || '' where code = 'TST201'$q$), 0,
  'hod_cse cannot edit ECE course');
select throws_ok($$insert into app.user_roles (user_id, role, department_id)
  values ('a0000000-0000-4000-8000-000000000002', 'faculty', 'd0000000-0000-4000-8000-000000000001')$$,
  '42501', null, 'hod_cse cannot assign roles');
reset role;

-- ================================================================ hod_ece
select set_config('request.jwt.claims', :'hod_ece', true);
set local role authenticated;
select is((select count(*)::int from app.course_offerings), 1, 'hod_ece sees ECE offerings only');
select is((select count(*)::int from app.syllabus_versions where offering_id = 'e0000000-0000-4000-8000-000000000001'), 0,
  'hod_ece cannot see CSE syllabus');
select is((select count(*)::int from app.lesson_plans where offering_id = 'e0000000-0000-4000-8000-000000000001'), 0,
  'hod_ece sees ECE lesson plans only');
reset role;

-- ================================================================ iqac_1 (read-only, approved only)
select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
-- 3 = the 2 seeded offerings + the CSE offering hod_cse created above
select is((select count(*)::int from app.course_offerings), 3, 'iqac sees all offerings');
select is((select count(*)::int from app.syllabus_versions where status not in ('confirmed', 'locked')), 0,
  'iqac sees only confirmed/locked syllabi');
select ok((select count(*)::int from app.syllabus_versions where id = '5a000000-0000-4000-8000-000000000002') = 1,
  'iqac sees the locked syllabus');
select is((select count(*)::int from app.units
  where app.syllabus_status_of(syllabus_version_id) not in ('confirmed', 'locked')), 0,
  'iqac sees only units of final syllabi');
select is((select count(*)::int from app.topics
  where app.syllabus_status_of(app.unit_syllabus_version_id(unit_id)) not in ('confirmed', 'locked')), 0,
  'iqac sees no draft topics');
select is((select count(*)::int from app.course_outcomes
  where app.syllabus_status_of(syllabus_version_id) not in ('confirmed', 'locked')), 0,
  'iqac sees no draft COs');
select ok((select count(*)::int from app.lesson_plans
  where id = '1e000000-0000-4000-8000-000000000002') = 1, 'iqac sees the approved lesson plan');
select is((select count(*)::int from app.lesson_plans where status not in ('approved', 'released')), 0,
  'iqac sees no unapproved lesson plans');
select is((select count(*)::int from app.lesson_sessions
  where app.lesson_plan_status_of(lesson_plan_id) not in ('approved', 'released')), 0,
  'iqac sees sessions of approved plans only');
select is((select count(*)::int from app.output_versions), 1, 'iqac sees approved outputs');
select is((select count(*)::int from app.source_documents), 0, 'iqac sees no source documents');
select is((select count(*)::int from app.approvals), 0, 'iqac sees no approvals');
select throws_ok($$insert into app.departments (code, name) values ('Y', 'y')$$, '42501', null, 'iqac cannot create departments');
select throws_ok($$insert into app.syllabus_versions (offering_id, version) values ('e0000000-0000-4000-8000-000000000002', 9)$$,
  '42501', null, 'iqac cannot create syllabus');
select is(public.affected_rows($q$update app.lesson_sessions set title = 'x'$q$), 0,
  'iqac cannot edit sessions');
select throws_ok($$insert into app.output_versions (offering_id, entity_type, entity_id, version, template_id)
  values ('e0000000-0000-4000-8000-000000000002', 'lesson_plan', '1e000000-0000-4000-8000-000000000002', 2,
          '7e000000-0000-4000-8000-000000000001')$$, '42501', null, 'iqac cannot write outputs');
reset role;

-- ================================================================ admin_1
select set_config('request.jwt.claims', :'admin_1', true);
set local role authenticated;
select is((select count(*)::int from app.profiles), 8, 'admin sees all profiles');
select is((select count(*)::int from app.user_roles), 8, 'admin sees all roles');
select is((select count(*)::int from app.course_offerings), 3, 'admin sees all offerings');
select is((select count(*)::int from app.syllabus_versions), 0, 'admin sees no course content (syllabus)');
select is((select count(*)::int from app.lesson_plans), 0, 'admin sees no course content (lesson plans)');
select is((select count(*)::int from app.output_versions), 0, 'admin sees no outputs');
select lives_ok($$insert into app.departments (code, name) values ('TST-MEC', 'Mechanical (Test)')$$, 'admin creates departments');
select lives_ok($$insert into app.user_roles (user_id, role, department_id)
  values ('a0000000-0000-4000-8000-000000000002', 'faculty', 'd0000000-0000-4000-8000-000000000001')$$, 'admin assigns roles');
select lives_ok($$update app.profiles set active = false where id = 'a0000000-0000-4000-8000-000000000007'$$, 'admin can (de)activate users');
select throws_ok($$insert into app.units (syllabus_version_id, number, title)
  values ('5a000000-0000-4000-8000-000000000001', 7, 'x')$$, '42501', null, 'admin cannot edit course content');
select ok((select count(*)::int from ops.audit_log) >= 1, 'admin reads audit log');
reset role;

-- ================================================================ inactive_1 and missing identity
select set_config('request.jwt.claims', :'inactive_1', true);
set local role authenticated;
select is((select count(*)::int from app.departments), 0, 'inactive user reads nothing');
select is((select count(*)::int from app.course_offerings), 0, 'inactive user sees no offerings');
select throws_ok($$update app.profiles set active = true$$, '42501', null,
  'inactive user cannot reactivate themselves');
reset role;

select set_config('request.jwt.claims', '', true);
set local role authenticated;
select is((select count(*)::int from app.departments), 0, 'no claims: nothing visible');
reset role;

select * from finish();
rollback;
