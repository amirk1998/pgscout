/*
================================================================================
 06_database_objects.sql
 Purpose   : Non-table objects and relationships.
             A  Views and materialized views (with definitions)
             B  Functions / procedures / aggregates
             C  Triggers (decoded timing, events, level, enabled state)
             D  Sequences (incl. owner column and % of range consumed)
             E  Constraints (PK, FK, UNIQUE, CHECK, EXCLUDE ...)
             F  Foreign keys / table relationships (+ "is the FK indexed?" check)
             G  Tables without a primary key
             H  Extensions (installed vs. available version)
             I  User-defined types (enum / domain / range)
             J  Row-level-security policies and event triggers
 Connect to: The database you want to inspect.
 Version   : PostgreSQL 12+ (tested on 16). Sequences need 10+, prokind needs 11+.
             PG18: not-null constraints appear in pg_constraint (contype 'n'); handled in E.
 Privileges: Any role for everything below. Exceptions:
             * D last_value is NULL when you lack USAGE/SELECT on the sequence.
             * pg_get_viewdef/pg_get_functiondef work for all roles.
 Cost      : Cheap (catalog only).
 Accuracy  : Exact metadata. "last refresh time" of a matview is NOT stored by
             PostgreSQL, so it cannot be reported.
 pgAdmin / DBeaver: run each query separately.
================================================================================
*/

-- -----------------------------------------------------------------------------
-- Query A - Views and materialized views
-- -----------------------------------------------------------------------------
-- relispopulated = false means a matview created WITH NO DATA (or truncated):
-- it cannot be queried until REFRESH MATERIALIZED VIEW is run.
SELECT
    n.nspname                                   AS schema_name,
    c.relname                                   AS view_name,
    CASE c.relkind WHEN 'v' THEN 'view' ELSE 'materialized view' END AS view_type,
    pg_catalog.pg_get_userbyid(c.relowner)      AS owner,
    CASE WHEN c.relkind = 'm' THEN c.relispopulated END AS matview_is_populated,
    CASE WHEN c.relkind = 'm' THEN pg_catalog.pg_size_pretty(pg_catalog.pg_total_relation_size(c.oid)) END AS matview_size,
    (SELECT count(*) FROM pg_catalog.pg_attribute a
      WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped) AS column_count,
    c.reloptions                                AS options,    -- e.g. security_barrier, security_invoker (PG15+)
    pg_catalog.pg_get_viewdef(c.oid, true)      AS definition
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('v','m')
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname;

-- -----------------------------------------------------------------------------
-- Query B - Functions, procedures, aggregates
-- -----------------------------------------------------------------------------
-- Extension-provided routines (e.g. from pg_trgm) are hidden by default; remove
-- the "e.extname IS NULL" line to see them. "calls" comes from
-- pg_stat_user_functions and is NULL unless track_functions is 'pl' or 'all'.
-- To read a body:  SELECT pg_get_functiondef('schema.name(argtypes)'::regprocedure);
SELECT
    n.nspname                                   AS schema_name,
    p.proname                                   AS routine_name,
    CASE p.prokind WHEN 'f' THEN 'function' WHEN 'p' THEN 'procedure'
                   WHEN 'a' THEN 'aggregate' WHEN 'w' THEN 'window' END AS routine_type,
    pg_catalog.pg_get_function_identity_arguments(p.oid) AS arguments,
    pg_catalog.pg_get_function_result(p.oid)    AS returns,          -- NULL for procedures/aggregates
    l.lanname                                   AS language,
    CASE p.provolatile WHEN 'i' THEN 'IMMUTABLE' WHEN 's' THEN 'STABLE' WHEN 'v' THEN 'VOLATILE' END AS volatility,
    p.prosecdef                                 AS security_definer,  -- runs with the OWNER's privileges: review carefully
    p.proisstrict                               AS strict_returns_null_on_null,
    CASE p.proparallel WHEN 's' THEN 'safe' WHEN 'r' THEN 'restricted' WHEN 'u' THEN 'unsafe' END AS parallel,
    pg_catalog.pg_get_userbyid(p.proowner)      AS owner,
    e.extname                                   AS extension,
    fs.calls                                    AS calls_since_stats_reset,
    pg_catalog.obj_description(p.oid, 'pg_proc') AS comment
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
JOIN pg_catalog.pg_language l ON l.oid = p.prolang
LEFT JOIN pg_catalog.pg_depend d
       ON d.classid = 'pg_catalog.pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
LEFT JOIN pg_catalog.pg_extension e ON e.oid = d.refobjid
LEFT JOIN pg_catalog.pg_stat_user_functions fs ON fs.funcid = p.oid
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
  AND e.extname IS NULL
ORDER BY n.nspname, p.proname, arguments;

-- -----------------------------------------------------------------------------
-- Query C - Triggers
-- -----------------------------------------------------------------------------
-- pg_trigger.tgtype is a bit mask:
--   1 = ROW level, 2 = BEFORE, 4 = INSERT, 8 = DELETE, 16 = UPDATE, 32 = TRUNCATE, 64 = INSTEAD OF
-- (no BEFORE/INSTEAD bit => AFTER). tgisinternal hides triggers PostgreSQL creates
-- itself to implement foreign keys. tgenabled: O=origin(enabled), D=disabled,
-- R=replica only, A=always.
SELECT
    n.nspname                                   AS schema_name,
    c.relname                                   AS table_name,
    t.tgname                                    AS trigger_name,
    CASE WHEN (t.tgtype & 64) <> 0 THEN 'INSTEAD OF'
         WHEN (t.tgtype & 2)  <> 0 THEN 'BEFORE' ELSE 'AFTER' END AS timing,
    concat_ws(' OR ',
        CASE WHEN (t.tgtype & 4)  <> 0 THEN 'INSERT'   END,
        CASE WHEN (t.tgtype & 8)  <> 0 THEN 'DELETE'   END,
        CASE WHEN (t.tgtype & 16) <> 0 THEN 'UPDATE'   END,
        CASE WHEN (t.tgtype & 32) <> 0 THEN 'TRUNCATE' END)    AS events,
    CASE WHEN (t.tgtype & 1) <> 0 THEN 'ROW' ELSE 'STATEMENT' END AS level,
    CASE t.tgenabled WHEN 'O' THEN 'enabled' WHEN 'D' THEN 'DISABLED'
                     WHEN 'R' THEN 'replica only' WHEN 'A' THEN 'always' END AS state,
    pn.nspname || '.' || p.proname              AS trigger_function,
    t.tgconstraint <> 0                         AS is_constraint_trigger,
    pg_catalog.pg_get_triggerdef(t.oid, true)   AS definition
FROM pg_catalog.pg_trigger t
JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
WHERE NOT t.tgisinternal
  AND NOT c.relispartition        -- partitions clone the parent's triggers; skip the copies
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname, t.tgname;

-- -----------------------------------------------------------------------------
-- Query D - Sequences
-- -----------------------------------------------------------------------------
-- pg_sequences is a convenience view over pg_sequence + pg_class (PG10+).
-- "owned_by_column" comes from pg_depend: serial/bigserial use dependency type
-- 'a' (auto), IDENTITY columns use 'i' (internal).
-- pct_of_range_used guards against exhaustion (e.g. a 32-bit serial at 2.1 billion).
-- Only meaningful for ascending sequences; descending ones return NULL.
SELECT
    s.schemaname                                AS schema_name,
    s.sequencename                              AS sequence_name,
    s.data_type::text                           AS data_type,
    s.start_value, s.min_value, s.max_value, s.increment_by, s.cycle, s.cache_size,
    s.last_value,
    CASE WHEN s.increment_by > 0 AND s.last_value IS NOT NULL
         THEN round(100.0 * (s.last_value::numeric - s.min_value::numeric)
                          / nullif(s.max_value::numeric - s.min_value::numeric, 0), 4) END AS pct_of_range_used,
    own.owned_by_column,
    s.sequenceowner                             AS owner
FROM pg_catalog.pg_sequences s
-- We resolve the sequence's pg_class row by (schema name, sequence name) with plain joins.
-- The shortcut to_regclass('schema.seq') would raise "permission denied for schema" when the
-- current role lacks USAGE on that schema, aborting the whole query.
JOIN pg_catalog.pg_namespace sn ON sn.nspname = s.schemaname
JOIN pg_catalog.pg_class sc ON sc.relnamespace = sn.oid AND sc.relname = s.sequencename AND sc.relkind = 'S'
LEFT JOIN LATERAL (
    SELECT format('%s.%s.%s', tn.nspname, tc.relname, a.attname) AS owned_by_column
    FROM pg_catalog.pg_depend d
    JOIN pg_catalog.pg_class tc ON tc.oid = d.refobjid
    JOIN pg_catalog.pg_namespace tn ON tn.oid = tc.relnamespace
    JOIN pg_catalog.pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
    WHERE d.classid = 'pg_catalog.pg_class'::regclass
      AND d.refclassid = 'pg_catalog.pg_class'::regclass
      AND d.objid = sc.oid
      AND d.deptype IN ('a','i')
    LIMIT 1
) own ON true
WHERE s.schemaname !~ '^pg_' AND s.schemaname <> 'information_schema'
ORDER BY pct_of_range_used DESC NULLS LAST, s.schemaname, s.sequencename;

-- -----------------------------------------------------------------------------
-- Query E - All table constraints
-- -----------------------------------------------------------------------------
-- contype: p=primary key, f=foreign key, u=unique, c=check, x=exclusion,
--          n=not-null (PostgreSQL 18+ only), t=constraint trigger.
-- conparentid <> 0 marks copies inherited by partitions; we keep only the originals.
-- convalidated = false means NOT VALID: enforced for new rows, but old rows
-- were never checked.
SELECT
    n.nspname                                   AS schema_name,
    c.relname                                   AS table_name,
    k.conname                                   AS constraint_name,
    CASE k.contype WHEN 'p' THEN 'PRIMARY KEY' WHEN 'f' THEN 'FOREIGN KEY' WHEN 'u' THEN 'UNIQUE'
                   WHEN 'c' THEN 'CHECK' WHEN 'x' THEN 'EXCLUDE' WHEN 'n' THEN 'NOT NULL'
                   WHEN 't' THEN 'CONSTRAINT TRIGGER' END AS constraint_type,
    pg_catalog.pg_get_constraintdef(k.oid, true) AS definition,
    k.condeferrable                             AS deferrable,
    k.condeferred                               AS initially_deferred,
    k.convalidated                              AS validated
FROM pg_catalog.pg_constraint k
JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE k.conparentid = 0
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname, k.contype, k.conname;

-- -----------------------------------------------------------------------------
-- Query F - Foreign keys / relationships
-- -----------------------------------------------------------------------------
-- unnest(conkey) WITH ORDINALITY keeps the column order of composite keys.
-- has_supporting_index: is there a plain (non-partial) valid index on the child
-- whose LEADING columns are exactly the FK columns? Without one, every DELETE or
-- key UPDATE on the parent forces a sequential scan of the child table, and joins
-- on the FK can't use an index. We slice the first N entries of indkey
-- (string_to_array makes a normal 1-based array; int2vector is 0-based).
SELECT
    cn.nspname || '.' || child.relname          AS child_table,
    (SELECT string_agg(a.attname, ', ' ORDER BY u.ord)
       FROM unnest(k.conkey) WITH ORDINALITY AS u(attnum, ord)
       JOIN pg_catalog.pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = u.attnum) AS child_columns,
    pn.nspname || '.' || parent.relname         AS parent_table,
    (SELECT string_agg(a.attname, ', ' ORDER BY u.ord)
       FROM unnest(k.confkey) WITH ORDINALITY AS u(attnum, ord)
       JOIN pg_catalog.pg_attribute a ON a.attrelid = k.confrelid AND a.attnum = u.attnum) AS parent_columns,
    k.conname                                   AS constraint_name,
    CASE k.confdeltype WHEN 'a' THEN 'NO ACTION' WHEN 'r' THEN 'RESTRICT' WHEN 'c' THEN 'CASCADE'
                       WHEN 'n' THEN 'SET NULL' WHEN 'd' THEN 'SET DEFAULT' END AS on_delete,
    CASE k.confupdtype WHEN 'a' THEN 'NO ACTION' WHEN 'r' THEN 'RESTRICT' WHEN 'c' THEN 'CASCADE'
                       WHEN 'n' THEN 'SET NULL' WHEN 'd' THEN 'SET DEFAULT' END AS on_update,
    CASE k.confmatchtype WHEN 'f' THEN 'FULL' WHEN 's' THEN 'SIMPLE' WHEN 'p' THEN 'PARTIAL' END AS match_type,
    k.convalidated                              AS validated,
    EXISTS (
        SELECT 1 FROM pg_catalog.pg_index i
        WHERE i.indrelid = k.conrelid AND i.indisvalid AND i.indpred IS NULL
          AND (string_to_array(i.indkey::text, ' ')::int2[])[1 : cardinality(k.conkey)] @> k.conkey
          AND (string_to_array(i.indkey::text, ' ')::int2[])[1 : cardinality(k.conkey)] <@ k.conkey
    )                                           AS has_supporting_index
FROM pg_catalog.pg_constraint k
JOIN pg_catalog.pg_class child  ON child.oid  = k.conrelid
JOIN pg_catalog.pg_namespace cn ON cn.oid = child.relnamespace
JOIN pg_catalog.pg_class parent ON parent.oid = k.confrelid
JOIN pg_catalog.pg_namespace pn ON pn.oid = parent.relnamespace
WHERE k.contype = 'f' AND k.conparentid = 0
  AND cn.nspname !~ '^pg_' AND cn.nspname <> 'information_schema'
ORDER BY has_supporting_index, child_table, k.conname;

-- -----------------------------------------------------------------------------
-- Query G - Tables without a primary key
-- -----------------------------------------------------------------------------
-- No PK blocks logical replication of UPDATE/DELETE (without REPLICA IDENTITY
-- FULL), allows duplicate rows, and makes many ORMs/tools misbehave.
SELECT n.nspname AS schema_name, c.relname AS table_name,
       greatest(c.reltuples, 0)::bigint AS est_rows,
       EXISTS (SELECT 1 FROM pg_catalog.pg_index i WHERE i.indrelid = c.oid AND i.indisunique) AS has_some_unique_index
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r','p') AND NOT c.relispartition
  AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint k WHERE k.conrelid = c.oid AND k.contype = 'p')
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname;

-- -----------------------------------------------------------------------------
-- Query H - Extensions
-- -----------------------------------------------------------------------------
-- pg_available_extensions lists what the SERVER has on disk (contrib packages),
-- so update_available = true means a newer extension script is installed on the
-- server than the one used in this database (fix: ALTER EXTENSION ... UPDATE).
SELECT
    e.extname                                   AS extension,
    e.extversion                                AS installed_version,
    ae.default_version                          AS server_default_version,
    (ae.default_version IS NOT NULL AND ae.default_version <> e.extversion) AS update_available,
    n.nspname                                   AS installed_in_schema,
    pg_catalog.pg_get_userbyid(e.extowner)      AS owner,
    e.extrelocatable                            AS relocatable,
    ae.comment                                  AS description
FROM pg_catalog.pg_extension e
JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
LEFT JOIN pg_catalog.pg_available_extensions ae ON ae.name = e.extname
ORDER BY e.extname;

-- -----------------------------------------------------------------------------
-- Query I - User-defined types (enum / domain / range)
-- -----------------------------------------------------------------------------
SELECT
    n.nspname                                   AS schema_name,
    t.typname                                   AS type_name,
    CASE t.typtype WHEN 'e' THEN 'enum' WHEN 'd' THEN 'domain'
                   WHEN 'r' THEN 'range' WHEN 'm' THEN 'multirange' END AS kind,
    CASE t.typtype
        WHEN 'e' THEN (SELECT string_agg(en.enumlabel, ', ' ORDER BY en.enumsortorder)
                         FROM pg_catalog.pg_enum en WHERE en.enumtypid = t.oid)
        WHEN 'd' THEN pg_catalog.format_type(t.typbasetype, t.typtypmod)
                      || CASE WHEN t.typnotnull THEN ' NOT NULL' ELSE '' END
                      || coalesce((SELECT ' ' || string_agg(pg_catalog.pg_get_constraintdef(k.oid, true), ' ')
                                     FROM pg_catalog.pg_constraint k WHERE k.contypid = t.oid), '')
        WHEN 'r' THEN (SELECT pg_catalog.format_type(r.rngsubtype, NULL)
                         FROM pg_catalog.pg_range r WHERE r.rngtypid = t.oid)
    END                                         AS definition,
    pg_catalog.pg_get_userbyid(t.typowner)      AS owner
FROM pg_catalog.pg_type t
JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
WHERE t.typtype IN ('e','d','r','m')
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, t.typname;

-- -----------------------------------------------------------------------------
-- Query J - Row-level security policies and event triggers
-- -----------------------------------------------------------------------------
-- pg_policies is a ready-made view over pg_policy. A table with RLS ENABLED but
-- no policies denies all rows to non-owners (default deny).
SELECT 'RLS policy' AS object_type, schemaname AS schema_name, tablename AS table_name,
       policyname AS object_name,
       cmd || ' for roles ' || array_to_string(roles, ',') AS detail,
       coalesce('USING ' || qual, '') || coalesce(' WITH CHECK ' || with_check, '') AS definition
FROM pg_catalog.pg_policies
WHERE schemaname !~ '^pg_' AND schemaname <> 'information_schema'
UNION ALL
SELECT 'event trigger', NULL, NULL, evtname,
       'on ' || evtevent || ' (' || CASE evtenabled WHEN 'O' THEN 'enabled' WHEN 'D' THEN 'DISABLED' ELSE evtenabled::text END || ')',
       evtfoid::regproc::text
FROM pg_catalog.pg_event_trigger
ORDER BY 1, 2, 3, 4;
