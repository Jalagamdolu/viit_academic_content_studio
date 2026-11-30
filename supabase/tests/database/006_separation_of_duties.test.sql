-- HoD separation of duties and editor tracking.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'

begin;
create function public.affected_rows(stmt text) returns integer language plpgsql as $fn$
declare n integer;
begin
  execute stmt;
  get diagnostics n = row_count;
  return n;
end;
$fn$;
grant execute on function public.affected_rows(text) to authenticated;

select plan(20);

-- ================================================================ HoD: read, never write, someone else's content
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select is((select count(*)::int from app.units where syllabus_version_id = '5a000000-0000-4000-8000-000000000001'), 1,
  'hod_cse reads faculty_a''s draft units');
select is((select count(*)::int from app.lesson_sessions where lesson_plan_id = '1e000000-0000-4000-8000-000000000001'), 1,
  'hod_cse reads faculty_a''s draft sessions');
select throws_ok($$insert into app.units (syllabus_version_id, number, title)
  values ('5a000000-0000-4000-8000-000000000001', 8, 'HoD edit')$$, '42501', null,
  'hod_cse cannot add units to faculty_a''s syllabus');
select is(public.affected_rows($q$update app.topics set title = 'HoD edit'$q$), 0,
  'hod_cse cannot edit faculty_a''s topics');
select is(public.affected_rows($q$update app.lesson_sessions set title = 'HoD edit'
  where lesson_plan_id = '1e000000-0000-4000-8000-000000000001'$q$), 0, 'hod_cse cannot edit faculty_a''s sessions');
select throws_ok($$delete from app.lesson_sessions
  where lesson_plan_id = '1e000000-0000-4000-8000-000000000001'$$, '42501', null,
  'nobody deletes sessions directly (they come from the allocation)');
select throws_ok($$insert into app.syllabus_versions (offering_id, version)
  values ('e0000000-0000-4000-8000-000000000001', 9)$$, '42501', null, 'hod_cse cannot create syllabus for faculty_a');
select throws_ok($$insert into app.source_documents (offering_id, storage_path, sha256, mime, uploaded_by)
  values ('e0000000-0000-4000-8000-000000000001', 'x/y.pdf', repeat('a', 64), 'application/pdf',
          'a0000000-0000-4000-8000-000000000003')$$, '42501', null, 'hod_cse cannot upload to faculty_a''s offering');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000003')$$, '42501', null,
  'hod_cse cannot submit faculty_a''s plan');
reset role;

-- ================================================================ last_edited_by / edited_by are stamped
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select is(public.affected_rows($q$update app.lesson_sessions set title = 'Edited by A'
  where lesson_plan_id = '1e000000-0000-4000-8000-000000000001'$q$), 1, 'faculty_a edits own session');
reset role;
select is((select last_edited_by::text from app.lesson_sessions where lesson_plan_id = '1e000000-0000-4000-8000-000000000001'),
  'a0000000-0000-4000-8000-000000000001', 'session.last_edited_by = faculty_a');
select ok((select 'a0000000-0000-4000-8000-000000000001'::uuid = any (edited_by) from app.lesson_plans
  where id = '1e000000-0000-4000-8000-000000000001'), 'plan.edited_by includes faculty_a');

-- a client cannot forge last_edited_by
set local role authenticated;
select lives_ok($$update app.topics set last_edited_by = 'a0000000-0000-4000-8000-000000000003'
  where unit_id = '0a000000-0000-4000-8000-000000000001'$$, 'faculty_a tries to set last_edited_by');
reset role;
select is((select last_edited_by::text from app.topics where unit_id = '0a000000-0000-4000-8000-000000000001'),
  'a0000000-0000-4000-8000-000000000001', 'forged last_edited_by is overwritten with the real editor');
select ok((select 'a0000000-0000-4000-8000-000000000001'::uuid = any (edited_by) from app.syllabus_versions
  where id = '5a000000-0000-4000-8000-000000000001'), 'syllabus.edited_by includes faculty_a after a topic edit');

-- ================================================================ an editor cannot approve
-- Plan v900 (a version generated plans will not reach) for offering A; hod_cse is recorded as an editor (e.g. edited before the rule change).
select set_config('request.jwt.claims', '', true);  -- setup runs as the migration owner, no user
insert into app.lesson_plans (id, offering_id, syllabus_version_id, version, created_by, edited_by)
values ('1e000000-0000-4000-8000-0000000000a2', 'e0000000-0000-4000-8000-000000000001',
        '5a000000-0000-4000-8000-000000000001', 900, 'a0000000-0000-4000-8000-000000000001',
        array['a0000000-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000003']::uuid[]);

select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-0000000000a2', 900,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, 'faculty_a submits plan v2');
reset role;

select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-0000000000a2', 900,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, '42501',
  'an editor of this version cannot approve it', 'HoD who edited the version cannot approve it');
reset role;
select is((select status::text from app.lesson_plans where id = '1e000000-0000-4000-8000-0000000000a2'), 'submitted',
  'plan v2 stays submitted');
select is((select last_edited_by from app.lesson_plans where id = '1e000000-0000-4000-8000-0000000000a2'), null,
  'status changes through approvals do not stamp an editor');

-- ================================================================ HoD as the assigned faculty may write
insert into app.course_offerings (id, course_id, academic_year, semester, section, faculty_id)
values ('e0000000-0000-4000-8000-0000000000ee', 'c1000000-0000-4000-8000-000000000001', '2026-27', 3, 'E',
        'a0000000-0000-4000-8000-000000000003');
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select lives_ok($$insert into app.syllabus_versions (offering_id) values ('e0000000-0000-4000-8000-0000000000ee')$$,
  'hod_cse writes content where they are the assigned faculty');
reset role;

select * from finish();
rollback;
