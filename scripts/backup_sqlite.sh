#!/usr/bin/env bash
set -euo pipefail

DB_PATH="${1:-data/job_hunt.db}"
BACKUP_DIR="${2:-data/backups}"
KEEP_COUNT="${KEEP_COUNT:-7}"

if [[ ! -f "$DB_PATH" ]]; then
  echo "ERROR: SQLite database not found at $DB_PATH" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/job_hunt_${STAMP}.db"

sqlite3 "$DB_PATH" ".backup '${OUT_FILE}'"
echo "Created SQLite backup: ${OUT_FILE}"

# Keep only the latest KEEP_COUNT backups
ls -1t "${BACKUP_DIR}"/job_hunt_*.db 2>/dev/null | tail -n +"$((KEEP_COUNT + 1))" | xargs -r rm -f
