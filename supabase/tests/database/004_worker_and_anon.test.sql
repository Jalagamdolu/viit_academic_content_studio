-- worker_app, worker_exam and anon.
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
-- pgTAP lives in `extensions`; let the impersonated roles call it inside this test only.
grant usage on schema extensions to worker_app, worker_exam;

select plan(20);

-- ================================================================ worker_app
set local role worker_app;
select is((select count(*)::int from app.course_offerings), 2, 'worker reads all offerings');
select ok((select count(*)::int from app.lesson_plans where offering_id in (
  'e0000000-0000-4000-8000-000000000001', 'e0000000-0000-4000-8000-000000000002')) >= 2, 'worker reads lesson plans of every offering');
select lives_ok($$insert into app.units (syllabus_version_id, number, title)
  values ('5a000000-0000-4000-8000-000000000001', 5, 'Drafted by worker')$$, 'worker writes into a draft syllabus');
select throws_ok($$insert into app.units (syllabus_version_id, number, title)
  values ('5a000000-0000-4000-8000-000000000002', 5, 'x')$$, '42501', null, 'worker cannot write into a locked syllabus');
select is(public.affected_rows($q$update app.lesson_sessions set title = 'x'
  where lesson_plan_id = '1e000000-0000-4000-8000-000000000002'$q$), 0,
  'worker cannot edit an approved lesson plan');
select lives_ok($$insert into app.co_po_mappings (course_outcome_id, program_outcome_id, level, set_by)
  select 'c0c00000-0000-4000-8000-000000000002', id, 2, 'ai' from app.program_outcomes where code = 'PO1'$$,
  'worker writes AI CO-PO suggestions into a draft matrix');
select throws_ok($$insert into app.co_po_mappings (course_outcome_id, program_outcome_id, level, set_by)
  select 'c0c00000-0000-4000-8000-000000000002', id, 2, 'faculty' from app.program_outcomes where code = 'PO2'$$,
  '42501', null, 'worker cannot write faculty-confirmed mappings');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '1e000000-0000-4000-8000-000000000001', 1,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, '42501', null, 'worker cannot write approvals');
select throws_ok($$update app.lesson_plans set status = 'approved'$$, '42501', null, 'worker cannot change status');
select throws_ok($$insert into app.user_roles (user_id, role) values ('a0000000-0000-4000-8000-000000000001', 'admin')$$,
  '42501', null, 'worker cannot assign roles');
select throws_ok($$insert into app.departments (code, name) values ('W', 'w')$$, '42501', null, 'worker cannot edit reference data');
select lives_ok($$insert into ops.llm_calls (model, prompt_name, prompt_version, schema_valid)
  values ('test-model', 'syllabus_extraction', 'v1', true)$$, 'worker logs LLM calls');
select lives_ok($$insert into ops.audit_log (actor_kind, action) values ('worker', 'test.worker')$$, 'worker writes audit rows');
select throws_ok($$insert into ops.audit_log (actor_kind, action) values ('user', 'forged')$$, '42501', null,
  'worker cannot write audit rows as a user');
select lives_ok($$select count(*) from procrastinate.procrastinate_jobs$$, 'worker reads the job queue');
select throws_ok($$select * from exam.nonexistent$$, '42501', null, 'worker has no access to exam schema');
reset role;

-- ================================================================ worker_exam (nothing yet)
set local role worker_exam;
select throws_ok($$select count(*) from app.course_offerings$$, '42501', null, 'worker_exam cannot read app');
select throws_ok($$select count(*) from ops.audit_log$$, '42501', null, 'worker_exam cannot read ops');
reset role;

-- ================================================================ anon
set local role anon;
select throws_ok($$select count(*) from app.departments$$, '42501', null, 'anon cannot read app');
select throws_ok($$select count(*) from ops.audit_log$$, '42501', null, 'anon cannot read ops');
reset role;

select * from finish();
rollback;
