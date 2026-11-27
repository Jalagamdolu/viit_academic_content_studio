begin;
create extension if not exists pgtap with schema extensions;

select plan(6);

select has_schema('app');
select has_schema('ops');
select has_schema('exam');

select ok(not has_schema_privilege('anon', 'app', 'USAGE'), 'anon has no usage on app');
select ok(not has_schema_privilege('anon', 'exam', 'USAGE'), 'anon has no usage on exam');
select ok(not has_schema_privilege('authenticated', 'exam', 'USAGE'), 'authenticated has no usage on exam');

select * from finish();
rollback;
