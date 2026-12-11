#!/usr/bin/env python3
# =============================================================================
# tests/test_report.py  --  self-check for the pgscout reporting engine
#
# Runs reporting/report.py against a synthetic run folder (no PostgreSQL, no
# network) and asserts the properties the specification requires:
#
#   * one Markdown + one HTML report per database, plus summary.md / summary.html
#   * real TXT files are never modified or deleted
#   * a database with no tables shows 0, an unreadable database shows "Not available"
#   * estimated counts and exact counts stay distinguishable
#   * a failure in one database does not stop the others
#   * a permission error is carried into the report instead of failing the run
#   * database names with hostile characters are HTML-escaped (no XSS)
#   * HTML has no external reference (offline, no CDN)
#   * summary links are relative and resolve to files that exist
#
# Run:  python tests/test_report.py        (or: python -m unittest tests.test_report)
# =============================================================================
import hashlib
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ENGINE = REPO / "reporting" / "report.py"
RUN_NAME = "pgscout_20990101_000000"
# Hostile but legal as a directory name on Windows (no quote, slash, colon, angle bracket).
# These are exactly the characters that must not reach the HTML unescaped.
XSS_DB = "evil-&-'onerror'-x"
# A name with spaces and punctuation: exercised by the relative-link handling
SPACE_DB = "spacey db & 'q'"


def table(columns, rows):
    """Render one psql aligned result set exactly the way psql does."""
    grid = [list(columns)] + [[("" if c is None else str(c)) for c in r] for r in rows]
    widths = [max(len(row[i]) for row in grid) for i in range(len(columns))]
    def line(cells):
        return " | ".join(cells[i].ljust(widths[i]) for i in range(len(cells))).rstrip()
    out = [line(list(columns)), "-+-".join("-" * w for w in widths)]
    out += [line(row) for row in grid[1:]]
    out.append("(%d row%s)" % (len(rows), "" if len(rows) == 1 else "s"))
    return "\n".join(out) + "\n\n"


def overview_rows(name, tables, indexes, size="8000 kB", extras=()):
    rows = [["Identity", "database", name],
            ["Identity", "owner", "postgres"],
            ["Identity", "connected as", "postgres"],
            ["Server", "version", "PostgreSQL 17.10"],
            ["Storage & locale", "database size", size],
            ["Storage & locale", "encoding", "UTF8"],
            ["Objects", "schemas (user)", 1],
            ["Objects", "tables (incl. partitions)", tables],
            ["Objects", "of which partitioned parents", 0],
            ["Objects", "of which partitions", 0],
            ["Objects", "views", 0],
            ["Objects", "materialized views", 0],
            ["Objects", "foreign tables", 0],
            ["Objects", "indexes", indexes],
            ["Objects", "sequences", 0],
            ["Objects", "functions", 0],
            ["Objects", "procedures", 0],
            ["Objects", "triggers (non-internal)", 0],
            ["Objects", "constraints (table-level)", 0],
            ["Objects", "extensions installed", 0],
            ["Objects", "RLS policies", 0],
            ["Activity", "statistics reset at", "2026-12-11 10:00:00"]]
    rows.extend(extras)
    return [["section", "metric", "value"]] and rows


TABLE_COLUMNS = ["schema_name", "table_name", "table_kind", "est_rows_reltuples", "total_size",
                 "total_bytes", "has_primary_key", "dead_pct"]
INDEX_COLUMNS = ["schema_name", "table_name", "index_name", "index_type", "key_columns", "role",
                 "is_unique", "is_valid", "index_size", "scans_since_stats_reset", "full_definition"]


def write_database(run, name, tables=0, indexes=0, size="8000 kB", exact=False,
                   error=None, only_overview=False):
    folder = run / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "01_database_overview.txt").write_text(
        table(["section", "metric", "value"], overview_rows(name, tables, indexes, size)), encoding="utf-8")
    if only_overview:
        return folder

    table_rows = [["public", "t%d" % n, "regular", 100, "16 kB", "16384", "t", "0.0"]
                  for n in range(int(tables))]
    (folder / "02_schema_inspection.txt").write_text(
        table(["schema_name", "owner", "tables", "partitioned_tables", "partitions", "views", "matviews",
               "foreign_tables", "indexes", "sequences", "routines", "routines_from_extensions",
               "total_size", "total_bytes", "comment"],
              [["public", "postgres", tables, 0, 0, 0, 0, 0, indexes, 0, 0, 0, "100 kB", "102400", ""]])
        + table(["schema_name", "object_type", "object_name", "detail"],
                [["public", "table", "t0", "regular table"]] if tables else []), encoding="utf-8")
    (folder / "03_table_inspection.txt").write_text(
        table(TABLE_COLUMNS, table_rows) + table(
            ["root_table", "root_partition_key", "level", "partition_tree", "node_type", "partition_bound",
             "est_rows", "total_size"], []), encoding="utf-8")
    (folder / "04_column_inspection.txt").write_text(
        table(["schema_name", "table_name", "ordinal_position", "column_name", "data_type",
               "is_nullable", "is_primary_key", "foreign_key_to", "in_unique_constraint"],
              [["public", "t0", 1, "id", "integer", "NO", "t", "", "t"]])
        + table(["data_type", "column_count", "tables_using_it", "pct_of_all_columns"],
                [["integer", 1, 1, "100.00"]]), encoding="utf-8")
    (folder / "05_index_inspection.txt").write_text(
        table(INDEX_COLUMNS, [["public", "t%d" % n, "t%d_pkey" % n, "btree", "id", "primary key",
                               "t", "t", "16 kB", 12, "CREATE UNIQUE INDEX ..."]
                              for n in range(int(indexes))])
        + table(["index_name", "stats_reset_at"], [])
        + table(["identical_indexes", "index_names"], [])
        + table(["index_name", "is_valid", "is_ready", "definition"], []), encoding="utf-8")
    (folder / "06_database_objects.txt").write_text(
        table(["view_name", "view_type", "matview_is_populated", "matview_size", "definition"], [])
        + table(["routine_name", "routine_type", "arguments", "returns", "language", "volatility",
                 "security_definer", "owner", "comment"], [])
        + table(["trigger_name", "timing", "events", "state", "is_constraint_trigger"], [])
        + table(["sequence_name", "data_type", "last_value", "pct_of_range_used", "owned_by_column"], [])
        + table(["constraint_name", "constraint_type", "definition", "validated"], [])
        + table(["child_table", "child_columns", "parent_table", "parent_columns", "constraint_name",
                 "on_delete", "on_update", "validated", "has_supporting_index"], [])
        + table(["schema_name", "table_name", "est_rows", "has_some_unique_index"], [])
        + table(["extension", "installed_version", "server_default_version", "update_available",
                 "installed_in_schema", "relocatable", "description"], [])
        + table(["type_name", "kind", "definition", "owner"], [])
        + table(["object_type", "schema_name", "table_name", "object_name", "detail", "definition"], []),
        encoding="utf-8")
    (folder / "07_data_statistics.txt").write_text(
        table(["schema_name", "table_name", "est_rows_reltuples", "est_live_rows", "total_size",
               "seq_scans", "idx_scans", "last_analyzed", "usage_status", "stats_reset_at"],
              [["public", "t%d" % n, 100, 100, "16 kB", 5, 9, "2026-12-11 10:00:00", "ok", "never reset"]
               for n in range(int(tables))])
        + table(["schema_name", "table_name", "column_name", "null_pct", "est_distinct_values",
                 "uniqueness_hint", "avg_width_bytes", "physical_correlation"], [])
        + table(["schema_name", "table_name", "total_size", "pct_of_user_data", "cumulative_pct"], []),
        encoding="utf-8")
    if exact:
        (folder / "08_exact_counts.txt").write_text(
            table(["schema_name", "table_name", "exact_rows"],
                  [["public", "t%d" % n, 100 + n] for n in range(int(tables))]), encoding="utf-8")
    if error:
        (folder / "07_data_statistics.txt").write_text(
            table(["schema_name", "table_name", "est_rows_reltuples", "est_live_rows", "total_size",
                   "seq_scans", "idx_scans", "last_analyzed", "usage_status", "stats_reset_at"], [])
            + error, encoding="utf-8")
    return folder


def build_run(root):
    run = root / RUN_NAME
    run.mkdir(parents=True)
    server_rows = [["alpha", "postgres", "UTF8", "C", "C", "pg_default", "f", "t", -1, "8000 kB", 0, 1],
                   ["empty_db", "postgres", "UTF8", "C", "C", "pg_default", "f", "t", -1, "7900 kB", 0, 1],
                   ["missing_db", "postgres", "UTF8", "C", "C", "pg_default", "f", "t", -1, "7900 kB", 0, 1],
                   ["evil_db", "postgres", "UTF8", "C", "C", "pg_default", "f", "t", -1, "7900 kB", 0, 1],
                   ["denied_db", "postgres", "UTF8", "C", "C", "pg_default", "f", "t", -1, "7900 kB", 0, 1],
                   [SPACE_DB, "postgres", "UTF8", "C", "C", "pg_default", "f", "t", -1, "7900 kB", 0, 1]]
    (run / "00_server_databases.txt").write_text(table(
        ["database_name", "owner", "encoding", "collation", "ctype", "default_tablespace", "is_template",
         "allows_connections", "connection_limit", "database_size", "active_connections", "xid_age"],
        server_rows), encoding="utf-8")
    write_database(run, "alpha", tables=3, indexes=2, exact=True)
    write_database(run, "empty_db", tables=0, indexes=0)
    write_database(run, "missing_db", only_overview=False)
    shutil.rmtree(run / "missing_db")
    (run / "missing_db").mkdir()
    (run / "missing_db" / "01_database_overview.txt").write_text(
        table(["section", "metric", "value"], overview_rows("missing_db", 0, 0)), encoding="utf-8")
    write_database(run, XSS_DB, tables=1, indexes=1)
    write_database(run, SPACE_DB, tables=2, indexes=0)
    write_database(run, "denied_db", tables=2, indexes=0,
                   error="psql: 07_data_statistics.sql:12: ERROR:  permission denied for table pg_stat_user_tables\n")
    return run


def digest_txt(run):
    out = {}
    for path in sorted(run.rglob("*.txt")):
        out[path.relative_to(run).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class ReportEngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Plain mkdir, not tempfile.mkdtemp: mkdtemp creates the directory 0700, which some
        # sandboxes translate into an ACL that blocks the child writes the fixture needs.
        cls.tmp = REPO / ("_report_tests_%d" % os.getpid())
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.tmp.mkdir(parents=True)
        cls.run_dir = build_run(cls.tmp)
        cls.before = digest_txt(cls.run_dir)
        proc = subprocess.run([sys.executable, str(ENGINE), str(cls.run_dir)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        cls.proc = proc
        cls.summary_md = (cls.run_dir / "summary.md").read_text(encoding="utf-8")
        cls.summary_html = (cls.run_dir / "summary.html").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- run level ---------------------------------------------------------
    def test_exit_code_is_zero(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)

    def test_all_four_report_kinds_exist(self):
        self.assertTrue((self.run_dir / "summary.md").is_file())
        self.assertTrue((self.run_dir / "summary.html").is_file())
        for name in ("alpha", "empty_db", "missing_db", XSS_DB, SPACE_DB, "denied_db"):
            self.assertTrue((self.run_dir / name / "database_report.md").is_file(), name)
            self.assertTrue((self.run_dir / name / "database_report.html").is_file(), name)

    def test_existing_txt_is_untouched(self):
        self.assertEqual(self.before, digest_txt(self.run_dir))

    def test_one_failure_does_not_stop_the_others(self):
        # denied_db carries a psql ERROR line; every other report must still exist
        self.assertEqual(self.proc.returncode, 0)
        self.assertIn("alpha/database_report.html",
                      [p.relative_to(self.run_dir).as_posix() for p in self.run_dir.rglob("*.html")])
        self.assertIn("denied_db", self.summary_md)

    # -- value semantics ---------------------------------------------------
    def test_empty_database_shows_zero_not_unknown(self):
        # empty_db has a parsed, empty table result set: a real 0, not "Not available"
        self.assertRegex(self.summary_md, r"\| empty_db \| 8000 kB \| 1 \| 0 \| 0 \| 0 \| 0 \| 0 \| 0 \|")
        self.assertIn("(no user tables)", self.summary_md)

    def test_missing_output_is_unknown_not_zero(self):
        self.assertIn("Not available", self.summary_md)

    def test_estimated_and_exact_are_distinguished(self):
        alpha = (self.run_dir / "alpha" / "database_report.md").read_text(encoding="utf-8")
        self.assertIn("not run (opt-in script 08)", (self.run_dir / "empty_db" / "database_report.md")
                      .read_text(encoding="utf-8"))
        self.assertIn("included", alpha)
        self.assertIn("Exact counts (script 08 was run)", alpha)

    def test_permission_error_is_reported(self):
        denied = (self.run_dir / "denied_db" / "database_report.md").read_text(encoding="utf-8")
        self.assertIn("PARTIAL", denied)
        self.assertIn("permission denied", denied)

    def test_summary_totals_are_added_up(self):
        # tables: alpha 3 + empty 0 + missing 0 + evil 1 + spaced 2 + denied 2 = 8
        self.assertIn("| Total tables | 8 |", self.summary_md)
        self.assertIn("| Databases inspected | 6 |", self.summary_md)
        self.assertIn("| Databases identified | 6 |", self.summary_md)

    # -- safety ------------------------------------------------------------
    def test_hostile_database_name_is_escaped(self):
        for path in self.run_dir.rglob("*.html"):
            self.assertNotIn("evil-&-'onerror'-x<", path.read_text(encoding="utf-8"), path.name)
        evil = (self.run_dir / XSS_DB / "database_report.html").read_text(encoding="utf-8")
        for escaped in ("&amp;", "&#x27;"):
            self.assertIn(escaped, evil)
        self.assertNotIn("evil-&-'", evil)
        self.assertIn("evil-&amp;-&#x27;onerror&#x27;-x", self.summary_html)
        # Markdown escapes only < and >, so & and ' stay literal there (still safe: no tag can form)
        self.assertIn("evil-&-'onerror'-x", self.summary_md)
        self.assertNotIn("<script", self.summary_md.lower())

    def test_html_is_offline(self):
        for path in self.run_dir.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            for needle in ("http://", "https://", "//cdn", "@import", "<link "):
                self.assertNotIn(needle, text, "%s contains %s" % (path.name, needle))

    def test_html_is_structurally_complete(self):
        for path in self.run_dir.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("<!DOCTYPE html>"), path.name)
            self.assertIn("</html>", text, path.name)
            for tag in ("html", "head", "body", "main", "table", "tbody", "thead", "section", "svg", "nav"):
                opens = len(re.findall(r"<%s[ >]" % tag, text))
                self.assertEqual(opens, text.count("</%s>" % tag),
                                 "%s unbalanced <%s>" % (path.name, tag))

    # -- links -------------------------------------------------------------
    def test_summary_links_are_relative_and_resolve(self):
        from urllib.parse import unquote
        md_targets = re.findall(r"\]\(<\./([^>]+)>\)", self.summary_md)
        html_targets = re.findall(r'href="\./([^"]+)"', self.summary_html)
        self.assertEqual(len(md_targets), 12, md_targets)      # 6 databases x md + html
        self.assertEqual(len(html_targets), 12, html_targets)
        for target in md_targets + html_targets:
            self.assertFalse(target.startswith("/"), target)
            self.assertNotIn("..", target)
            self.assertTrue((self.run_dir / unquote(target)).is_file(), target)
        # every database is linked by name, spaces and punctuation included
        self.assertIn("spacey%20db%20%26%20%27q%27/database_report.html", self.summary_html)
        self.assertIn("[Markdown](<./" + SPACE_DB + "/database_report.md>)", self.summary_md)

    # -- parser ------------------------------------------------------------
    def test_parser_glues_wrapped_cells(self):
        sys.path.insert(0, str(REPO / "reporting"))
        import report
        text = (" index | def\n-------+-------\n i1    | line1\nline2\n(1 row)\n\n")
        sets = report.parse_psql(text)
        self.assertEqual(len(sets), 1)
        self.assertEqual(sets[0].columns, ["index", "def"])
        self.assertEqual(sets[0].rows, [["i1", "line1\nline2"]])

    def test_parser_handles_empty_and_multiple_sets(self):
        sys.path.insert(0, str(REPO / "reporting"))
        import report, importlib
        importlib.reload(report)
        text = table(["a", "b"], []) + table(["a", "b"], [["1", "2"]])
        sets = report.parse_psql(text)
        self.assertEqual([len(s.rows) for s in sets], [0, 1])

    def test_size_parsing_round_trip(self):
        sys.path.insert(0, str(REPO / "reporting"))
        import report
        self.assertEqual(report.as_bytes("7990 kB"), 7990 * 1024)
        self.assertEqual(report.as_bytes("1013 MB"), 1013 * 1024 ** 2)
        self.assertIsNone(report.as_bytes(""))
        self.assertIsNone(report.as_bytes("unknown"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
