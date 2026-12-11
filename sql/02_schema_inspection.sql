/*
================================================================================
 02_schema_inspection.sql
 Purpose   : (A) Per-schema summary: owner, object counts by type, total size.
             (B) Inventory of every object in every user schema with its type.
 Connect to: The database you want to inspect.
 Version   : PostgreSQL 12+ (tested on 16). Multirange types need 14+ (silently absent before).
 Privileges: Any role. Sizes do not require SELECT on the tables.
 Cost      : Cheap. Size functions stat the data files only (no table scans).
             pg_total_relation_size() takes a brief ACCESS SHARE lock on each
             table, so it can wait behind a long-running DDL (ACCESS EXCLUSIVE).
 Accuracy  : Counts and sizes are exact (not estimates).
 pgAdmin / DBeaver: run each query separately (select the text, then execute).
================================================================================
*/

-- -----------------------------------------------------------------------------
-- Query A - Schema summary
-- -----------------------------------------------------------------------------
-- Design notes:
--  * We start from pg_namespace and LEFT JOIN pg_class so that EMPTY schemas
--    still appear (an INNER JOIN would hide them).
--  * Indexes are NOT added into the size: pg_total_relation_size(table) already
--    includes its indexes and TOAST, so summing it over tables + matviews gives
--    the real footprint without double counting. Partitions are ordinary
--    relkind 'r' relations, so they are counted exactly once as well; the
--    partitioned parent (relkind 'p') has no storage and is excluded from the sum.
SELECT
    n.nspname                                             AS schema_name,
    pg_catalog.pg_get_userbyid(n.nspowner)                AS owner,
    count(*) FILTER (WHERE c.relkind IN ('r','p'))        AS tables,
    count(*) FILTER (WHERE c.relkind = 'p')               AS partitioned_tables,
    count(*) FILTER (WHERE c.relispartition AND c.relkind IN ('r','p')) AS partitions,  -- partition INDEXES also have relispartition, hence the relkind filter
    count(*) FILTER (WHERE c.relkind = 'v')               AS views,
    count(*) FILTER (WHERE c.relkind = 'm')               AS matviews,
    count(*) FILTER (WHERE c.relkind = 'f')               AS foreign_tables,
    count(*) FILTER (WHERE c.relkind IN ('i','I'))        AS indexes,
    count(*) FILTER (WHERE c.relkind = 'S')               AS sequences,
    -- Routines are in pg_proc, not pg_class, so they come from a pre-aggregated subquery.
    coalesce(max(f.routines), 0)                          AS routines,
    coalesce(max(f.routines_in_extensions), 0)            AS routines_from_extensions,
    pg_catalog.pg_size_pretty(
        coalesce(sum(pg_catalog.pg_total_relation_size(c.oid))
                 FILTER (WHERE c.relkind IN ('r','m')), 0)) AS total_size,
    coalesce(sum(pg_catalog.pg_total_relation_size(c.oid))
             FILTER (WHERE c.relkind IN ('r','m')), 0)      AS total_bytes,
    pg_catalog.obj_description(n.oid, 'pg_namespace')     AS comment
FROM pg_catalog.pg_namespace AS n
LEFT JOIN pg_catalog.pg_class AS c ON c.relnamespace = n.oid
LEFT JOIN (
    SELECT p.pronamespace,
           count(*)                                           AS routines,
           count(*) FILTER (WHERE EXISTS (
               SELECT 1 FROM pg_catalog.pg_depend d
               WHERE d.classid = 'pg_catalog.pg_proc'::regclass
                 AND d.objid = p.oid AND d.deptype = 'e'))    AS routines_in_extensions
    FROM pg_catalog.pg_proc p
    GROUP BY p.pronamespace
) AS f ON f.pronamespace = n.oid
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
GROUP BY n.oid, n.nspname, n.nspowner
ORDER BY total_bytes DESC, n.nspname;

-- -----------------------------------------------------------------------------
-- Query B - Object inventory (what lives in each schema, and of which type)
-- -----------------------------------------------------------------------------
-- Indexes and TOAST tables are deliberately left out (script 05 covers indexes,
-- and TOAST is an internal detail); add 'i','I' to the relkind list to include them.
-- relkind codes: r=table p=partitioned table v=view m=matview S=sequence
--                f=foreign table c=composite type
SELECT schema_name, object_type, object_name, detail
FROM (
    SELECT n.nspname AS schema_name,
           CASE c.relkind
               WHEN 'r' THEN CASE WHEN c.relispartition THEN 'partition' ELSE 'table' END
               WHEN 'p' THEN 'partitioned table'
               WHEN 'v' THEN 'view'
               WHEN 'm' THEN 'materialized view'
               WHEN 'S' THEN 'sequence'
               WHEN 'f' THEN 'foreign table'
               WHEN 'c' THEN 'composite type'
           END AS object_type,
           c.relname::text AS object_name,
           CASE WHEN c.relpersistence = 'u' THEN 'UNLOGGED'
                WHEN c.relpersistence = 't' THEN 'TEMPORARY' END AS detail
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r','p','v','m','S','f','c')
    UNION ALL
    -- Routines: kind decoded from prokind (PostgreSQL 11+).
    SELECT n.nspname,
           CASE p.prokind WHEN 'f' THEN 'function' WHEN 'p' THEN 'procedure'
                          WHEN 'a' THEN 'aggregate' WHEN 'w' THEN 'window function' END,
           p.proname::text,
           '(' || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')'
    FROM pg_catalog.pg_proc p
    JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
    WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d          -- hide extension-owned routines
                      WHERE d.classid = 'pg_catalog.pg_proc'::regclass
                        AND d.objid = p.oid AND d.deptype = 'e')
    UNION ALL
    -- Standalone user-defined types. Composite types are already listed via pg_class above;
    -- array types and table row types are implementation details and are skipped.
    SELECT n.nspname,
           CASE t.typtype WHEN 'e' THEN 'enum type' WHEN 'd' THEN 'domain'
                          WHEN 'r' THEN 'range type' WHEN 'm' THEN 'multirange type' END,
           t.typname::text,
           CASE WHEN t.typtype = 'd' THEN 'based on ' || pg_catalog.format_type(t.typbasetype, t.typtypmod) END
    FROM pg_catalog.pg_type t
    JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
    WHERE t.typtype IN ('e','d','r','m')
) AS inv
WHERE schema_name !~ '^pg_' AND schema_name <> 'information_schema'
ORDER BY schema_name, object_type, object_name;
