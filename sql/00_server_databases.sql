/*
================================================================================
 00_server_databases.sql
 Purpose   : List every database on the server (server-level view).
 Connect to: ANY database (pg_database is a SHARED catalog, visible from all).
 Version   : PostgreSQL 12+ (tested on 16).
 Privileges: Any role. pg_database_size() needs CONNECT on the target database
             (granted to PUBLIC by default) or membership in pg_read_all_stats.
 Cost      : Cheap. pg_database_size() walks the directory of each database.
 Accuracy  : Exact (sizes are filesystem-level).
 Note      : This is the ONLY script that can "see" other databases. All other
             catalogs (pg_class, pg_attribute, ...) are per-database, so those
             scripts must run once per database (see run_all_databases.sh/.ps1).
================================================================================
*/
SELECT
    d.datname                                        AS database_name,
    pg_catalog.pg_get_userbyid(d.datdba)             AS owner,
    pg_catalog.pg_encoding_to_char(d.encoding)       AS encoding,
    d.datcollate                                     AS collation,   -- LC_COLLATE: string sort order
    d.datctype                                       AS ctype,       -- LC_CTYPE: character classification
    ts.spcname                                       AS default_tablespace,
    d.datistemplate                                  AS is_template,
    d.datallowconn                                   AS allows_connections,
    d.datconnlimit                                   AS connection_limit,  -- -1 = unlimited
    -- Guard: calling pg_database_size() without CONNECT privilege raises an
    -- error and would abort the whole query, so we check the privilege first.
    CASE
        WHEN pg_catalog.has_database_privilege(d.datname, 'CONNECT')
        THEN pg_catalog.pg_size_pretty(pg_catalog.pg_database_size(d.datname))
        ELSE 'n/a (no CONNECT privilege)'
    END                                              AS database_size,
    sd.numbackends                                   AS active_connections,
    -- XID age: how close the database is to transaction-ID wraparound
    -- (autovacuum_freeze_max_age default is 200 million; hard limit ~2.1 billion).
    pg_catalog.age(d.datfrozenxid)                   AS xid_age
FROM pg_catalog.pg_database AS d
JOIN pg_catalog.pg_tablespace AS ts ON ts.oid = d.dattablespace
LEFT JOIN pg_catalog.pg_stat_database AS sd ON sd.datid = d.oid
ORDER BY d.datistemplate, d.datname;
