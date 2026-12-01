"""Operator scripts on the test database: backup/restore round trip and CSV user import."""

# ruff: noqa: S603 - runs our own scripts with fixed arguments

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import uuid
from pathlib import Path
from types import ModuleType

import psycopg

ROOT = Path(__file__).resolve().parents[3]
TEST_DB = "viit_test"
EXAM_URL = "postgresql://worker_exam:worker-exam-local-only@127.0.0.1:54322/" + TEST_DB


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "infra" / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args], cwd=ROOT, capture_output=True, text=True, check=False
    )


def test_backup_restore_round_trip(db_url: str, tmp_path: Path) -> None:
    with psycopg.connect(EXAM_URL) as conn:
        texts = [r[0] for r in conn.execute("select text from exam.paper_questions").fetchall()]
    out = script("infra/scripts/backup.py", "backup", "--db", TEST_DB, "--out", str(tmp_path))
    assert out.returncode == 0, out.stderr[-500:]
    (backup,) = list(tmp_path.iterdir())
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    assert "exam.question_papers" in manifest["tables"]
    restored = script(
        "infra/scripts/backup.py", "restore", str(backup), "--target", "viit_restore_test"
    )
    assert restored.returncode == 0, restored.stdout + restored.stderr[-500:]
    assert "row counts match: True" in restored.stdout
    logs = out.stdout + out.stderr + restored.stdout + restored.stderr
    assert not any(t in logs for t in texts if len(t) > 12)  # exam text never printed
    assert (
        script("infra/scripts/backup.py", "restore", str(backup), "--target", "postgres").returncode
        != 0
    )  # never over the dev database


def test_import_users(db_url: str, tmp_path: Path) -> None:
    tag = uuid.uuid4().hex[:8]
    good = tmp_path / "people.csv"
    good.write_text(
        f"email,name,department,role\n"
        f"New.{tag}@viit.test,New Teacher,TST-CSE,faculty\n"
        f"new.{tag}@viit.test,New Teacher,TST-CSE,hod\n"
        f"faculty_a@viit.test,Test Faculty A,TST-CSE,faculty\n"
        f"quality.{tag}@viit.test,Quality Cell,,iqac\n",
        encoding="utf-8",
    )
    dry = script("infra/scripts/import_users.py", str(good), "--db", TEST_DB)
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "Dry run: 3 role(s) to add" in dry.stdout
    with psycopg.connect(_admin_url()) as conn:
        assert conn.execute(
            f"select count(*) from auth.users where email = 'new.{tag}@viit.test'"
        ).fetchone() == (0,)
    applied = script("infra/scripts/import_users.py", str(good), "--db", TEST_DB, "--apply")
    assert "Applied: 3 role(s) added" in applied.stdout, applied.stdout + applied.stderr
    again = script("infra/scripts/import_users.py", str(good), "--db", TEST_DB, "--apply")
    assert "Applied: 0 role(s) added" in again.stdout  # idempotent
    with psycopg.connect(_admin_url()) as conn:
        roles = conn.execute(
            "select r.role::text from app.user_roles r join app.profiles p on p.id = r.user_id "
            f"where p.email = 'new.{tag}@viit.test' order by 1"
        ).fetchall()
    assert roles == [("faculty",), ("hod",)]

    bad = tmp_path / "bad.csv"
    bad.write_text(
        "email,name,department,role\nx@viit.test,X,NOPE,faculty\ny@viit.test,Y,TST-CSE,principal\n",
        encoding="utf-8",
    )
    rejected = script("infra/scripts/import_users.py", str(bad), "--db", TEST_DB, "--apply")
    assert rejected.returncode == 1
    assert (
        "unknown department 'NOPE'" in rejected.stdout
        and "unknown role 'principal'" in rejected.stdout
    )


def _admin_url() -> str:
    """Local Supabase's default postgres login (local and CI only), to read auth.users back."""
    return "postgresql://postgres:postgres@127.0.0.1:54322/" + TEST_DB
