/*
================================================================================
 05_index_inspection.sql
 Purpose   : (A) Full index inventory with type, key/INCLUDE columns, predicate,
                 size, constraint backing, validity and usage counters.
             (B) Candidates for UNUSED / rarely used indexes.
             (C) Duplicate (identical) indexes.
             (D) Invalid indexes (failed CREATE INDEX CONCURRENTLY).
 Connect to: The database you want to inspect.
 Version   : PostgreSQL 12+ (indnkeyatts/INCLUDE columns need 11). Tested on 16.
             PG16+ also exposes pg_stat_all_indexes.last_idx_scan (not used here
             to keep the scripts portable; add it if you are on 16+).
 Privileges: Any role. Sizes and pg_stat_* index counters are visible to all.
 Cost      : Cheap. No table scans.
 Accuracy  : Definitions and sizes are exact. idx_scan counters are cumulative
             since the last stats reset - see the caveats before Query B.
 pgAdmin / DBeaver: run each query separately.
================================================================================
*/

-- -----------------------------------------------------------------------------
-- Query A - Index inventory
-- -----------------------------------------------------------------------------
-- * pg_get_indexdef(index_oid, column_no, pretty) returns ONE column's text, and
--   correctly renders expression columns such as lower(email).
-- * indnkeyatts = number of key columns; columns after that are INCLUDE columns.
-- * pg_constraint.conindid is also set for FOREIGN KEYS (it points to the
--   referenced unique index), so we restrict the join to p/u/x constraints that
--   belong to the same table as the index.
SELECT
    n.nspname                                               AS schema_name,
    t.relname                                               AS table_name,
    ic.relname                                              AS index_name,
    am.amname                                               AS index_type,       -- btree, hash, gin, gist, spgist, brin, ...
    (SELECT string_agg(pg_catalog.pg_get_indexdef(i.indexrelid, k, true), ', ' ORDER BY k)
       FROM generate_series(1, i.indnkeyatts) AS k)         AS key_columns,
    (SELECT string_agg(pg_catalog.pg_get_indexdef(i.indexrelid, k, true), ', ' ORDER BY k)
       FROM generate_series(i.indnkeyatts + 1, i.indnatts) AS k) AS include_columns,
    pg_catalog.pg_get_expr(i.indpred, i.indrelid)           AS partial_predicate, -- non-NULL = partial index
    CASE WHEN i.indisprimary THEN 'PRIMARY KEY'
         WHEN con.contype = 'u' THEN 'UNIQUE constraint'
         WHEN con.contype = 'x' THEN 'EXCLUDE constraint'
         WHEN i.indisunique     THEN 'UNIQUE index (no constraint)'
         ELSE 'plain index' END                             AS role,
    i.indisunique                                           AS is_unique,
    i.indisprimary                                          AS is_primary,
    i.indisvalid                                            AS is_valid,          -- false = broken build, ignored by planner
    i.indisclustered                                        AS is_clustered,
    CASE WHEN ic.relkind = 'I' THEN 'partitioned index (no storage)'
         ELSE pg_catalog.pg_size_pretty(pg_catalog.pg_relation_size(i.indexrelid)) END AS index_size,
    CASE WHEN ic.relkind = 'I' THEN 0 ELSE pg_catalog.pg_relation_size(i.indexrelid) END AS index_bytes,
    s.idx_scan                                              AS scans_since_stats_reset,
    s.idx_tup_read                                          AS tuples_read,
    s.idx_tup_fetch                                         AS tuples_fetched,
    pg_catalog.pg_get_indexdef(i.indexrelid)                AS full_definition
FROM pg_catalog.pg_index AS i
JOIN pg_catalog.pg_class AS ic ON ic.oid = i.indexrelid
JOIN pg_catalog.pg_class AS t  ON t.oid  = i.indrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = t.relnamespace
JOIN pg_catalog.pg_am AS am ON am.oid = ic.relam
LEFT JOIN pg_catalog.pg_constraint AS con
       ON con.conindid = i.indexrelid AND con.conrelid = i.indrelid AND con.contype IN ('p','u','x')
LEFT JOIN pg_catalog.pg_stat_all_indexes AS s ON s.indexrelid = i.indexrelid
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, t.relname, ic.relname;

-- -----------------------------------------------------------------------------
-- Query B - Unused / rarely used index CANDIDATES
-- -----------------------------------------------------------------------------
-- READ THIS BEFORE DROPPING ANYTHING. idx_scan = 0 is evidence, not proof:
--  1. Counters are cumulative since stats reset (see stats_reset below). A
--     freshly reset or recently restored database makes every index look unused.
--  2. Counters are per server. If reads go to a REPLICA, the primary shows 0.
--  3. Seasonal jobs (month-end, yearly reports) may not have run yet.
--  4. An index on a FOREIGN KEY column can show 0 scans yet still make
--     DELETE/UPDATE on the parent table fast (Query in script 06 checks FK coverage).
--  5. Unique/PK/exclusion indexes enforce rules even if never scanned; they are
--     excluded here for that reason.
-- Dropping is only safe after observing a full business cycle; test with
-- DROP INDEX CONCURRENTLY in staging first.
SELECT
    n.nspname                                   AS schema_name,
    t.relname                                   AS table_name,
    ic.relname                                  AS index_name,
    am.amname                                   AS index_type,
    pg_catalog.pg_size_pretty(pg_catalog.pg_relation_size(i.indexrelid)) AS index_size,
    s.idx_scan                                  AS scans_since_stats_reset,
    (SELECT sd.stats_reset FROM pg_catalog.pg_stat_database sd
      WHERE sd.datname = pg_catalog.current_database()) AS stats_reset_at,
    pg_catalog.pg_get_indexdef(i.indexrelid)    AS definition
FROM pg_catalog.pg_index AS i
JOIN pg_catalog.pg_class AS ic ON ic.oid = i.indexrelid
JOIN pg_catalog.pg_class AS t  ON t.oid  = i.indrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = t.relnamespace
JOIN pg_catalog.pg_am AS am ON am.oid = ic.relam
JOIN pg_catalog.pg_stat_all_indexes AS s ON s.indexrelid = i.indexrelid
WHERE s.idx_scan = 0
  AND NOT i.indisunique AND NOT i.indisprimary AND NOT i.indisexclusion
  AND ic.relkind = 'i'                                   -- skip partitioned-index shells (no storage / stats)
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY pg_catalog.pg_relation_size(i.indexrelid) DESC, n.nspname, t.relname;

-- -----------------------------------------------------------------------------
-- Query C - Duplicate indexes (same table, columns, opclasses, predicate, method)
-- -----------------------------------------------------------------------------
-- We group by the *catalog identity* of an index definition. Two indexes that
-- match on all these keys are functionally identical, so one is pure overhead
-- (extra write cost + disk). NOT detected: prefix-redundant indexes such as
-- (a) vs (a, b) - those need human judgement.
SELECT
    n.nspname                                   AS schema_name,
    t.relname                                   AS table_name,
    count(*)                                    AS identical_indexes,
    string_agg(ic.relname, ', ' ORDER BY ic.relname) AS index_names,
    pg_catalog.pg_size_pretty(sum(pg_catalog.pg_relation_size(i.indexrelid))) AS combined_size,
    pg_catalog.pg_size_pretty(sum(pg_catalog.pg_relation_size(i.indexrelid))
                              - max(pg_catalog.pg_relation_size(i.indexrelid))) AS reclaimable_if_deduped
FROM pg_catalog.pg_index AS i
JOIN pg_catalog.pg_class AS ic ON ic.oid = i.indexrelid
JOIN pg_catalog.pg_class AS t  ON t.oid  = i.indrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = t.relnamespace
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
GROUP BY n.nspname, t.relname, t.oid, ic.relam,
         i.indkey::text, i.indclass::text, i.indcollation::text, i.indoption::text,
         pg_catalog.pg_get_expr(i.indpred, i.indrelid),
         pg_catalog.pg_get_expr(i.indexprs, i.indrelid)
HAVING count(*) > 1
ORDER BY sum(pg_catalog.pg_relation_size(i.indexrelid)) DESC;

-- -----------------------------------------------------------------------------
-- Query D - Invalid or not-ready indexes
-- -----------------------------------------------------------------------------
-- CREATE INDEX CONCURRENTLY that fails leaves an INVALID index behind: it is
-- maintained on every write but never used by queries. Drop and recreate it.
SELECT
    n.nspname AS schema_name, t.relname AS table_name, ic.relname AS index_name,
    i.indisvalid AS is_valid, i.indisready AS is_ready,
    pg_catalog.pg_get_indexdef(i.indexrelid) AS definition
FROM pg_catalog.pg_index i
JOIN pg_catalog.pg_class ic ON ic.oid = i.indexrelid
JOIN pg_catalog.pg_class t  ON t.oid  = i.indrelid
JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
WHERE (NOT i.indisvalid OR NOT i.indisready)
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema';
