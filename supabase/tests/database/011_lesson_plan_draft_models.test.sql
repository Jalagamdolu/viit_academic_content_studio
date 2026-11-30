-- app.lesson_plan_draft_models: model names + counts only, for readers of the plan only.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set faculty_b '{"sub":"a0000000-0000-4000-8000-000000000002","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set iqac_1    '{"sub":"a0000000-0000-4000-8000-000000000005","role":"authenticated"}'

begin;
select plan(12);

-- setup as the migration owner: a draft plan with a workflow and two valid + one failed call
insert into ops.workflow_executions (id, graph, status, requested_by, offering_id)
values ('90000000-0000-4000-8000-0000000000d1', 'lesson_plan_generate', 'done',
        'a0000000-0000-4000-8000-000000000001', 'e0000000-0000-4000-8000-000000000001');
insert into app.lesson_plans (id, offering_id, syllabus_version_id, version, created_by, workflow_execution_id)
values ('1e000000-0000-4000-8000-0000000000d1', 'e0000000-0000-4000-8000-000000000001',
        '5a000000-0000-4000-8000-000000000001', 950, 'a0000000-0000-4000-8000-000000000001',
        '90000000-0000-4000-8000-0000000000d1');
insert into ops.llm_calls (workflow_id, node, item_key, attempt, model, prompt_name, prompt_version, schema_valid, error_code)
values ('90000000-0000-4000-8000-0000000000d1', 'draft_unit', 'unit-0', 1, 'gemini-3.5-flash-lite', 'lesson_plan_unit', 'v1', true, null),
       ('90000000-0000-4000-8000-0000000000d1', 'draft_unit', 'unit-1', 1, 'gemini-3.5-flash-lite', 'lesson_plan_unit', 'v1', true, null),
       ('90000000-0000-4000-8000-0000000000d1', 'draft_unit', 'unit-1', 1, 'gemini-3.6-flash', 'lesson_plan_unit', 'v1', false, 'LLM_QUOTA_EXHAUSTED');

select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select results_eq($$select model, calls from app.lesson_plan_draft_models('1e000000-0000-4000-8000-0000000000d1')$$,
  $$values ('gemini-3.5-flash-lite'::text, 2)$$, 'owner sees the drafting model (valid calls only)');
select is((select count(*)::int from ops.llm_calls
            where workflow_id = '90000000-0000-4000-8000-0000000000d1'), 0,
  'ops.llm_calls itself stays closed to faculty (RLS: admin only)');
reset role;

select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select is((select count(*)::int from app.lesson_plan_draft_models('1e000000-0000-4000-8000-0000000000d1')), 1,
  'the HoD of the department sees it');
reset role;

select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select is((select count(*)::int from app.lesson_plan_draft_models('1e000000-0000-4000-8000-0000000000d1')), 0,
  'another faculty sees nothing');
reset role;

select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.lesson_plan_draft_models('1e000000-0000-4000-8000-0000000000d1')), 0,
  'IQAC sees nothing for a draft');
reset role;
update app.lesson_plans set status = 'approved' where id = '1e000000-0000-4000-8000-0000000000d1';
select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.lesson_plan_draft_models('1e000000-0000-4000-8000-0000000000d1')), 1,
  'IQAC sees it once the plan is approved');
reset role;

set local role anon;
select throws_ok($$select * from app.lesson_plan_draft_models('1e000000-0000-4000-8000-0000000000d1')$$, '42501', null,
  'anon cannot call it');
reset role;

-- privileges and definition
select ok(not has_function_privilege('anon', 'app.lesson_plan_draft_models(uuid)', 'EXECUTE'),
  'anon has no EXECUTE');
select ok(not has_function_privilege('public', 'app.lesson_plan_draft_models(uuid)', 'EXECUTE'),
  'PUBLIC has no EXECUTE');
select ok(has_function_privilege('authenticated', 'app.lesson_plan_draft_models(uuid)', 'EXECUTE'),
  'authenticated may EXECUTE');
select ok((select prosecdef and proconfig::text = '{"search_path=\"\""}'
             from pg_proc where oid = 'app.lesson_plan_draft_models(uuid)'::regprocedure),
  'SECURITY DEFINER with an empty search_path');

-- the reader check uses the caller's JWT claims, not the owner's rights
select set_config('request.jwt.claims', '', true);
set local role authenticated;
select is((select count(*)::int from app.lesson_plan_draft_models('1e000000-0000-4000-8000-0000000000d1')), 0,
  'no JWT claims: nothing, although the owner (postgres) could read everything');
reset role;

select * from finish();
rollback;
