"""Import users and roles from a CSV (no admin UI). Dry run unless --apply.

    uv run python infra/scripts/import_users.py people.csv            # show the plan
    uv run python infra/scripts/import_users.py people.csv --apply    # do it
    options: --db postgres (local database name)

CSV header: email,name,department,role
  role        faculty | hod | iqac | admin
  department  a department code from app.departments (required for faculty and hod;
              may be empty for iqac/admin, meaning institution-wide)
One row = one role; repeat the email for a second role (e.g. hod + faculty).

Idempotent: a user that exists is reused, a role that exists is skipped; nothing is
removed. Any invalid row (unknown role or department, bad email, wrong domain when
ALLOWED_EMAIL_DOMAIN is set) rejects the whole file before anything is written.
New people get an auth user without a password; they sign in with Google (same email).
"""

# Operator tool: fixed docker/psql commands; the CSV travels through COPY, never into SQL text.
# ruff: noqa: S603, S607

from __future__ import annotations

import argparse
import csv
import io
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROLES = ("faculty", "hod", "iqac", "admin")
NEEDS_DEPARTMENT = ("faculty", "hod")
EMAIL = re.compile(r"^[^@\s,]+@[^@\s,]+\.[^@\s,]+$")
DB_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


@dataclass(frozen=True)
class Row:
    email: str
    name: str
    department: str
    role: str


def container() -> str:
    out = subprocess.run(
        ["docker", "ps", "--filter", "name=supabase_db_", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    if not out:
        raise SystemExit("local Supabase database is not running")
    return out[0]


def psql(db: str, script: str) -> str:
    done = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            container(),
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-qAt",
            "-U",
            "supabase_admin",
            "-d",
            db,
        ],
        input=script.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        raise SystemExit("psql failed: " + done.stderr.decode("utf-8", "replace").strip()[-500:])
    return done.stdout.decode("utf-8")


def copy_block(rows: list[Row]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for r in rows:
        writer.writerow([r.email, r.name, r.department, r.role])
    return (
        "create temp table imp (email text, name text, department text, role text);\n"
        "copy imp from stdin with (format csv);\n" + buf.getvalue() + "\\.\n"
    )


def parse(path: Path, departments: set[str], domain: str) -> tuple[list[Row], list[str]]:
    rows, errors = [], []
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or set(reader.fieldnames) != {
            "email",
            "name",
            "department",
            "role",
        }:
            return [], ["header must be exactly: email,name,department,role"]
        for n, raw in enumerate(reader, start=2):
            r = Row(
                email=(raw["email"] or "").strip().lower(),
                name=(raw["name"] or "").strip(),
                department=(raw["department"] or "").strip(),
                role=(raw["role"] or "").strip().lower(),
            )
            where = f"line {n}"
            if not EMAIL.match(r.email):
                errors.append(f"{where}: not an email")
            elif domain and not r.email.endswith("@" + domain):
                errors.append(f"{where}: not a @{domain} address")
            if r.role not in ROLES:
                errors.append(f"{where}: unknown role {r.role!r} (use {', '.join(ROLES)})")
            if r.department and r.department not in departments:
                errors.append(f"{where}: unknown department {r.department!r}")
            elif not r.department and r.role in NEEDS_DEPARTMENT:
                errors.append(f"{where}: {r.role} needs a department")
            if not r.name:
                errors.append(f"{where}: name is empty")
            rows.append(r)
    dupes = {(r.email, r.role, r.department) for r in rows}
    if len(dupes) != len(rows):
        errors.append("the same email + role + department appears twice")
    return rows, errors


PLAN = """
select i.email, i.role, coalesce(nullif(i.department, ''), '-'),
       case when u.id is null then 'new user' else 'existing user' end,
       case when ur.id is null then 'add role' else 'unchanged' end
from imp i
left join auth.users u on lower(u.email) = i.email
left join app.departments d on d.code = nullif(i.department, '')
left join app.user_roles ur on ur.user_id = u.id and ur.role = i.role::app.user_role
     and ur.department_id is not distinct from d.id
order by 1, 2;
"""

APPLY = """
begin;
insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at,
  raw_app_meta_data, raw_user_meta_data, created_at, updated_at,
  confirmation_token, email_change, email_change_token_new, recovery_token)
select distinct on (i.email)
  '00000000-0000-0000-0000-000000000000', gen_random_uuid(), 'authenticated', 'authenticated',
  i.email, now(), '{"provider":"google","providers":["google"]}'::jsonb,
  jsonb_build_object('full_name', i.name), now(), now(), '', '', '', ''
from imp i
where not exists (select 1 from auth.users u where lower(u.email) = i.email)
order by i.email;
insert into app.user_roles (user_id, role, department_id)
select p.id, i.role::app.user_role, d.id
from imp i
join app.profiles p on lower(p.email) = i.email
left join app.departments d on d.code = nullif(i.department, '')
on conflict on constraint user_roles_unique do nothing;
insert into ops.audit_log (actor_kind, action, entity_type, details)
select 'system', 'users.import', 'user_role', jsonb_build_object('rows', count(*)) from imp;
commit;
"""


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("csv")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--db", default="postgres")
    args = p.parse_args()
    if not DB_NAME.match(args.db):
        raise SystemExit("invalid database name")
    departments = {d for d in psql(args.db, "select code from app.departments;").split() if d}
    rows, errors = parse(Path(args.csv), departments, os.environ.get("ALLOWED_EMAIL_DOMAIN", ""))
    if errors:
        print("Rejected, nothing written:")
        for e in errors:
            print(f"  {e}")
        sys.exit(1)
    plan = psql(args.db, copy_block(rows) + PLAN).splitlines()
    for line in plan:
        email, role, dept, user, action = line.split("|")
        print(f"  {email:<40} {role:<8} {dept:<12} {user:<14} {action}")
    todo = sum(1 for line in plan if line.endswith("|add role"))
    if not args.apply:
        print(f"Dry run: {todo} role(s) to add. Re-run with --apply to write.")
        return
    psql(args.db, copy_block(rows) + APPLY)
    print(f"Applied: {todo} role(s) added.")


if __name__ == "__main__":
    main()
