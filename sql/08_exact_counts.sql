/*
================================================================================
 08_exact_counts.sql            (EXACT values - READS THE TABLES. Use with care.)
 Purpose   : (A) Exact row count for every user table.
             (B) Deep profile of ONE table: exact NULL count and exact number of
                 distinct values for every column.
 Connect to: The database you want to inspect.
 Version   : PostgreSQL 12+ (tested on 16).
 Privileges: SELECT on each table AND USAGE on its schema. Tables you cannot read
             are skipped (has_table_privilege / has_schema_privilege filters) instead of
             aborting the script - the output simply has fewer rows.
 Cost      : * (A) one full scan per table (count(*) is a sequential/index-only
               scan in PostgreSQL; there is no stored exact count). Time grows
               linearly with database size. Do NOT run on a busy production
               primary with multi-TB tables; prefer a replica or off-hours.
             * (B) one full scan PER COLUMN of the chosen table (count(DISTINCT)
               may also sort/hash and spill to disk). Pick the table deliberately.
 Safety    : Read-only. No objects are created. The trick used is
             query_to_xml(), which executes a generated SELECT and returns its
             one-row result as XML that we parse back into a number. It lets a
             PLAIN query run dynamic SQL without PL/pgSQL or CREATE FUNCTION.
             Optional: SET statement_timeout = '60s';  before running (A).
 Accuracy  : Exact as of the statement snapshot (MVCC); concurrent writers may
             change the numbers a moment later.
 pgAdmin / DBeaver: run each query separately.
================================================================================
*/

-- -----------------------------------------------------------------------------
-- Query A - Exact row count per table
-- -----------------------------------------------------------------------------
-- relkind 'r' = ordinary tables AND leaf partitions (partitioned parents are
-- excluded to avoid double counting: parent total = sum of its partitions).
-- format('%I.%I') quotes identifiers safely (handles uppercase, spaces, keywords).
-- The result column is compared with the planner estimate so you can see how far
-- off reltuples is (stale statistics show up as a large difference).
SELECT
    n.nspname                                   AS schema_name,
    c.relname                                   AS table_name,
    cnt.exact_rows,
    greatest(c.reltuples, 0)::bigint            AS estimated_rows,
    cnt.exact_rows - greatest(c.reltuples, 0)::bigint AS estimate_error,
    pg_catalog.pg_size_pretty(pg_catalog.pg_total_relation_size(c.oid)) AS total_size
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN LATERAL (
    SELECT (xpath('/row/c/text()',
                  query_to_xml(format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname),
                               false, true, '')))[1]::text::bigint AS exact_rows
) AS cnt
WHERE c.relkind = 'r'
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
  AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
  AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')   -- SELECT alone is useless without USAGE on the schema
ORDER BY cnt.exact_rows DESC, n.nspname, c.relname;

-- -----------------------------------------------------------------------------
-- Query B - Exact per-column profile of ONE table
-- -----------------------------------------------------------------------------
-- HOW TO CHOOSE THE TABLE: set both values in the "params" CTE below.
-- If both are NULL the query profiles the largest table under 100 MB, so that
-- running it with no edits can never trigger a huge scan.
--
-- distinct_values is skipped (NULL) for types that have no equality operator
-- (json, xml, point, ...), because count(DISTINCT x) would raise an error.
-- Domains are looked through to their base type. Arrays need a comparable element
-- type (json[] is skipped); composite (row) types are skipped conservatively.
WITH params AS (
    SELECT NULL::text AS schema_name,      -- e.g. 'shop'
           NULL::text AS table_name        -- e.g. 'customers'
),
target AS (
    SELECT c.oid AS relid, n.nspname, c.relname
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN params p
    WHERE c.relkind IN ('r','p')
      AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
      AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
      AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
      AND CASE WHEN p.table_name IS NOT NULL
               THEN c.relname = p.table_name AND n.nspname = coalesce(p.schema_name, n.nspname)
               ELSE c.relkind = 'r' AND pg_catalog.pg_total_relation_size(c.oid) < 100 * 1024 * 1024 END
    ORDER BY pg_catalog.pg_total_relation_size(c.oid) DESC
    LIMIT 1
),
eq_types AS (
    -- Every scalar type that supports "=": either natively, or because it is binary-coercible
    -- AND implicitly castable (castmethod 'b', castcontext 'i') to a type that does. The latter
    -- is how varchar borrows text's equality. The implicit-only rule matters: xml -> text is
    -- binary-coercible but ASSIGNMENT-only, and xml has no equality operator.
    SELECT o.oprleft AS type_oid
    FROM pg_catalog.pg_operator o
    WHERE o.oprname = '=' AND o.oprleft = o.oprright
    UNION
    SELECT ca.castsource
    FROM pg_catalog.pg_cast ca
    JOIN pg_catalog.pg_operator o
      ON o.oprname = '=' AND o.oprleft = o.oprright AND o.oprleft = ca.casttarget
    WHERE ca.castmethod = 'b' AND ca.castcontext = 'i'
),
cols AS (
    SELECT tg.nspname, tg.relname, a.attnum, a.attname,
           pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
           CASE
               WHEN bt.typtype IN ('e', 'r', 'm') THEN true     -- enum / range / multirange: always comparable
               WHEN bt.typtype = 'c'              THEN false    -- composite: members may lack "=", skipped to be safe
               WHEN bt.typcategory = 'A'                        -- array: its ELEMENT type must be comparable
                    THEN (et.typtype IN ('e', 'r', 'm') OR et.oid IN (SELECT type_oid FROM eq_types))
               ELSE bt.oid IN (SELECT type_oid FROM eq_types)
           END AS has_equality
    FROM target tg
    JOIN pg_catalog.pg_attribute a ON a.attrelid = tg.relid AND a.attnum > 0 AND NOT a.attisdropped
    JOIN pg_catalog.pg_type t  ON t.oid  = a.atttypid
    JOIN pg_catalog.pg_type bt ON bt.oid = coalesce(nullif(t.typbasetype, 0), t.oid)   -- look through domains
    LEFT JOIN pg_catalog.pg_type et ON et.oid = bt.typelem AND bt.typcategory = 'A'
)
SELECT
    c.nspname AS schema_name, c.relname AS table_name, c.attname AS column_name, c.data_type,
    r.total_rows,
    r.null_rows,
    round(100.0 * r.null_rows / nullif(r.total_rows, 0), 2) AS null_pct,
    r.distinct_values,
    round(100.0 * r.distinct_values / nullif(r.total_rows - r.null_rows, 0), 2) AS distinct_pct_of_non_null
FROM cols c
CROSS JOIN LATERAL (
    -- ONE generated query per column returning three numbers in a single scan.
    SELECT
        (xpath('/row/total/text()', x))[1]::text::bigint                      AS total_rows,
        (xpath('/row/nulls/text()', x))[1]::text::bigint                      AS null_rows,
        NULLIF((xpath('/row/dist/text()', x))[1]::text, '')::bigint           AS distinct_values
    FROM (
        SELECT query_to_xml(
            format('SELECT count(*) AS total, count(*) - count(%1$I) AS nulls, %2$s AS dist FROM %3$I.%4$I',
                   c.attname,
                   CASE WHEN c.has_equality THEN format('count(DISTINCT %I)', c.attname) ELSE 'NULL::bigint' END,
                   c.nspname, c.relname),
            false, true, '') AS x
    ) q
) AS r
ORDER BY c.attnum;
