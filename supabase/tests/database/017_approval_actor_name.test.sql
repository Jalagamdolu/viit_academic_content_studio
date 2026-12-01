-- The approver's display name is stamped on the approval by the database (not the client),
-- so faculty see "approved by <HoD>" without being able to read the HoD's profile.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'

begin;
select plan(3);

insert into app.lesson_plans (id, offering_id, syllabus_version_id, version, created_by, validation_report)
values ('17000000-0000-4000-8000-0000000000a1', 'e0000000-0000-4000-8000-000000000001',
        '5a000000-0000-4000-8000-000000000001', 970, 'a0000000-0000-4000-8000-000000000001',
        '{"passed": true}');

select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id, actor_name)
values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '17000000-0000-4000-8000-0000000000a1', 970,
        'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001', 'Somebody Else');
reset role;
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
values ('e0000000-0000-4000-8000-000000000001', 'lesson_plan', '17000000-0000-4000-8000-0000000000a1', 970,
        'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003');
reset role;

select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select is((select actor_name from app.approvals where entity_id = '17000000-0000-4000-8000-0000000000a1'
            and to_state = 'approved'), 'Test HoD CSE', 'faculty see the approver''s name');
select is((select count(*)::int from app.profiles where id = 'a0000000-0000-4000-8000-000000000003'), 0,
  'faculty still cannot read the HoD''s profile');
select is((select actor_name from app.approvals where entity_id = '17000000-0000-4000-8000-0000000000a1'
            and to_state = 'submitted'), 'Test Faculty A', 'a client-supplied name is overwritten');
reset role;

select * from finish();
rollback;
