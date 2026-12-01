-- Database login roles and schema-level access.
begin;
select plan(24);

-- role attributes
select ok((select rolcanlogin from pg_roles where rolname = 'api_app'), 'api_app can log in');
select ok(not (select rolbypassrls from pg_roles where rolname = 'api_app'), 'api_app has no BYPASSRLS');
select ok(not (select rolinherit from pg_roles where rolname = 'api_app'), 'api_app is NOINHERIT');
select ok(pg_has_role('api_app', 'authenticated', 'MEMBER'), 'api_app is a member of authenticated');
select ok(not pg_has_role('api_app', 'authenticated', 'USAGE'), 'api_app does not inherit authenticated privileges');
select ok(not (select rolsuper from pg_roles where rolname = 'api_app'), 'api_app is not superuser');
select ok(not (select rolbypassrls from pg_roles where rolname = 'worker_app'), 'worker_app has no BYPASSRLS');
select ok(not (select rolbypassrls from pg_roles where rolname = 'worker_exam'), 'worker_exam has no BYPASSRLS');
select ok(not pg_has_role('worker_app', 'authenticated', 'MEMBER'), 'worker_app is not authenticated');

-- api_app itself holds no table privileges (only via SET ROLE authenticated)
select ok(not has_table_privilege('api_app', 'app.course_offerings', 'SELECT'), 'api_app cannot read tables directly');
select ok(not has_schema_privilege('api_app', 'app', 'USAGE'), 'api_app has no direct usage on app');

-- schema usage
select ok(has_schema_privilege('authenticated', 'app', 'USAGE'), 'authenticated uses app');
select ok(not has_table_privilege('authenticated', 'exam.question_bank', 'SELECT'), 'authenticated cannot read the question bank');
select ok(not has_schema_privilege('authenticated', 'procrastinate', 'USAGE'), 'authenticated has no procrastinate (yet)');
select ok(has_schema_privilege('worker_app', 'procrastinate', 'USAGE'), 'worker_app uses procrastinate');
select ok(not has_schema_privilege('worker_app', 'exam', 'USAGE'), 'worker_app has NO exam');
select ok(not has_schema_privilege('worker_exam', 'app', 'USAGE'), 'worker_exam has no app');
select ok(not has_schema_privilege('worker_exam', 'ops', 'USAGE'), 'worker_exam has no ops');
select ok(has_schema_privilege('worker_exam', 'exam', 'USAGE') and not has_schema_privilege('worker_app', 'exam', 'USAGE'), 'exam lane: worker_exam yes, worker_app no');
select ok(not has_schema_privilege('anon', 'app', 'USAGE'), 'anon has no app');
select ok(not has_schema_privilege('anon', 'ops', 'USAGE'), 'anon has no ops');
select ok(not has_schema_privilege('anon', 'procrastinate', 'USAGE'), 'anon has no procrastinate');

-- no table grants to anon anywhere in our schemas
select is(
  (select count(*)::int from information_schema.role_table_grants
    where grantee = 'anon' and table_schema in ('app', 'ops', 'exam', 'procrastinate')),
  0, 'anon has zero table grants');

-- every table in our schemas has RLS enabled
select is(
  (select count(*)::int from pg_tables
    where schemaname in ('app', 'ops', 'exam') and not rowsecurity),
  0, 'RLS enabled on every app/ops/exam table');

select * from finish();
rollback;
