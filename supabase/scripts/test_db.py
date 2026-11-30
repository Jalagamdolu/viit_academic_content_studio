"""(Re)build the separate test database from migrations: tests never touch the dev database.

    uv run python supabase/scripts/test_db.py            # rebuild `viit_test`
    uv run python supabase/scripts/test_db.py --pgtap    # rebuild, then run pgTAP against it

What it does, on the local Supabase Postgres container (`npx supabase start`/`db start`):
  1. drop and create the `viit_test` database (dev database `postgres` is not touched);
  2. copy only Supabase's own platform schemas (auth, storage, extensions; schema only, no
     data) from `postgres`, since our migrations build on auth.users and storage.buckets;
  3. apply supabase/migrations/*.sql in order, then supabase/seed.sql (synthetic data);
  4. create pgTAP (the CLI does this for its own runs).

pytest calls rebuild() once per session (repo-root conftest.py), so every run starts from
exactly the migrations + seed and row counts are exact. CI runs the same script.
"""

# Dev/CI tool: runs fixed docker/psql commands; the database name comes from our own env var.
# ruff: noqa: S603, S607, S608

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "supabase" / "migrations"
SEED = ROOT / "supabase" / "seed.sql"
TESTS = ROOT / "supabase" / "tests" / "database"
TEST_DB = os.environ.get("VIIT_TEST_DB_NAME", "viit_test")
PLATFORM_SCHEMAS = ("auth", "storage", "extensions")
PG_PROVE_IMAGE = "public.ecr.aws/supabase/pg_prove:3.36"


def db_container() -> str:
    out = subprocess.run(
        ["docker", "ps", "--filter", "name=supabase_db_", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    if not out:
        raise SystemExit("local Supabase database is not running (npx supabase db start)")
    return out[0]


def psql(container: str, db: str, sql: str, *, user: str = "postgres") -> None:
    subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            container,
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-q",
            "-U",
            user,
            "-d",
            db,
        ],
        input=sql.encode("utf-8"),
        check=True,
        stdout=subprocess.DEVNULL,
    )


def rebuild(*, quiet: bool = False) -> str:
    container = db_container()
    say = (lambda *_: None) if quiet else print
    say(f"rebuilding {TEST_DB} on {container}")
    psql(
        container,
        "postgres",
        f"select pg_terminate_backend(pid) from pg_stat_activity where datname = '{TEST_DB}';\n"
        f"drop database if exists {TEST_DB};\ncreate database {TEST_DB};\n",
    )
    dump = subprocess.run(
        [
            "docker",
            "exec",
            container,
            "pg_dump",
            "-U",
            "supabase_admin",
            "-d",
            "postgres",
            "--schema-only",
            "--no-publications",
            "--no-subscriptions",
            *[f"--schema={s}" for s in PLATFORM_SCHEMAS],
            "--extension=pgcrypto",
            "--extension=uuid-ossp",
        ],
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    # Our own migrations put a trigger on auth.users; it comes back with them, not with the
    # platform schema (it references `app`, which does not exist yet at this point).
    dump = "\n".join(line for line in dump.splitlines() if "on_auth_user_created" not in line)
    psql(container, TEST_DB, dump, user="supabase_admin")
    for migration in sorted(MIGRATIONS.glob("*.sql")):
        psql(container, TEST_DB, migration.read_text(encoding="utf-8"))
    psql(container, TEST_DB, SEED.read_text(encoding="utf-8"))
    _load_seed_csvs()
    psql(
        container,
        TEST_DB,
        "create extension if not exists pgtap with schema extensions;",
        user="supabase_admin",
    )
    say(f"{TEST_DB}: {len(list(MIGRATIONS.glob('*.sql')))} migrations + seed applied")
    return TEST_DB


def _load_seed_csvs() -> None:
    """supabase/seed/*.csv (catalogue, question bank): same loader as the dev database."""
    import importlib.util

    path = ROOT / "supabase" / "scripts" / "load_seed_csv.py"
    spec = importlib.util.spec_from_file_location("viit_load_seed_csv", path)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.load(TEST_DB, quiet=True)


def run_pgtap() -> int:
    """pg_prove against the test database, inside the database container's network."""
    container = db_container()
    files = sorted(p.name for p in TESTS.glob("*.sql"))
    cmd = [
        "docker",
        "run",
        "--rm",
        f"--network=container:{container}",
        "-v",
        f"{TESTS}:/tests:ro",
        "-e",
        "PGPASSWORD=postgres",
        PG_PROVE_IMAGE,
        "pg_prove",
        "-h",
        "127.0.0.1",
        "-U",
        "postgres",
        "-d",
        TEST_DB,
        *[f"/tests/{f}" for f in files],
    ]
    return subprocess.run(cmd).returncode


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--pgtap", action="store_true", help="run pgTAP after rebuilding")
    args = parser.parse_args()
    rebuild()
    if args.pgtap:
        sys.exit(run_pgtap())


if __name__ == "__main__":
    main()
