-- Which model drafted a lesson plan version ("drafted by gemini-3.5-flash-lite"), for anyone
-- who may read that plan. ops.llm_calls stays admin-only under RLS; this read-only function
-- returns only model names and call counts (no prompts, responses, tokens or costs).
-- No tables or columns change.
create function app.lesson_plan_draft_models(p_plan uuid)
returns table (model text, calls integer)
language sql
stable
security definer
set search_path = ''
as $$
  select c.model, count(*)::integer
    from app.lesson_plans p
    join ops.llm_calls c on c.workflow_id = p.workflow_execution_id and c.schema_valid
   where p.id = p_plan
     and (
       app.can_read_offering_content(p.offering_id)
       or ((select app.has_role('iqac')) and p.status in ('approved', 'released'))
     )
   group by c.model
   order by count(*) desc, c.model;
$$;
revoke execute on function app.lesson_plan_draft_models(uuid) from public;
grant execute on function app.lesson_plan_draft_models(uuid) to authenticated;
