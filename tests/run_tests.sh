#!/usr/bin/env bash
# =============================================================================
# tests/run_tests.sh - smoke + assertion tests for pgscout.
#
# Creates a scratch database, loads fixture.sql and edge_types.sql, runs every
# script in ../sql with ON_ERROR_STOP=1 (any SQL error fails the test), then
# checks a few known values. The scratch database is dropped at the end.
#
# Needs: psql, and a role allowed to CREATE DATABASE (+ contrib package for pg_trgm).
# Connection: standard libpq variables (PGHOST, PGPORT, PGUSER, PGPASSWORD).
# Usage:  bash tests/run_tests.sh            (optionally TEST_DB=name ADMIN_DB=postgres)
# =============================================================================
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SQL="$HERE/../sql"
ADMIN_DB="${ADMIN_DB:-postgres}"
TEST_DB="${TEST_DB:-pgscout_test}"
fail=0

ok()   { echo "  PASS  $1"; }
bad()  { echo "  FAIL  $1"; fail=1; }
q()    { psql -X -At -d "$TEST_DB" -c "$1"; }

psql -X -q -d "$ADMIN_DB" -c "DROP DATABASE IF EXISTS $TEST_DB" -c "CREATE DATABASE $TEST_DB" || exit 1
trap 'psql -X -q -d "$ADMIN_DB" -c "DROP DATABASE IF EXISTS $TEST_DB" >/dev/null 2>&1' EXIT

echo "== loading fixtures"
psql -X -q -v ON_ERROR_STOP=1 -d "$TEST_DB" -f "$HERE/fixture.sql"    >/dev/null || { echo "fixture.sql failed"; exit 1; }
psql -X -q -v ON_ERROR_STOP=1 -d "$TEST_DB" -f "$HERE/edge_types.sql" >/dev/null || { echo "edge_types.sql failed"; exit 1; }

echo "== every script must run without SQL errors"
for f in "$SQL"/*.sql; do
  if psql -X -q -v ON_ERROR_STOP=1 -d "$TEST_DB" -f "$f" >/dev/null 2>/tmp/pgscout_err.txt; then ok "$(basename "$f")"
  else bad "$(basename "$f")"; cat /tmp/pgscout_err.txt; fi
done

echo "== 08 query B on a table with awkward names and types (json, xml, point, json[], ...)"
sed "s/SELECT NULL::text AS schema_name,/SELECT 'edge'::text AS schema_name,/; s/           NULL::text AS table_name /           'Weird Table'::text AS table_name /" \
    "$SQL/08_exact_counts.sql" > /tmp/pgscout_08_edge.sql
if psql -X -q -v ON_ERROR_STOP=1 -d "$TEST_DB" -f /tmp/pgscout_08_edge.sql >/dev/null 2>/tmp/pgscout_err.txt; then ok "08 edge types"; else bad "08 edge types"; cat /tmp/pgscout_err.txt; fi

echo "== known values"
# Re-runs a tiny part of the logic and compares with what the fixture guarantees.
[ "$(q "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind IN ('r','p') AND n.nspname='shop'")" = "9" ] && ok "9 tables in schema shop" || bad "table count"
out="$(psql -X -At -F'|' -d "$TEST_DB" -f "$SQL/01_database_overview.sql")"
echo "$out" | grep -q "^Objects|tables (incl. partitions)|11$"        && ok "overview: 11 tables"        || bad "overview tables"
echo "$out" | grep -q "^Objects|  of which partitions|4$"             && ok "overview: 4 partitions"     || bad "overview partitions"
out="$(psql -X -At -F'|' -d "$TEST_DB" -f "$SQL/05_index_inspection.sql")"
echo "$out" | grep -q "idx_cust_name, idx_cust_name_dup"              && ok "duplicate index detected"   || bad "duplicate index"
out="$(psql -X -At -F'|' -d "$TEST_DB" -f "$SQL/06_database_objects.sql")"
echo "$out" | grep -q "no_pk_log"                                     && ok "table without PK detected"  || bad "no-PK table"
echo "$out" | grep -q "order_items_product_id_fkey.*|f$"              && ok "unindexed FK detected"      || bad "unindexed FK"
out="$(psql -X -At -F'|' -d "$TEST_DB" -f "$SQL/08_exact_counts.sql" | grep '^shop|customers|')"
echo "$out" | grep -q "^shop|customers|5000|"                         && ok "exact row count = 5000"     || bad "exact count"

echo
[ "$fail" = 0 ] && echo "ALL TESTS PASSED" || { echo "SOME TESTS FAILED"; exit 1; }
