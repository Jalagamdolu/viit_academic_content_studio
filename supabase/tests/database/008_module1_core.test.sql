-- Phase 4: timetable, CO-PO matrix, lesson session columns, LangGraph checkpoint tables.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set faculty_b '{"sub":"a0000000-0000-4000-8000-000000000002","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set hod_ece   '{"sub":"a0000000-0000-4000-8000-000000000004","role":"authenticated"}'
\set iqac_1    '{"sub":"a0000000-0000-4000-8000-000000000005","role":"authenticated"}'

begin;
create function public.affected_rows(stmt text) returns integer language plpgsql as $fn$
declare n integer;
begin
  execute stmt;
  get diagnostics n = row_count;
  return n;
end;
$fn$;
grant execute on function public.affected_rows(text) to authenticated, worker_app;
grant usage on schema extensions to worker_app;

select plan(30);

-- ================================================================ timetable
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select is((select count(*)::int from app.offering_timetable_slots), 5, 'faculty_a sees own offering''s 5 slots');
select throws_ok($$insert into app.offering_timetable_slots (offering_id, weekday, start_period, kind)
  values ('e0000000-0000-4000-8000-000000000001', 6, 1, 'theory')$$, '42501', null, 'faculty cannot change the timetable');
reset role;

select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select lives_ok($$insert into app.offering_timetable_slots (offering_id, weekday, start_period, kind)
  values ('e0000000-0000-4000-8000-000000000001', 6, 1, 'theory')$$, 'HoD sets the timetable for the department');
select throws_ok($$insert into app.offering_timetable_slots (offering_id, weekday, start_period, kind)
  values ('e0000000-0000-4000-8000-000000000002', 6, 1, 'theory')$$, '42501', null, 'HoD cannot touch another department');
reset role;

select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.offering_timetable_slots), 9, 'IQAC sees timetables of all offerings');
reset role;

-- ================================================================ CO-PO matrix
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select throws_ok($$insert into app.co_po_matrices (offering_id, syllabus_version_id)
  values ('e0000000-0000-4000-8000-000000000001', '5a000000-0000-4000-8000-000000000001')$$, '23514', null,
  'a matrix needs a locked syllabus');
select is((select count(*)::int from app.co_po_matrices where offering_id = 'e0000000-0000-4000-8000-000000000002'), 0,
  'faculty_a cannot see the ECE matrix');
reset role;

select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.co_po_matrices where status = 'draft'), 0,
  'IQAC does not see draft matrices');
reset role;

select set_config('request.jwt.claims', :'hod_ece', true);
set local role authenticated;
select is((select count(*)::int from app.co_po_matrices), 1, 'HoD reads the department''s matrix');
select is(public.affected_rows($q$update app.co_po_matrices set averaging_method = 'max'$q$), 0,
  'HoD cannot edit the matrix');
select throws_ok($$insert into app.co_po_mappings (course_outcome_id, program_outcome_id, level, set_by)
  select 'c0c00000-0000-4000-8000-000000000002', id, 1, 'faculty' from app.program_outcomes where code = 'PO3'$$,
  '42501', null, 'HoD cannot edit CO-PO levels');
reset role;

select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select lives_ok($$insert into app.co_po_mappings (course_outcome_id, program_outcome_id, level, set_by, justification)
  select 'c0c00000-0000-4000-8000-000000000002', id, 3, 'faculty', 'Core skill' from app.program_outcomes where code = 'PO1'$$,
  'owner faculty edits the draft matrix (syllabus is locked)');
reset role;
select is((select last_edited_by::text from app.co_po_mappings where course_outcome_id = 'c0c00000-0000-4000-8000-000000000002'),
  'a0000000-0000-4000-8000-000000000002', 'mapping edit is stamped with the editor');
select ok((select 'a0000000-0000-4000-8000-000000000002'::uuid = any (edited_by) from app.co_po_matrices
  where id = '3a000000-0000-4000-8000-000000000002'), 'the matrix records the editor');
select is((select status::text from app.syllabus_versions where id = '5a000000-0000-4000-8000-000000000002'), 'locked',
  'editing CO-PO never unlocks the syllabus');

select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select throws_ok($$update app.co_po_matrices set status = 'confirmed'
  where id = '3a000000-0000-4000-8000-000000000002'$$, '23514', null, 'confirming needs computed averages');
select lives_ok($$update app.co_po_matrices set status = 'confirmed', averages = '{"PO1": 3}', confirmed_at = now(),
  confirmed_by = 'a0000000-0000-4000-8000-000000000002' where id = '3a000000-0000-4000-8000-000000000002'$$,
  'owner confirms the matrix');
select throws_ok($$insert into app.co_po_mappings (course_outcome_id, program_outcome_id, level, set_by)
  select 'c0c00000-0000-4000-8000-000000000002', id, 1, 'faculty' from app.program_outcomes where code = 'PO2'$$,
  '42501', null, 'a confirmed matrix accepts no new levels');
select is(public.affected_rows($q$update app.co_po_matrices set averaging_method = 'max'$q$), 0,
  'a confirmed matrix cannot be edited by its owner');
reset role;
select throws_ok($$update app.co_po_matrices set averaging_method = 'max'$$, '42501', null,
  'a confirmed matrix is immutable even for the table owner');
select throws_ok($$update app.co_po_mappings set level = 0$$, '42501', null,
  'confirmed levels are immutable even for the table owner');

select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select ok((select count(*)::int from app.co_po_matrices
  where id = '3a000000-0000-4000-8000-000000000002') = 1, 'IQAC sees the confirmed matrix');
reset role;

set local role worker_app;
select throws_ok($$insert into app.co_po_mappings (course_outcome_id, program_outcome_id, level, set_by)
  select 'c0c00000-0000-4000-8000-000000000002', id, 1, 'ai' from app.program_outcomes where code = 'PO4'$$,
  '42501', null, 'worker cannot change a confirmed matrix');
reset role;

-- ================================================================ lesson sessions: content editable, schedule fixed
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select is(public.affected_rows($q$update app.lesson_sessions set objective = 'Understand arrays', method = 'Lecture'
  where lesson_plan_id = '1e000000-0000-4000-8000-000000000001'$q$), 1, 'faculty edits session content');
select throws_ok($$update app.lesson_sessions set planned_date = '2027-02-01'$$, '42501', null,
  'session dates are fixed by the allocation');
select throws_ok($$update app.lesson_sessions set topic_ids = '{}'$$, '42501', null,
  'topic assignment is fixed by the allocation');
select throws_ok($$insert into app.lesson_sessions (lesson_plan_id, session_no)
  values ('1e000000-0000-4000-8000-000000000001', 99)$$, '42501', null, 'faculty cannot add sessions');
reset role;

-- ================================================================ checkpoints: worker only
set local role authenticated;
select throws_ok($$select count(*) from ops.checkpoints$$, '42501', null, 'users cannot read workflow checkpoints');
reset role;
set local role worker_app;
select lives_ok($$insert into ops.checkpoints (thread_id, checkpoint_id, checkpoint) values ('t', 'c', '{}')$$,
  'worker writes checkpoints');
reset role;
select is((select max(v) from ops.checkpoint_migrations), 9, 'checkpointer migrations recorded (setup() is a no-op)');

select * from finish();
rollback;
