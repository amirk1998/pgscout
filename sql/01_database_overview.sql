/*
================================================================================
 01_database_overview.sql
 Purpose   : One-page overview of the CURRENT database as a key/value report
             (section, metric, value). One result set => works in pgAdmin too.
 Connect to: The database you want to inspect (reads current_database()).
 Version   : PostgreSQL 12+ (tested on 16). Uses no version-specific columns.
 Privileges: Any role. Sizes need CONNECT (default). Objects you cannot access
             are still COUNTED because catalogs are readable by everyone.
 Cost      : Cheap (catalog reads only, no user-table scans).
 Accuracy  : Counts are exact. Counters in "Activity" are cumulative since
             stats_reset and are not a snapshot of "now".
 Scope     : "User" objects only = schemas that are not pg_* or information_schema.
================================================================================
*/
WITH db AS (
    -- Everything we need about the current database row, joined once.
    SELECT d.*, pg_catalog.pg_get_userbyid(d.datdba) AS owner_name, ts.spcname
    FROM pg_catalog.pg_database d
    JOIN pg_catalog.pg_tablespace ts ON ts.oid = d.dattablespace
    WHERE d.datname = pg_catalog.current_database()
),
user_ns AS (
    -- Definition of "user schema": excludes pg_catalog, pg_toast, pg_temp_N, information_schema.
    SELECT oid, nspname
    FROM pg_catalog.pg_namespace
    WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'
),
rel AS (
    SELECT c.oid, c.relkind, c.relispartition
    FROM pg_catalog.pg_class c
    JOIN user_ns n ON n.oid = c.relnamespace
),
stat AS (
    SELECT * FROM pg_catalog.pg_stat_database WHERE datname = pg_catalog.current_database()
)
SELECT section, metric, value
FROM (
    VALUES
    -- ---------------------------------------------------------- Identity
    (10, 'Identity', 'database',            (SELECT datname FROM db)),
    (11, 'Identity', 'owner',               (SELECT owner_name FROM db)),
    (12, 'Identity', 'connected as',        current_user::text),
    (13, 'Identity', 'is template',         (SELECT datistemplate::text FROM db)),
    (14, 'Identity', 'connection limit',    (SELECT datconnlimit::text FROM db)),
    -- ---------------------------------------------------------- Server
    (20, 'Server', 'version',               pg_catalog.version()),
    (21, 'Server', 'server_version_num',    pg_catalog.current_setting('server_version_num')),
    (22, 'Server', 'port',                  pg_catalog.current_setting('port')),
    (23, 'Server', 'started at',            pg_catalog.pg_postmaster_start_time()::text),
    (24, 'Server', 'uptime',                (pg_catalog.now() - pg_catalog.pg_postmaster_start_time())::text),
    (25, 'Server', 'is in recovery (replica)', pg_catalog.pg_is_in_recovery()::text),
    (26, 'Server', 'time zone',             pg_catalog.current_setting('TimeZone')),
    (27, 'Server', 'max_connections',       pg_catalog.current_setting('max_connections')),
    (28, 'Server', 'shared_buffers',        pg_catalog.current_setting('shared_buffers')),
    (29, 'Server', 'work_mem',              pg_catalog.current_setting('work_mem')),
    -- ---------------------------------------------------------- Storage / locale
    (30, 'Storage & locale', 'database size',      pg_catalog.pg_size_pretty(pg_catalog.pg_database_size(pg_catalog.current_database()))),
    (31, 'Storage & locale', 'encoding',           (SELECT pg_catalog.pg_encoding_to_char(encoding) FROM db)),
    (32, 'Storage & locale', 'collation (LC_COLLATE)', (SELECT datcollate FROM db)),
    (33, 'Storage & locale', 'ctype (LC_CTYPE)',   (SELECT datctype FROM db)),
    (34, 'Storage & locale', 'default tablespace', (SELECT spcname FROM db)),
    (35, 'Storage & locale', 'tablespaces in use by user relations',
        (SELECT coalesce(string_agg(DISTINCT coalesce(ts.spcname, '(database default)'), ', '), '(none)')
         FROM pg_catalog.pg_class c
         JOIN user_ns n ON n.oid = c.relnamespace
         LEFT JOIN pg_catalog.pg_tablespace ts ON ts.oid = c.reltablespace
         WHERE c.relkind IN ('r','p','m','i','I'))),
    -- ---------------------------------------------------------- Object counts
    (40, 'Objects', 'schemas (user)',            (SELECT count(*)::text FROM user_ns)),
    (41, 'Objects', 'tables (incl. partitions)', (SELECT count(*)::text FROM rel WHERE relkind IN ('r','p'))),
    (42, 'Objects', '  of which partitioned parents', (SELECT count(*)::text FROM rel WHERE relkind = 'p')),
    (43, 'Objects', '  of which partitions',     (SELECT count(*)::text FROM rel WHERE relispartition AND relkind IN ('r','p'))),
    (44, 'Objects', 'views',                     (SELECT count(*)::text FROM rel WHERE relkind = 'v')),
    (45, 'Objects', 'materialized views',        (SELECT count(*)::text FROM rel WHERE relkind = 'm')),
    (46, 'Objects', 'foreign tables',            (SELECT count(*)::text FROM rel WHERE relkind = 'f')),
    (47, 'Objects', 'indexes',                   (SELECT count(*)::text FROM rel WHERE relkind IN ('i','I'))),
    (48, 'Objects', 'sequences',                 (SELECT count(*)::text FROM rel WHERE relkind = 'S')),
    (49, 'Objects', 'functions',
        (SELECT count(*)::text FROM pg_catalog.pg_proc p JOIN user_ns n ON n.oid = p.pronamespace
         WHERE p.prokind = 'f'
           -- Exclude functions that belong to an extension (e.g. pg_trgm): they are not "ours".
           AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d
                           WHERE d.classid = 'pg_catalog.pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'))),
    (50, 'Objects', 'procedures',
        (SELECT count(*)::text FROM pg_catalog.pg_proc p JOIN user_ns n ON n.oid = p.pronamespace
         WHERE p.prokind = 'p')),
    (51, 'Objects', 'triggers (non-internal)',
        (SELECT count(*)::text FROM pg_catalog.pg_trigger t JOIN rel r ON r.oid = t.tgrelid
         WHERE NOT t.tgisinternal)),
    (52, 'Objects', 'constraints (table-level)',
        (SELECT count(*)::text FROM pg_catalog.pg_constraint k JOIN user_ns n ON n.oid = k.connamespace
         WHERE k.conrelid <> 0 AND k.conparentid = 0)),   -- conparentid = 0: skip copies inherited by partitions
    (53, 'Objects', 'user-defined types (enum/domain/range)',
        (SELECT count(*)::text FROM pg_catalog.pg_type t JOIN user_ns n ON n.oid = t.typnamespace
         WHERE t.typtype IN ('e','d','r','m'))),
    (54, 'Objects', 'extensions installed',      (SELECT count(*)::text FROM pg_catalog.pg_extension)),
    (55, 'Objects', 'event triggers',            (SELECT count(*)::text FROM pg_catalog.pg_event_trigger)),
    (56, 'Objects', 'RLS policies',              (SELECT count(*)::text FROM pg_catalog.pg_policy)),
    -- ---------------------------------------------------------- Activity (cumulative counters)
    (60, 'Activity', 'statistics reset at',      (SELECT coalesce(stats_reset::text, '(never reset)') FROM stat)),
    (61, 'Activity', 'current connections',      (SELECT numbackends::text FROM stat)),
    (62, 'Activity', 'commits',                  (SELECT xact_commit::text FROM stat)),
    (63, 'Activity', 'rollbacks',                (SELECT xact_rollback::text FROM stat)),
    (64, 'Activity', 'buffer cache hit ratio %',
        (SELECT round(100.0 * blks_hit / nullif(blks_hit + blks_read, 0), 2)::text FROM stat)),
    (65, 'Activity', 'deadlocks',                (SELECT deadlocks::text FROM stat)),
    (66, 'Activity', 'temp files / bytes',       (SELECT temp_files::text || ' / ' || pg_catalog.pg_size_pretty(temp_bytes) FROM stat))
) AS t(ord, section, metric, value)
ORDER BY ord;
