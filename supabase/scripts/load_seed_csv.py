"""Load the seed CSVs in supabase/seed/ into a database (no admin import UI).

    uv run python supabase/scripts/load_seed_csv.py            # dev database (postgres)
    uv run python supabase/scripts/load_seed_csv.py viit_test  # test database

File name -> table: `<schema>.<table>.csv` (e.g. app.resource_catalogue.csv,
exam.question_bank.csv). The header row names the columns. Rows are appended with
COPY ... FROM STDIN (CSV, header) as the postgres role inside the local Supabase container;
files with only a header load nothing. Synthetic data only.
"""

# Dev/CI tool: fixed docker/psql commands; table names come from fixed file-name patterns.
# ruff: noqa: S603, S607

from __future__ import annotations

import csv
import io
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEED_DIR = ROOT / "supabase" / "seed"
NAME = re.compile(r"^(app|exam)\.([a-z_]+)\.csv$")


def _container() -> str:
    out = subprocess.run(
        ["docker", "ps", "--filter", "name=supabase_db_", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    if not out:
        raise SystemExit("local Supabase database is not running")
    return out[0]


def load(db: str = "postgres", *, quiet: bool = False) -> dict[str, int]:
    container = _container()
    counts: dict[str, int] = {}
    for path in sorted(SEED_DIR.glob("*.csv")):
        m = NAME.match(path.name)
        if not m:
            raise SystemExit(f"unexpected seed file name {path.name}")
        text = path.read_text(encoding="utf-8")
        reader = csv.reader(io.StringIO(text))
        header = next(reader, None)
        rows = sum(1 for _ in reader)
        if not header or rows == 0:
            counts[path.name] = 0
            continue
        columns = ", ".join(c.strip() for c in header)
        if not re.fullmatch(r"[a-z_, ]+", columns):
            raise SystemExit(f"bad header in {path.name}")
        table = f"{m.group(1)}.{m.group(2)}"
        sql = f"\\copy {table} ({columns}) from stdin with (format csv, header true)"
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
                "postgres",
                "-d",
                db,
                "-c",
                sql,
            ],
            input=text.encode("utf-8"),
            check=True,
            stdout=subprocess.DEVNULL,
        )
        counts[path.name] = rows
    if not quiet:
        for name, n in counts.items():
            print(f"{name}: {n} rows")
    return counts


if __name__ == "__main__":
    load(sys.argv[1] if len(sys.argv) > 1 else "postgres")
