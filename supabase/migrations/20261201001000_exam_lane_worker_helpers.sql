-- The sealed worker (worker_exam) has no usage on schema app, by design. Policies and
-- triggers it fires must therefore not call app.* functions as the invoker: give the exam
-- lane its own security-definer helpers inside the exam schema.

create function exam.paper_status_of(p uuid) returns text
language sql stable security definer set search_path = '' as $$
  select q.status::text from exam.question_papers q where q.id = p;
$$;
revoke execute on function exam.paper_status_of(uuid) from public;
grant execute on function exam.paper_status_of(uuid) to worker_exam;

alter policy worker_exam_update on exam.paper_questions
  using (exam.paper_status_of(paper_id) in ('draft', 'changes_requested'));
alter policy worker_exam_delete on exam.paper_questions
  using (exam.paper_status_of(paper_id) in ('draft', 'changes_requested'));
alter policy worker_exam_insert on exam.paper_outputs
  with check (exam.paper_status_of(paper_id) in ('approved', 'released'));

-- Same behaviour as app.stamp_version_editor, runnable when worker_exam inserts a paper.
create function exam.stamp_paper_editor()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := app.current_user_id();
begin
  if current_setting('app.applying_approval', true) = 'on' then
    return new;
  end if;
  if uid is not null then
    new.last_edited_by := uid;
    if not (uid = any (new.edited_by)) then
      new.edited_by := new.edited_by || uid;
    end if;
  end if;
  return new;
end;
$$;
revoke execute on function exam.stamp_paper_editor() from public;

drop trigger stamp_version_editor on exam.question_papers;
create trigger stamp_version_editor before insert or update on exam.question_papers
  for each row execute function exam.stamp_paper_editor();
