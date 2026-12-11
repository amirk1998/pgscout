#!/usr/bin/env bash
# =============================================================================
# run_all_databases.sh - run the inspection set on EVERY database of a server.
#
# Why this is needed: PostgreSQL system catalogs (pg_class, pg_attribute, ...) are
# PER DATABASE. One connection can only ever see the database it is connected to,
# so "inspect all databases" means "open one connection per database".
#
# Connection settings use the standard libpq environment variables, so no
# passwords appear on the command line:
#   PGHOST PGPORT PGUSER PGPASSWORD (or ~/.pgpass, chmod 600)
#
# Usage:
#   ./run_all_databases.sh                       # all connectable, non-template databases
#   DATABASES="shop crm" ./run_all_databases.sh  # only these databases
#   INCLUDE_EXACT=1 ./run_all_databases.sh       # also run 08 (full table scans!)
#   OUT_DIR=./reports ADMIN_DB=postgres ./run_all_databases.sh
#
# Output: $OUT_DIR/<database>/<script>.txt  (+ <script>.err when psql wrote errors)
# Requires: psql in PATH. Read-only: the scripts only SELECT.
# =============================================================================
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SQL_DIR="$SCRIPT_DIR/../sql"
ADMIN_DB="${ADMIN_DB:-postgres}"                      # any database we can connect to, used only to list the others
OUT_DIR="${OUT_DIR:-./reports/pgscout_$(date +%Y%m%d_%H%M%S)}"

SCRIPTS=(01_database_overview 02_schema_inspection 03_table_inspection 04_column_inspection
         05_index_inspection 06_database_objects 07_data_statistics)
[ "${INCLUDE_EXACT:-0}" = "1" ] && SCRIPTS+=(08_exact_counts)

if [ -z "${DATABASES:-}" ]; then
  # Skip templates (not real data) and databases that refuse connections or that
  # this role may not CONNECT to - otherwise the loop would just print errors.
  DATABASES="$(psql -X -At -d "$ADMIN_DB" -c \
    "SELECT datname FROM pg_database
      WHERE datallowconn AND NOT datistemplate AND has_database_privilege(datname, 'CONNECT')
      ORDER BY datname")" || { echo "Cannot list databases via '$ADMIN_DB'" >&2; exit 1; }
fi

mkdir -p "$OUT_DIR"
# Server-level overview: needs only one connection, catalog is shared.
psql -X -d "$ADMIN_DB" -P pager=off -f "$SQL_DIR/00_server_databases.sql" > "$OUT_DIR/00_server_databases.txt" 2>&1

# 'while read' (not 'for') keeps database names with spaces intact.
printf '%s\n' $DATABASES | while IFS= read -r db; do
  [ -z "$db" ] && continue
  echo "==> $db"
  mkdir -p "$OUT_DIR/$db"
  for s in "${SCRIPTS[@]}"; do
    # -X: ignore ~/.psqlrc so output is predictable.  ON_ERROR_STOP=0: one failing
    # query (e.g. permission) must not stop the remaining queries in the same file.
    psql -X -d "$db" -v ON_ERROR_STOP=0 -P pager=off -f "$SQL_DIR/$s.sql" \
         > "$OUT_DIR/$db/$s.txt" 2> "$OUT_DIR/$db/$s.err"
    [ -s "$OUT_DIR/$db/$s.err" ] || rm -f "$OUT_DIR/$db/$s.err"   # keep .err only if non-empty
  done
done
echo "Reports written to: $OUT_DIR"
# Render reports from the TXT outputs; inspection SQL is not re-run.
if command -v python3 >/dev/null 2>&1; then
  python3 "$SCRIPT_DIR/../reporting/report.py" "$OUT_DIR"
elif command -v python >/dev/null 2>&1; then
  python "$SCRIPT_DIR/../reporting/report.py" "$OUT_DIR"
else
  echo "Python 3 is required to generate Markdown/HTML reports; TXT outputs are available at $OUT_DIR" >&2
  exit 1
fi
