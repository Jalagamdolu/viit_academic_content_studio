"""Backup and restore (rule 8: the database AND the files).

    uv run python infra/scripts/backup.py backup  [--db postgres]
    uv run python infra/scripts/backup.py restore var/backups/<ts> --target viit_restore [--upload]

backup -> var/backups/<UTC timestamp>/
  db.dump        pg_dump -Fc --data-only of schemas app, ops, exam, procrastinate
  auth.dump      auth.users + auth.identities (app.profiles references them)
  files/<bucket>/<path>   every object of every PRIVATE storage bucket (course-files,
                 sealed-papers, ...), downloaded with the server-side storage key
  manifest.json  row count per table + sha256 per file (counts and hashes only)

restore -> a FRESH local database `--target` (never the dev database `postgres` unless
--allow-dev): platform schemas + supabase/migrations, then the data, then a check that
every table's row count and every file's hash match the manifest. Files are restored to
var/restore/<target>/files; `--upload` also puts them back into Storage (live stack).

Exam data is inside the dumps and files/sealed-papers; this script prints table names,
counts and hashes only, never row contents or file names of the sealed bucket.
var/ is git-ignored. Copy the backup folder off the machine (encrypted) yourself.
"""

# Operator tool: fixed docker/psql commands; names come from our own arguments.
# ruff: noqa: S603, S607, S608

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "supabase" / "migrations"
SCHEMAS = ("app", "ops", "exam", "procrastinate")
AUTH_TABLES = ("auth.users", "auth.identities")
PLATFORM_SCHEMAS = ("auth", "storage", "extensions")
NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def container() -> str:
    out = subprocess.run(
        ["docker", "ps", "--filter", "name=supabase_db_", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    if not out:
        raise SystemExit("local Supabase database is not running (npx supabase db start)")
    return out[0]


def sh(args: list[str], *, data: bytes | None = None) -> bytes:
    done = subprocess.run(args, input=data, capture_output=True, check=False)
    if done.returncode != 0:  # schema/command errors only: the SQL we send holds no row data
        err = done.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise SystemExit(f"{args[3] if len(args) > 3 else args[0]} failed: " + " | ".join(err))
    return done.stdout


def psql(db: str, sql: str, *, user: str = "supabase_admin") -> str:
    out = sh(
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
            user,
            "-d",
            db,
        ],
        data=sql.encode("utf-8"),
    )
    return out.decode("utf-8")


def row_counts(db: str) -> dict[str, int]:
    tables = [
        line
        for line in psql(
            db,
            "select format('%I.%I', schemaname, tablename) from pg_tables where schemaname in "
            f"({', '.join(repr(s) for s in SCHEMAS)}) order by 1;",
        ).split()
        if line
    ] + list(AUTH_TABLES)
    sql = " union all ".join(f"select '{t}', count(*) from {t}" for t in tables) + ";"
    return {name: int(n) for name, n in (line.split("|") for line in psql(db, sql).split())}


def env(name: str) -> str:
    """From the environment, else the repo's .env (read, never printed)."""
    if os.environ.get(name):
        return os.environ[name]
    path = ROOT / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip()
    return ""


def storage() -> Any:
    from viit_core.storage import SupabaseStorage

    url = env("BACKUP_SUPABASE_URL") or env("SUPABASE_URL").replace(
        "host.docker.internal", "127.0.0.1"
    )
    return SupabaseStorage(url, env("SUPABASE_STORAGE_KEY"))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- backup
def backup(db: str, out_root: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = out_root / stamp
    out.mkdir(parents=True)
    c = container()
    base = ["docker", "exec", c, "pg_dump", "-U", "supabase_admin", "-d", db, "-Fc", "--data-only"]
    (out / "db.dump").write_bytes(sh([*base, *[f"--schema={s}" for s in SCHEMAS]]))
    (out / "auth.dump").write_bytes(sh([*base, *[f"--table={t}" for t in AUTH_TABLES]]))
    counts = row_counts(db)

    objects = [
        tuple(line.split("|", 1))
        for line in psql(
            db,
            "select o.bucket_id, o.name from storage.objects o join storage.buckets b "
            "on b.id = o.bucket_id where not b.public order by 1, 2;",
        ).splitlines()
        if line
    ]
    files: dict[str, str] = {}

    async def fetch() -> None:
        st = storage()
        for bucket, name in objects:
            data = await st.download(bucket, name)
            target = out / "files" / bucket / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            files[f"{bucket}/{name}"] = sha(data)

    if objects:
        asyncio.run(fetch())
    manifest = {"created": stamp, "db": db, "schemas": SCHEMAS, "tables": counts, "files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    per_bucket: dict[str, int] = {}
    for key in files:
        per_bucket[key.split("/", 1)[0]] = per_bucket.get(key.split("/", 1)[0], 0) + 1
    print(
        f"backup {out}: {len(counts)} tables, "
        f"{sum(counts.values())} rows, files per bucket {per_bucket}"
    )
    return out


# ---------------------------------------------------------------- restore
def fresh_database(target: str) -> None:
    psql(
        "postgres",
        f"select pg_terminate_backend(pid) from pg_stat_activity where datname = '{target}';\n"
        f"drop database if exists {target};\n",
    )
    # owned by postgres: the migrations run as postgres, like on the dev database
    psql("postgres", f"create database {target};\n", user="postgres")
    dump = sh(
        [
            "docker",
            "exec",
            container(),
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
        ]
    ).decode("utf-8")
    dump = "\n".join(line for line in dump.splitlines() if "on_auth_user_created" not in line)
    psql(target, dump)
    for migration in sorted(MIGRATIONS.glob("*.sql")):
        psql(target, migration.read_text(encoding="utf-8"), user="postgres")


def restore(src: Path, target: str, *, allow_dev: bool, upload: bool) -> bool:
    if not NAME.match(target):
        raise SystemExit("invalid target database name")
    if target == "postgres" and not allow_dev:
        raise SystemExit("refusing to overwrite the dev database (use a fresh --target)")
    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    fresh_database(target)
    # migrations insert some rows (built-in templates, ...): the backup is the truth
    tables = [t for t in manifest["tables"] if t not in AUTH_TABLES]
    seeded = [t for t, n in row_counts(target).items() if n and t in (*tables, *AUTH_TABLES)]
    if seeded:  # replica role: the append-only guards are for the app, not a fresh restore
        psql(
            target,
            f"set session_replication_role = replica;\ntruncate {', '.join(seeded)} cascade;\n",
        )
    c = container()
    for dump in ("auth.dump", "db.dump"):
        sh(
            [
                "docker",
                "exec",
                "-i",
                c,
                "pg_restore",
                "-U",
                "supabase_admin",
                "-d",
                target,
                "--data-only",
                "--disable-triggers",
                "--exit-on-error",
            ],
            data=(src / dump).read_bytes(),
        )
    counts = row_counts(target)
    bad_tables = [t for t, n in manifest["tables"].items() if counts.get(t) != n]

    files_out = ROOT / "var" / "restore" / target / "files"
    bad_files = []
    for key, digest in manifest["files"].items():
        data = (src / "files" / key).read_bytes()
        if sha(data) != digest:
            bad_files.append(key)
            continue
        target_file = files_out / key
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_bytes(data)
    if upload and manifest["files"]:
        from viit_core.storage import StorageError

        async def put() -> None:
            st = storage()
            for key in manifest["files"]:
                bucket, name = key.split("/", 1)
                try:
                    await st.upload(
                        bucket, name, (src / "files" / key).read_bytes(), "application/octet-stream"
                    )
                except StorageError as exc:
                    if exc.status != 409:  # already there
                        raise

        asyncio.run(put())
    ok = not bad_tables and not bad_files
    print(
        f"restore into {target}: {len(counts)} tables, {sum(counts.values())} rows; "
        f"{len(manifest['files'])} files; row counts match: {not bad_tables}; "
        f"file hashes match: {not bad_files}"
    )
    for t in bad_tables:
        print(f"  MISMATCH {t}: backup {manifest['tables'][t]}, restored {counts.get(t)}")
    if bad_files:
        print(f"  {len(bad_files)} files with a wrong hash")
    return ok


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--db", default="postgres")
    b.add_argument("--out", default=str(ROOT / "var" / "backups"))
    r = sub.add_parser("restore")
    r.add_argument("backup_dir")
    r.add_argument("--target", default="viit_restore")
    r.add_argument("--allow-dev", action="store_true")
    r.add_argument("--upload", action="store_true", help="also put files back into Storage")
    args = p.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    if args.cmd == "backup":
        if not NAME.match(args.db):
            raise SystemExit("invalid database name")
        backup(args.db, Path(args.out))
    else:
        ok = restore(
            Path(args.backup_dir), args.target, allow_dev=args.allow_dev, upload=args.upload
        )
        raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
