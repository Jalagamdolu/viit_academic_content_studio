-- Admin resume of jobs stopped by the AI service: admin only, same queue row, right codes only.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set admin_1   '{"sub":"a0000000-0000-4000-8000-000000000006","role":"authenticated"}'

begin;
select plan(13);

-- setup as the migration owner: a parked job (task returned normally -> succeeded)
set local search_path = procrastinate, public, extensions;
insert into procrastinate.procrastinate_jobs (id, queue_name, task_name, args, status, attempts)
values (990001, 'pgtap_resume', 'viit:co_po_suggest',
        '{"execution_id":"90000000-0000-4000-8000-000000000001"}', 'succeeded', 1),
       (990002, 'pgtap_resume', 'viit:co_po_suggest',
        '{"execution_id":"90000000-0000-4000-8000-000000000002"}', 'succeeded', 1);
insert into ops.workflow_executions (id, job_id, graph, status, error_code, requested_by, offering_id, ended_at)
values ('90000000-0000-4000-8000-000000000001', 990001, 'co_po_suggest', 'needs_attention',
        'LLM_QUOTA_EXHAUSTED', 'a0000000-0000-4000-8000-000000000001',
        'e0000000-0000-4000-8000-000000000001', now()),
       ('90000000-0000-4000-8000-000000000002', 990002, 'co_po_suggest', 'needs_attention',
        'INVALID_RESPONSE', 'a0000000-0000-4000-8000-000000000001',
        'e0000000-0000-4000-8000-000000000001', now());

-- ================================================================ not admin: refused
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select throws_ok($$select * from app.resumable_jobs()$$, '42501', null, 'faculty cannot list resumable jobs');
select throws_ok($$select app.resume_job('90000000-0000-4000-8000-000000000001')$$, '42501', null,
  'the job owner cannot resume it');
reset role;
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select throws_ok($$select app.resume_job('90000000-0000-4000-8000-000000000001')$$, '42501', null,
  'the HoD cannot resume it');
reset role;

-- ================================================================ admin
select set_config('request.jwt.claims', :'admin_1', true);
set local role authenticated;
select is((select count(*)::int from app.resumable_jobs()
            where execution_id = '90000000-0000-4000-8000-000000000001'), 1,
  'admin sees the parked job');
select is((select count(*)::int from app.resumable_jobs()
            where execution_id = '90000000-0000-4000-8000-000000000002'), 0,
  'admin does not see jobs stopped for other reasons');
select is((select count(*)::int from ops.workflow_executions
            where id = '90000000-0000-4000-8000-000000000001'), 0,
  'admin still cannot read jobs directly (RLS)');
select throws_ok($$select app.resume_job('90000000-0000-4000-8000-000000000002')$$, '22023', null,
  'other error codes cannot be resumed');
select is(app.resume_job('90000000-0000-4000-8000-000000000001'), 990001::bigint,
  'resume returns the same queue job id');
select throws_ok($$select app.resume_job('90000000-0000-4000-8000-000000000001')$$, '22023', null,
  'a queued job cannot be resumed again');
reset role;

select is((select status::text from procrastinate.procrastinate_jobs where id = 990001), 'todo',
  'the same queue row is back to todo');
select is((select attempts from procrastinate.procrastinate_jobs where id = 990001), 0,
  'with fresh attempts');
select is((select count(*)::int from procrastinate.procrastinate_jobs
            where args->>'execution_id' = '90000000-0000-4000-8000-000000000001'), 1,
  'no second queue job');
select results_eq(
  $$select status, error_code from ops.workflow_executions where id = '90000000-0000-4000-8000-000000000001'$$,
  $$values ('queued'::text, null::text)$$,
  'the execution is queued again with no error');

select * from finish();
rollback;
