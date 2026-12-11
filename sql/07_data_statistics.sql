/*
================================================================================
 07_data_statistics.sql          (ESTIMATED statistics - safe on huge databases)
 Purpose   : (A) Table volume / usage classification: empty, never analyzed,
                 never read, etc.
             (B) Column statistics from the planner (NULL %, distinct values,
                 average width, correlation, most common values).
 Connect to: The database you want to inspect.
 Version   : PostgreSQL 12+ (tested on 16).
 Privileges: * (A) any role.
             * (B) pg_stats only shows columns you may SELECT, and hides tables with
               ROW LEVEL SECURITY active for you (unless you own them / bypass RLS).
               With a low-privilege role it can look "empty": a visibility limit,
               not a bug. Superuser or pg_read_all_stats-like access shows everything.
 Cost      : Cheap. Reads precomputed statistics. NO table scans.
 Accuracy  : ESTIMATES. They come from ANALYZE, which samples about
             300 x default_statistics_target rows (30,000 by default). Therefore:
               - null_frac / n_distinct can be off, especially n_distinct on
                 big, skewed tables;
               - tables never analyzed have NO column statistics at all;
               - numbers can be stale after bulk loads or mass deletes.
             For EXACT values use 08_exact_counts.sql (this one scans tables).
 pgAdmin / DBeaver: run each query separately.
================================================================================
*/

-- -----------------------------------------------------------------------------
-- Query A - Table volume and usage classification
-- -----------------------------------------------------------------------------
-- usage_status logic (first matching rule wins):
--   never analyzed      -> estimates are unreliable: run ANALYZE and re-check
--   empty (estimate)    -> live-tuple estimate is 0 (could be just truncated or unused)
--   never read          -> has data but zero seq/index scans since stats reset
--   active              -> everything else
-- seq_scan/idx_scan are counters since stats reset; "never read" is only evidence.
-- Partitioned parents are excluded because their data lives in the partitions.
SELECT
    n.nspname                                   AS schema_name,
    c.relname                                   AS table_name,
    greatest(c.reltuples, 0)::bigint            AS est_rows_reltuples,
    s.n_live_tup                                AS est_live_rows,
    pg_catalog.pg_size_pretty(pg_catalog.pg_total_relation_size(c.oid)) AS total_size,
    coalesce(s.seq_scan, 0)                     AS seq_scans,
    coalesce(s.idx_scan, 0)                     AS idx_scans,
    s.n_tup_ins + s.n_tup_upd + s.n_tup_del     AS total_writes_since_reset,
    greatest(s.last_analyze, s.last_autoanalyze) AS last_analyzed,
    CASE
        WHEN s.last_analyze IS NULL AND s.last_autoanalyze IS NULL THEN 'never analyzed - estimates unreliable'
        WHEN coalesce(s.n_live_tup, 0) = 0                         THEN 'empty (estimate)'
        WHEN coalesce(s.seq_scan, 0) + coalesce(s.idx_scan, 0) = 0 THEN 'has data, never read since stats reset'
        ELSE 'active'
    END                                         AS usage_status,
    (SELECT sd.stats_reset FROM pg_catalog.pg_stat_database sd
      WHERE sd.datname = pg_catalog.current_database()) AS stats_reset_at
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_catalog.pg_stat_all_tables s ON s.relid = c.oid
WHERE c.relkind = 'r'
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY usage_status, pg_catalog.pg_total_relation_size(c.oid) DESC;

-- -----------------------------------------------------------------------------
-- Query B - Column statistics from pg_stats
-- -----------------------------------------------------------------------------
-- How to read the planner's columns:
--   null_frac  : fraction of NULLs (0..1)
--   n_distinct : if >= 0 it is an ABSOLUTE count of distinct values;
--                if  < 0 it is a RATIO of the row count (-1 = every row distinct,
--                -0.5 = each value appears about twice). We convert both to a
--                number of values in est_distinct_values.
--   avg_width  : average stored size in bytes of non-NULL values
--   correlation: -1..1, how well physical row order follows the column order
--                (near +-1 favours index range scans, near 0 means scattered)
-- "inherited" = true rows describe a partitioned/inheritance parent including its
-- children; false rows describe the table's own data only.
SELECT
    st.schemaname                               AS schema_name,
    st.tablename                                AS table_name,
    st.attname                                  AS column_name,
    st.inherited,
    round(100 * st.null_frac::numeric, 2)       AS null_pct,
    round(st.null_frac * greatest(c.reltuples, 0))::bigint AS est_null_rows,
    st.n_distinct                               AS n_distinct_raw,
    CASE WHEN st.n_distinct >= 0 THEN round(st.n_distinct)::bigint
         ELSE round(-st.n_distinct * greatest(c.reltuples, 0))::bigint END AS est_distinct_values,
    CASE WHEN st.n_distinct = -1 THEN 'unique-like' END AS uniqueness_hint,
    st.avg_width                                AS avg_width_bytes,
    round(st.correlation::numeric, 3)           AS physical_correlation,
    left(st.most_common_vals::text, 80)         AS most_common_values_preview,
    left(st.most_common_freqs::text, 60)        AS most_common_freqs_preview
FROM pg_catalog.pg_stats st
JOIN pg_catalog.pg_namespace n ON n.nspname = st.schemaname
JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid AND c.relname = st.tablename
WHERE st.schemaname !~ '^pg_' AND st.schemaname <> 'information_schema'
ORDER BY st.schemaname, st.tablename, st.attname, st.inherited;

-- -----------------------------------------------------------------------------
-- Query C - Estimated data distribution: which tables hold the data?
-- -----------------------------------------------------------------------------
-- Share of each table in the database's total user data (heap+toast+indexes),
-- exact sizes (not estimates), partition leaves counted once.
WITH t AS (
    SELECT n.nspname, c.relname, pg_catalog.pg_total_relation_size(c.oid) AS bytes
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'r'                                  -- 'r' includes leaf partitions, excludes parents
      AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
)
SELECT nspname AS schema_name, relname AS table_name,
       pg_catalog.pg_size_pretty(bytes) AS total_size,
       round(100.0 * bytes / nullif(sum(bytes) OVER (), 0), 2) AS pct_of_user_data,
       round(100.0 * sum(bytes) OVER (ORDER BY bytes DESC, nspname, relname)
                   / nullif(sum(bytes) OVER (), 0), 2)         AS cumulative_pct
FROM t
ORDER BY bytes DESC, nspname, relname;
