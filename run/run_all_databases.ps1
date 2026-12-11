<#
.SYNOPSIS
  Runs the inspection set on every database of a PostgreSQL server (Windows / PowerShell).

.DESCRIPTION
  PostgreSQL system catalogs are PER DATABASE, so inspecting several databases needs
  one connection each. This script lists the databases, then runs every .sql file
  through psql.exe and stores the output under <OutDir>\<database>\<script>.txt.

  Connection settings come from the standard libpq variables, so no password is
  placed on the command line:
    $env:PGHOST, $env:PGPORT, $env:PGUSER, $env:PGPASSWORD
  or a pgpass.conf file in %APPDATA%\postgresql\.
  psql.exe must be in PATH (e.g. C:\Program Files\PostgreSQL\18\bin).

.EXAMPLE
  .\run_all_databases.ps1
  .\run_all_databases.ps1 -Databases shop,crm
  .\run_all_databases.ps1 -IncludeExact        # also runs 08 (full table scans!)
#>
param(
    [string]   $AdminDb = "postgres",   # any database we can connect to; used only to list the others
    [string[]] $Databases,              # omit to inspect all connectable non-template databases
    [string]   $OutDir  = (Join-Path (Get-Location) ("reports\pgscout_" + (Get-Date -Format "yyyyMMdd_HHmmss"))),
    [switch]   $IncludeExact
)

$here    = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "..\sql"
$scripts = @("01_database_overview", "02_schema_inspection", "03_table_inspection", "04_column_inspection",
             "05_index_inspection", "06_database_objects", "07_data_statistics")
if ($IncludeExact) { $scripts += "08_exact_counts" }

if (-not $Databases) {
    # Skip templates and databases this role cannot CONNECT to.
    $listSql = "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate " +
               "AND has_database_privilege(datname, 'CONNECT') ORDER BY datname"
    $Databases = & psql -X -At -d $AdminDb -c $listSql
    if ($LASTEXITCODE -ne 0) { throw "Cannot list databases via '$AdminDb'" }
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

# Server-level overview (shared catalog, one connection is enough).
& psql -X -d $AdminDb -P pager=off -f (Join-Path $here "00_server_databases.sql") 2>&1 |
    Out-File -FilePath (Join-Path $OutDir "00_server_databases.txt") -Encoding utf8

foreach ($db in $Databases) {
    Write-Host "==> $db"
    $dbDir = Join-Path $OutDir $db
    New-Item -ItemType Directory -Force -Path $dbDir | Out-Null
    foreach ($s in $scripts) {
        $sqlFile = Join-Path $here "$s.sql"
        # -X ignores psqlrc; ON_ERROR_STOP=0 lets the remaining queries run if one fails (e.g. permissions).
        # 2>&1 merges errors into the report; Out-File -Encoding utf8 avoids PowerShell 5.1's UTF-16 default.
        & psql -X -d $db -v ON_ERROR_STOP=0 -P pager=off -f $sqlFile 2>&1 |
            Out-File -FilePath (Join-Path $dbDir "$s.txt") -Encoding utf8
    }
}
Write-Host "Reports written to: $OutDir"

# Render reports from existing TXT outputs; inspection SQL is not re-run.
$reporter = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "..\reporting\report.py"
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw "Python 3 is required to generate Markdown/HTML reports; TXT outputs remain at $OutDir" }
& $python.Source $reporter $OutDir
if ($LASTEXITCODE -ne 0) { throw "Report generation failed; TXT outputs remain at $OutDir" }
