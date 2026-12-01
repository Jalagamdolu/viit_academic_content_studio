#!/usr/bin/env sh
# Backup = database dump AND storage files (rule 8). See docs/runbook.md and backup.py.
#   infra/scripts/backup.sh [--db postgres]   -> var/backups/<UTC timestamp>/
set -eu
cd "$(dirname "$0")/../.."
exec uv run python infra/scripts/backup.py backup "$@"
