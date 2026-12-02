-- Admin close of jobs stopped by the AI service: admin only, right codes only, status change only.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set admin_1   '{"sub":"a0000000-0000-4000-8000-000000000006","role":"authenticated"}'

begin;
select plan(8);

set local search_path = procrastinate, public, extensions;
insert into procrastinate.procrastinate_jobs (id, queue_name, task_name, args, status, attempts)
values (990101, 'pgtap_close', 'viit:co_po_suggest',
        '{"execution_id":"90000000-0000-4000-8000-000000000101"}', 'succeeded', 1),
       (990102, 'pgtap_close', 'viit:co_po_suggest',
        '{"execution_id":"90000000-0000-4000-8000-000000000102"}', 'succeeded', 1);
insert into ops.workflow_executions (id, job_id, graph, status, error_code, requested_by, offering_id, ended_at)
values ('90000000-0000-4000-8000-000000000101', 990101, 'co_po_suggest', 'needs_attention',
        'LLM_QUOTA_EXHAUSTED', 'a0000000-0000-4000-8000-000000000001',
        'e0000000-0000-4000-8000-000000000001', '2026-12-01 06:00+00'),
       ('90000000-0000-4000-8000-000000000102', 990102, 'co_po_suggest', 'needs_attention',
        'INVALID_RESPONSE', 'a0000000-0000-4000-8000-000000000001',
        'e0000000-0000-4000-8000-000000000001', now());

select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select throws_ok($$select app.close_job('90000000-0000-4000-8000-000000000101')$$, '42501', null,
  'the job owner cannot close it');
reset role;
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select throws_ok($$select app.close_job('90000000-0000-4000-8000-000000000101')$$, '42501', null,
  'the HoD cannot close it');
reset role;

select set_config('request.jwt.claims', :'admin_1', true);
set local role authenticated;
select throws_ok($$select app.close_job('90000000-0000-4000-8000-000000000102')$$, '22023', null,
  'other error codes cannot be closed');
select lives_ok($$select app.close_job('90000000-0000-4000-8000-000000000101')$$, 'admin closes it');
select is((select count(*)::int from app.resumable_jobs()
            where execution_id = '90000000-0000-4000-8000-000000000101'), 0,
  'a closed job leaves the stopped-jobs list');
select throws_ok($$select app.close_job('90000000-0000-4000-8000-000000000101')$$, '22023', null,
  'a closed job cannot be closed again');
reset role;

select results_eq(
  $$select status, error_code, ended_at from ops.workflow_executions
     where id = '90000000-0000-4000-8000-000000000101'$$,
  $$values ('cancelled'::text, 'LLM_QUOTA_EXHAUSTED'::text, '2026-12-01 06:00+00'::timestamptz)$$,
  'status change only: error code and stop time are kept');
select is((select status::text from procrastinate.procrastinate_jobs where id = 990101), 'succeeded',
  'the queue row is untouched');

select * from finish();
rollback;
