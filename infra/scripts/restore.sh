#!/usr/bin/env sh
# Restore a backup into a FRESH local database and verify row counts + file hashes.
#   infra/scripts/restore.sh var/backups/<ts> [--target viit_restore] [--upload]
set -eu
cd "$(dirname "$0")/../.."
exec uv run python infra/scripts/backup.py restore "$@"
