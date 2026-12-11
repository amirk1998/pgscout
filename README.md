# pgscout

**Read-only PostgreSQL discovery and inspection — with professional, fully offline documentation reports.**

![PostgreSQL](https://img.shields.io/badge/PostgreSQL-12%2B-4169E1?logo=postgresql&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.8%2B%20(stdlib%20only)-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey)
![Safety](https://img.shields.io/badge/safety-read--only-2ea44f)
![Reports](https://img.shields.io/badge/reports-Markdown%20%2B%20offline%20HTML-blueviolet)

pgscout inspects a PostgreSQL server you know nothing about. Every script reads `pg_catalog`,
`information_schema` and the built-in statistics views, and prints what it finds. No database,
schema, table or column name is hard-coded, nothing is created or modified, and the same script
set works on every database of the server — one connection per database, because those catalogs
are per-database.

It is built for the moment you inherit a database nobody documented: how big is it, what exists
inside it, which indexes are unused, which tables have no primary key, which foreign keys have no
supporting index, where the never-analyzed tables are. pgscout answers all of it with one command
and leaves a readable report behind — plain text for the raw evidence, Markdown and HTML for humans.

**Documentation:** [English](README.md) · [فارسی](README-FA.md)

---

## Table of contents

- [Why it exists](#why-it-exists)
- [Features](#features)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Repository layout](#repository-layout)
- [Inspection scripts](#inspection-scripts)
- [Reports](#reports)
- [Permissions](#permissions)
- [Reading the output correctly](#reading-the-output-correctly)
- [Testing](#testing)
- [Known limitations](#known-limitations)
- [Design notes](#design-notes)

---

## Why it exists

Answering the questions above by hand means writing dozens of ad-hoc queries per database, and
doing it again for the next database. pgscout packages that knowledge as a fixed, reviewable set of
SQL scripts:

- **Discover first, decide later.** The output tells you what is there before you touch anything.
- **Evidence, not verdicts.** Counters and estimates are labelled as such; nothing is presented as
  a certainty that the database cannot prove.
- **One run, many databases.** The runner loops over the server and keeps every database isolated.
- **Reports you can hand over.** Each database gets a self-contained Markdown and HTML report, and
  the run gets an executive summary with a comparison table.

## Features

- **Read-only by construction.** Only `SELECT` statements; no DDL, no `VACUUM`, no writes.
- **Discovery-oriented.** Works on a database whose contents are unknown; nothing is assumed.
- **Server-wide inventory.** Every database with size, encoding, owner, connection count and XID age.
- **Deep per-database inspection.** Schemas, tables, columns, indexes, constraints, foreign keys,
  views, materialized views, routines, triggers, sequences, extensions, types, RLS policies and statistics.
- **Partition aware.** Partitioned parents and their partitions are distinguished and never double-counted.
- **Estimated and exact kept apart.** `reltuples` / `n_live_tup` estimates are labelled; exact row
  counts come only from the opt-in script `08`.
- **Professional reports.** Markdown and self-contained HTML per database, plus a run-level summary,
  generated from the text output without ever reconnecting to PostgreSQL.
- **Failure isolation.** One unreadable or unauthorized database does not stop the run, and one
  failed report format does not stop the others.
- **No dependencies.** SQL for the inspection, Python standard library only for the reports.

## Requirements

| Requirement | Notes |
|---|---|
| PostgreSQL 12 or newer | Tested on PostgreSQL 16 and 17.10; the queries use catalogs available since 12 |
| `psql` on `PATH` | Only for the multi-database runners |
| Python 3.8 or newer | Only for report generation; standard library only, no `pip install` |
| `bash` or PowerShell 5.1+ | One runner per platform; the SQL scripts themselves are tool-independent |
| Optional: `CREATE DATABASE` and `pg_trgm` | Only needed to run the project test suite |

Connection settings are read from the standard libpq environment variables (`PGHOST`, `PGPORT`,
`PGUSER`, `PGPASSWORD`) or from `~/.pgpass` / `%APPDATA%\postgresql\pgpass.conf`. No password is
ever placed on a command line or written into a report.

## Quick start

### Inspect every database on the server

```bash
# Linux / macOS
export PGHOST=... PGPORT=5432 PGUSER=... PGPASSWORD=...   # or use ~/.pgpass
bash run/run_all_databases.sh

DATABASES="shop crm"  bash run/run_all_databases.sh   # only these databases
INCLUDE_EXACT=1       bash run/run_all_databases.sh   # also run 08 (full table scans!)
OUT_DIR=/tmp/audit    bash run/run_all_databases.sh   # custom output location
```

```powershell
# Windows
.$env:PGHOST = "localhost"; $env:PGUSER = "report_ro"; $env:PGPASSWORD = "..."   # or pgpass.conf
.\run\run_all_databases.ps1

.\run\run_all_databases.ps1 -Databases shop,crm
.\run\run_all_databases.ps1 -IncludeExact
.\run\run_all_databases.ps1 -OutDir C:\audit -AdminDb postgres
```

### Inspect one database

```bash
psql -d mydb -f run/run_all.psql
psql -d mydb -f run/run_all.psql -o report.txt
```

### From pgAdmin or DBeaver

Connect to the target database, open the file you need from `sql/`, and run it.
In pgAdmin, select and run one query at a time (only the last result set is displayed).
In DBeaver, `Alt+X` opens every query in its own result tab.

### Generate reports for an existing run

```bash
python reporting/report.py                                # newest reports/pgscout_* run
python reporting/report.py reports/pgscout_20261211_101004
python reporting/report.py --only summary                 # or: databases, all
```

## Repository layout

```text
pgscout/
├── sql/          Inspection scripts, one file per report section (tool-independent)
├── run/          Runners: one database (run_all.psql) and all databases (.sh / .ps1)
├── reporting/    report.py - turns the TXT output into Markdown and offline HTML
├── tests/        Test fixtures, the SQL assertion suite and the report engine tests
├── reports/      Generated output, one timestamped folder per run (git-ignored)
├── .gitignore    Ignores generated runs, caches and local secrets
├── README.md     Documentation (English)
└── README-FA.md  Documentation (Persian)
```

Every run writes to `reports/pgscout_<YYYYMMDD_HHMMSS>/`, so runs never overwrite each other:

```text
reports/pgscout_20261211_101004/
├── 00_server_databases.txt        server-level inventory (all databases)
├── summary.md                     executive summary for the run
├── summary.html                   the same summary, self-contained HTML
└── <database>/
    ├── 01_database_overview.txt   raw psql output, one file per section
    ├── ... 02 .. 07
    ├── 08_exact_counts.txt        only when exact counts were requested
    ├── database_report.md         full report for this database
    └── database_report.html       the same report, offline HTML
```

The shell runner keeps a section `.err` file only when that section wrote to stderr; the PowerShell
runner merges stderr into the section file instead. Either way, an error is never hidden inside a report.

## Inspection scripts

| Script | Produces | Cost | Accuracy |
|---|---|---|---|
| `00_server_databases` | Every database on the server: size, encoding, collation, owner, connections, XID age | Low | Exact |
| `01_database_overview` | Version, size, collation, object counts, activity and transaction-age indicators | Low | Exact |
| `02_schema_inspection` | Per-schema summary plus the object list of every schema | Low | Exact |
| `03_table_inspection` | Sizes, column/index/FK counts, DML counters, vacuum/analyze state, partition tree | Low | Sizes exact, rows estimated |
| `04_column_inspection` | Exact data type, length/precision, default, identity, generated, PK/FK/UNIQUE/CHECK membership | Low | Exact |
| `05_index_inspection` | Indexes with definitions, plus unused candidates, duplicates and invalid indexes | Low | Definition exact, usage estimated |
| `06_database_objects` | Views, materialized views, routines, triggers, sequences, constraints, foreign keys (with supporting-index check), extensions, types, RLS policies | Low | Exact |
| `07_data_statistics` | Null ratio, estimated distinct values, column widths, correlation, size distribution, empty or unused tables | Low | **Estimated** |
| `08_exact_counts` | Exact row count per table, plus an exact null/distinct profile of one table | **Table scan** | Exact |

> `08` is strictly opt-in. On large production databases run it on a replica, off-peak. A plain run
> never triggers it.

## Reports

`reporting/report.py` is the whole reporting engine: Python 3.8+, standard library only. It reads
the text output that the runner just wrote, so it never connects to PostgreSQL and never repeats an
inspection query.

**Per-database report** (`database_report.md`, `database_report.html`) — Overview metrics ·
Configuration and metadata · Schema inventory · Table inventory · Table size and statistics ·
Column inventory · Index inventory · Constraints and relationships · Views and materialized views ·
Routines · Triggers · Sequences · Extensions · Types and RLS · Data statistics · Important findings ·
Inspection limitations.

**Run summary** (`summary.md`, `summary.html`) — General overview · Database comparison · Server
catalog · Important findings · Warnings and inspection status · Links to every detailed report ·
Limitations and method.

Guarantees:

| Guarantee | What it means in practice |
|---|---|
| **Offline HTML** | One self-contained file: inline CSS/JS, no CDN, no network request, no backend. Open it from disk, print to PDF from the browser |
| **Safe by default** | Every database-derived value is HTML-escaped, so an object name cannot inject markup |
| **Estimates vs exact** | `reltuples` / `n_live_tup` values are labelled estimates; exact counts appear only when script `08` was part of the run |
| **Failure isolation** | One database that cannot be inspected, or one format that fails to render, does not stop the others |
| **Honest status** | Each database is reported as `OK`, `PARTIAL` (missing file or an error line in its output) or `FAILED` |
| **No invention** | Unavailable values print as `Not available`; a result set that really returned no rows is a real `0` — missing and zero are never mixed up |
| **Verbatim fallback** | Any script whose text cannot be parsed is embedded verbatim instead of being guessed at |
| **Portable links** | Summary links are relative, so a run folder can be moved, zipped or archived as a whole |

In the HTML reports, tables sort on click, long tables get a live filter box, sections collapse and
expand, the layout is responsive, and a print stylesheet is included.

Exit codes: `0` success · `1` a database or the summary failed to render · `2` no run folder found.
A failure never deletes or alters the text output.

## Permissions

| Script | Minimum privilege | If it is missing |
|---|---|---|
| `00`–`06` | Any role with `CONNECT` | Work fully |
| `06` (sequences) | `USAGE` / `SELECT` on the sequence | `last_value` stays empty |
| `07` (`pg_stats`) | `SELECT` on the columns | Tables you cannot read, and tables with RLS enabled, are omitted |
| `08` | `SELECT` on the table and `USAGE` on the schema | The table is skipped without an error |

A dedicated read-only role is enough for a normal audit. Objects the connecting role cannot see are
absent from the output — that is a limitation of the run, not a property of the database, and the
reports say so explicitly.

## Reading the output correctly

- **Counters are cumulative, never rates.** `n_tup_ins` / `n_tup_upd` / `n_tup_del`, `seq_scan` and
  `idx_scan` accumulate since the last statistics reset. PostgreSQL does not record when the last
  DML happened; only the last vacuum/analyze time exists.
- **An unused index is a candidate, not a verdict.** Check `stats_reset_at`, read replicas, seasonal
  workloads and foreign keys before dropping anything.
- **Row estimates (`reltuples`) are only refreshed by `VACUUM` / `ANALYZE`.** `-1` (PostgreSQL 14+)
  or `0` means the table has never been analyzed, and the estimate is not trustworthy.
- **A partitioned parent stores no data.** Its size is the sum of its leaves, which is why pgscout
  distinguishes parents from partitions and never counts both.
- **Zero is not missing.** An empty result set is a real `0`; an object you cannot see is `Not available`.
- **Dead rows are not disk waste by themselves.** A high dead-row ratio matters for bloat and vacuum
  health; it is a signal, not a measurement of free space.

## Testing

```bash
# Report engine: builds a synthetic run folder, needs no PostgreSQL
python tests/test_report.py

# SQL scripts: creates a scratch database, loads fixtures, asserts known values
bash tests/run_tests.sh
```

The SQL suite needs a role allowed to `CREATE DATABASE` and the contrib package for `pg_trgm`. It
drops its scratch database at the end. The report tests create a temporary run folder, verify that
the text output is never modified, and clean up after themselves.

## Known limitations

- The multi-database runners were verified end to end on Windows (PowerShell + PostgreSQL 17.10) and
  the SQL scripts on PostgreSQL 16 and 17; other server versions are expected to work but are untested.
- Duplicate-index detection finds identical index definitions, not prefix-redundant ones such as
  `(a)` next to `(a, b)`.
- The exact profile in `08` skips types without an equality operator (`json`, `xml`, `point`, ...) and
  composite types when counting distinct values.
- Reports are rendered from psql presentation text. Multi-line and wrapped cells are reconstructed
  from the column count; if a future psql version changes that layout, the affected script is embedded
  verbatim rather than misread.
- No connection pool or parallelism: databases are inspected one after another, one connection each.

## Design notes

**Why parse the text output instead of exporting JSON?** The inspection scripts are the product, and
their text output is already the evidence a human reviews. A second, machine-oriented export would
mean running the queries twice or maintaining two output paths, and the reports would then depend on
it staying in sync. Parsing the text keeps one source of truth, keeps the reports unable to invent
data, and keeps the engine a single dependency-free file. If a structured export is ever needed, it
can be added as an opt-in script without touching what exists today.

**Why is report generation a separate step?** So it can be re-run, skipped or fixed without repeating
expensive inspection work, and so a reporting failure can never damage the inspection output.

**Why not a web application?** The deliverable is an audit: a folder of files you can zip, archive,
email or open on a machine with no server running. Self-contained HTML is exactly that.

---

Persian documentation: [README-FA.md](README-FA.md)