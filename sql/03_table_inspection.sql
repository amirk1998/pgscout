/*
================================================================================
 03_table_inspection.sql
 Purpose   : (A) One row per table: size, row estimates, index/column counts,
                 DML counters, vacuum/analyze history, partitioning info.
             (B) Partition hierarchy with bounds, sizes and row estimates.
 Connect to: The database you want to inspect.
 Version   : PostgreSQL 12+ (pg_partition_tree needs 12). Tested on 16.
 Privileges: Any role. No SELECT on the tables is required for sizes or stats.
 Cost      : Cheap. Reads catalogs + stats views + file sizes. NO table scans.
 Accuracy  : * Sizes ........ exact (file sizes at call time).
             * est_rows ..... ESTIMATE from pg_class.reltuples, refreshed only by
                              VACUUM / ANALYZE / autovacuum. -1 (PG14+) or 0 (older)
                              means "never analyzed".
             * live/dead .... ESTIMATES maintained by the stats collector.
             * n_tup_ins/upd/del are CUMULATIVE COUNTERS since stats_reset.
               PostgreSQL does NOT store "time of last INSERT/UPDATE/DELETE";
               only last vacuum/analyze timestamps exist. Counters are lost after
               a crash (stats are rebuilt) and are per-server (a replica has its own).
 pgAdmin / DBeaver: run each query separately.
================================================================================
*/

-- -----------------------------------------------------------------------------
-- Query A - Table inspection
-- -----------------------------------------------------------------------------
-- Size functions explained (all return bytes):
--   pg_relation_size    : main data file ("heap") only
--   pg_table_size       : heap + TOAST + free-space map + visibility map (no indexes)
--   pg_indexes_size     : all indexes of the table
--   pg_total_relation_size = pg_table_size + pg_indexes_size
-- A partitioned PARENT has no storage (all functions return 0), so for parents
-- we add up the leaf partitions via pg_partition_tree().
SELECT
    n.nspname                                              AS schema_name,
    c.relname                                              AS table_name,
    CASE
        WHEN c.relkind = 'p' AND c.relispartition THEN 'sub-partitioned parent'
        WHEN c.relkind = 'p'                      THEN 'partitioned parent'
        WHEN c.relispartition                     THEN 'partition'
        ELSE 'regular'
    END                                                    AS table_kind,
    parent_cls.relname                                     AS parent_table,
    CASE c.relkind WHEN 'p' THEN pg_catalog.pg_get_partkeydef(c.oid) END AS partition_key,
    CASE c.relpersistence WHEN 'p' THEN 'permanent' WHEN 'u' THEN 'UNLOGGED' WHEN 't' THEN 'temporary' END AS persistence,
    pg_catalog.pg_get_userbyid(c.relowner)                 AS owner,
    coalesce(ts.spcname, '(db default)')                   AS tablespace,
    -- ---- volume estimates
    greatest(c.reltuples, 0)::bigint                       AS est_rows_reltuples,
    -- Partitioned parents hold no tuples themselves, so live/dead stats are meaningless (NULL).
    CASE WHEN c.relkind = 'r' THEN s.n_live_tup END        AS est_live_rows_stats,
    CASE WHEN c.relkind = 'r' THEN s.n_dead_tup END        AS est_dead_rows,
    CASE WHEN c.relkind = 'r'
         THEN round(100.0 * s.n_dead_tup / nullif(s.n_live_tup + s.n_dead_tup, 0), 1) END AS dead_pct,
    -- ---- sizes
    pg_catalog.pg_size_pretty(pg_catalog.pg_relation_size(c.oid))      AS heap_size,
    pg_catalog.pg_size_pretty(pg_catalog.pg_table_size(c.oid)
                              - pg_catalog.pg_relation_size(c.oid))    AS toast_fsm_vm_size,
    pg_catalog.pg_size_pretty(pg_catalog.pg_indexes_size(c.oid))       AS indexes_size,
    pg_catalog.pg_size_pretty(sz.total_bytes)                          AS total_size,
    sz.total_bytes                                                     AS total_bytes,
    -- ---- structure
    (SELECT count(*) FROM pg_catalog.pg_attribute a
      WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped)         AS column_count,
    (SELECT count(*) FROM pg_catalog.pg_index i WHERE i.indrelid = c.oid)       AS index_count,
    EXISTS (SELECT 1 FROM pg_catalog.pg_constraint k
            WHERE k.conrelid = c.oid AND k.contype = 'p')                       AS has_primary_key,
    (SELECT count(*) FROM pg_catalog.pg_constraint k
      WHERE k.conrelid = c.oid AND k.contype = 'f' AND k.conparentid = 0)       AS fk_out,
    (SELECT count(*) FROM pg_catalog.pg_constraint k
      WHERE k.confrelid = c.oid AND k.contype = 'f' AND k.conparentid = 0)      AS fk_in,
    (SELECT count(*) FROM pg_catalog.pg_trigger t
      WHERE t.tgrelid = c.oid AND NOT t.tgisinternal)                           AS user_triggers,
    c.relrowsecurity                                                            AS rls_enabled,
    c.reloptions                                                                AS storage_options,
    -- ---- activity counters (cumulative since stats reset)
    s.n_tup_ins AS inserts, s.n_tup_upd AS updates, s.n_tup_del AS deletes, s.n_tup_hot_upd AS hot_updates,
    s.seq_scan, s.idx_scan,
    -- ---- maintenance history
    s.last_vacuum, s.last_autovacuum, s.last_analyze, s.last_autoanalyze,
    s.vacuum_count + s.autovacuum_count                                         AS total_vacuums,
    pg_catalog.obj_description(c.oid, 'pg_class')                               AS comment
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
LEFT JOIN pg_catalog.pg_tablespace AS ts ON ts.oid = c.reltablespace
LEFT JOIN pg_catalog.pg_stat_all_tables AS s ON s.relid = c.oid
LEFT JOIN pg_catalog.pg_inherits AS inh ON inh.inhrelid = c.oid AND c.relispartition
LEFT JOIN pg_catalog.pg_class AS parent_cls ON parent_cls.oid = inh.inhparent
CROSS JOIN LATERAL (
    -- Effective total size: real size for normal tables/partitions, sum of the
    -- leaf partitions for partitioned parents.
    SELECT CASE
             WHEN c.relkind = 'p'
             THEN coalesce((SELECT sum(pg_catalog.pg_total_relation_size(pt.relid))
                            FROM pg_catalog.pg_partition_tree(c.oid) pt WHERE pt.isleaf), 0)::bigint
             ELSE pg_catalog.pg_total_relation_size(c.oid)
           END AS total_bytes
) AS sz
WHERE c.relkind IN ('r','p')
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY sz.total_bytes DESC, n.nspname, c.relname;

-- -----------------------------------------------------------------------------
-- Query B - Partition hierarchy
-- -----------------------------------------------------------------------------
-- pg_partition_tree(root) returns the root (level 0) and every descendant.
-- We start only from ROOT parents (relkind 'p' that are not themselves partitions).
-- partition_bound is the textual FOR VALUES clause (pg_class.relpartbound).
SELECT
    rn.nspname || '.' || root.relname                         AS root_table,
    pg_catalog.pg_get_partkeydef(root.oid)                    AS root_partition_key,
    pt.level                                                  AS level,
    repeat('    ', pt.level) || pn.nspname || '.' || pc.relname AS partition_tree,
    CASE WHEN pt.level = 0 THEN 'root' WHEN pt.isleaf THEN 'leaf' ELSE 'sub-partitioned' END AS node_type,
    pg_catalog.pg_get_expr(pc.relpartbound, pc.oid)           AS partition_bound,
    greatest(pc.reltuples, 0)::bigint                         AS est_rows,
    CASE WHEN pt.isleaf
         THEN pg_catalog.pg_size_pretty(pg_catalog.pg_total_relation_size(pc.oid)) END AS total_size
FROM pg_catalog.pg_class AS root
JOIN pg_catalog.pg_namespace AS rn ON rn.oid = root.relnamespace
CROSS JOIN LATERAL pg_catalog.pg_partition_tree(root.oid) AS pt
JOIN pg_catalog.pg_class AS pc ON pc.oid = pt.relid
JOIN pg_catalog.pg_namespace AS pn ON pn.oid = pc.relnamespace
WHERE root.relkind = 'p' AND NOT root.relispartition
  AND rn.nspname !~ '^pg_' AND rn.nspname <> 'information_schema'
ORDER BY root_table, pt.level, partition_tree;
