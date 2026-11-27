-- audit_log is append-only; approvals follow the state machine and block self-approval.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set hod_ece   '{"sub":"a0000000-0000-4000-8000-000000000004","role":"authenticated"}'
\set admin_1   '{"sub":"a0000000-0000-4000-8000-000000000006","role":"authenticated"}'

begin;
grant usage on schema extensions to worker_app;
select plan(19);

-- ================================================================ audit_log append-only
insert into ops.audit_log (actor_kind, action) values ('system', 'test.seed');

-- even the table owner (migrations role) cannot change history
select throws_ok($$update ops.audit_log set action = 'tampered'$$, '42501', null, 'owner cannot UPDATE audit_log');
select throws_ok($$delete from ops.audit_log$$, '42501', null, 'owner cannot DELETE audit_log');
select throws_ok($$truncate ops.audit_log$$, '42501', null, 'owner cannot TRUNCATE audit_log');

select set_config('request.jwt.claims', :'admin_1', true);
set local role authenticated;
select throws_ok($$update ops.audit_log set action = 'x'$$, '42501', null, 'admin cannot UPDATE audit_log');
select throws_ok($$delete from ops.audit_log$$, '42501', null, 'admin cannot DELETE audit_log');
reset role;

set local role worker_app;
select throws_ok($$update ops.audit_log set action = 'x'$$, '42501', null, 'worker cannot UPDATE audit_log');
select throws_ok($$delete from ops.audit_log$$, '42501', null, 'worker cannot DELETE audit_log');
reset role;

insert into ops.llm_calls (model, prompt_name, prompt_version, schema_valid) values ('m', 'p', 'v1', true);
select throws_ok($$update ops.llm_calls set model = 'x'$$, '42501', null, 'llm_calls is append-only too');

-- ================================================================ approvals state machine
-- faculty_a submits own draft lesson plan
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, 'faculty submits own lesson plan');
select is((select status::text from app.lesson_plans where id = '1e000000-0000-4000-8000-000000000001'), 'submitted',
  'lesson plan moved to submitted');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000001')$$, '42501', null, 'faculty cannot approve');
reset role;

-- hod_ece cannot approve a CSE plan
select set_config('request.jwt.claims', :'hod_ece', true);
set local role authenticated;
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000004')$$, '42501', null, 'HoD of another department cannot approve');
reset role;

-- hod_cse approves; invalid jumps and stale states are rejected
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'submitted', 'released', 'a0000000-0000-4000-8000-000000000003')$$, '23514', null, 'cannot jump submitted -> released');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000001')$$, '42501', null, 'cannot approve in someone else''s name');
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, 'HoD approves a CSE lesson plan');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, '40001', null, 'stale from_state is rejected');
select throws_ok($$update app.approvals set comment = 'edited'$$, '42501', null, 'approvals cannot be edited');
reset role;

-- ================================================================ no self-approval
-- hod_cse also teaches: an offering where hod_cse is the faculty
insert into app.course_offerings (id, course_id, academic_year, semester, section, faculty_id)
values ('e0000000-0000-4000-8000-0000000000ff', 'c1000000-0000-4000-8000-000000000001', '2026-27', 3, 'H',
        'a0000000-0000-4000-8000-000000000003');
insert into app.syllabus_versions (id, offering_id, created_by)
values ('5a000000-0000-4000-8000-0000000000ff', 'e0000000-0000-4000-8000-0000000000ff', 'a0000000-0000-4000-8000-000000000003');
insert into app.lesson_plans (id, offering_id, syllabus_version_id, created_by)
values ('1e000000-0000-4000-8000-0000000000ff', 'e0000000-0000-4000-8000-0000000000ff',
        '5a000000-0000-4000-8000-0000000000ff', 'a0000000-0000-4000-8000-000000000003');

select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-0000000000ff', 'lesson_plan', '1e000000-0000-4000-8000-0000000000ff', 1,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000003')$$, 'HoD-as-faculty submits own plan');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-0000000000ff', 'lesson_plan', '1e000000-0000-4000-8000-0000000000ff', 1,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, '42501', 'self-approval is not allowed',
  'HoD cannot approve their own submission');
reset role;

select * from finish();
rollback;
