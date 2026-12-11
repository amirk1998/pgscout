#!/usr/bin/env python3
# =============================================================================
# pgscout report engine  --  reporting/report.py
#
# Turns the TXT inspection output already produced by run/run_all_databases.sh
# (or .ps1) into two levels of documentation:
#
#   Level 1 (per database)   <db>/database_report.md
#                            <db>/database_report.html
#   Level 2 (per run)        summary.md
#                            summary.html
#
# Design rules
#   * No database connection and no inspection query is repeated here. Everything
#     is derived from the TXT files that the runner already wrote.
#   * Nothing is invented. A value that is absent is reported as "Not available",
#     never as 0. Zero and NULL/unknown stay distinct.
#   * Standard library only (Python 3.8+). No pip install, no CDN, no network.
#   * HTML is a single self-contained file: inline CSS/JS, inline SVG charts.
#     Every value coming from the database is HTML-escaped.
#   * One failing database, or one failing format, never stops the others.
#
# Usage
#   python3 reporting/report.py reports/pgscout_20261211_101004
#   python3 reporting/report.py                  # newest run under ./reports
#   python3 reporting/report.py <run> --only summary
# =============================================================================
from __future__ import annotations

import argparse
import datetime as _dt
import html
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------
SERVER_FILE = "00_server_databases.txt"

# script stem -> human name, in inspection order
SCRIPTS = [
    ("01_database_overview", "Database Overview"),
    ("02_schema_inspection", "Schema Inspection"),
    ("03_table_inspection", "Table Inspection"),
    ("04_column_inspection", "Column Inspection"),
    ("05_index_inspection", "Index Inspection"),
    ("06_database_objects", "Database Objects"),
    ("07_data_statistics", "Data Statistics"),
    ("08_exact_counts", "Exact Counts"),
]
SCRIPT_NAMES = dict(SCRIPTS)

CATALOG_SCRIPTS = [s for s, _ in SCRIPTS if s != "08_exact_counts"]  # always produced

MAX_MD_ROWS = 40          # Markdown: keep documents readable
MAX_HTML_ROWS = 1500      # HTML: generous, still bounded
MD_MAX_COLUMNS = 8        # Markdown: avoid absurdly wide tables
CELL_LIMIT = 300          # per-cell character cap (both formats)

UNKNOWN = "Not available"

ROWCOUNT_RE = re.compile(r"^\(\d+ rows?\)\s*$")
RUN_STAMP_RE = re.compile(r"pgscout_(\d{8})_(\d{6})")
ERROR_LINE_RE = re.compile(r"^(?:psql:[^\n]*|(?:ERROR|FATAL|PANIC|WARNING):[^\n]*)", re.MULTILINE)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def read_text(path: Path) -> str:
    """Read a text file tolerantly (psql output may be UTF-8 with a BOM)."""
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def truncate(value, limit: int = CELL_LIMIT) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def as_int(value):
    """Return int(value) or None. Empty / NULL / non-numeric -> None (unknown)."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def as_float(value):
    if value is None:
        return None
    text = str(value).strip().rstrip("%")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


_UNITS = {"bytes": 1, "b": 1, "kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3, "tb": 1024 ** 4}


def as_bytes(value):
    """Parse psql pg_size_pretty text ('7990 kB') into bytes, or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    parts = text.split()
    try:
        if len(parts) == 1:
            return int(float(parts[0]))
        number = float(parts[0])
        unit = parts[1].lower()
    except (ValueError, IndexError):
        return None
    factor = _UNITS.get(unit)
    return None if factor is None else int(number * factor)


def fmt_bytes(value):
    if value is None:
        return UNKNOWN
    step = 1024.0
    size = float(value)
    for unit in ("bytes", "kB", "MB", "GB", "TB"):
        if size < step or unit == "TB":
            if unit == "bytes":
                return "%d bytes" % int(size)
            return ("%.1f %s" % (size, unit)) if size < 100 else ("%.0f %s" % (size, unit))
        size /= step
    return UNKNOWN


def fmt_int(value):
    return UNKNOWN if value is None else "{:,}".format(value)


def fmt_pct(value):
    return UNKNOWN if value is None else ("%g%%" % value)


def is_true(value) -> bool:
    return str(value).strip().lower() in ("t", "true", "yes", "y")


def truth_label(value):
    if value is None or str(value).strip() == "":
        return UNKNOWN
    return "yes" if is_true(value) else "no"


def fmt_when(value):
    """Trim psql timestamps to something readable, keeping the unknown case."""
    if value is None:
        return UNKNOWN
    text = str(value).strip()
    if not text:
        return UNKNOWN
    return text[:19] if re.match(r"^\d{4}-\d{2}-\d{2} ", text) else text


def parse_run_stamp(name: str):
    match = RUN_STAMP_RE.search(name)
    if not match:
        return None
    try:
        return _dt.datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# psql aligned-output parser
#
# Every .sql file emits one or more aligned result sets, concatenated:
#
#     col_a | col_b
#     ------+------
#     v1    | v2
#     (1 row)
#
# A result set is recognised by a dash/plus separator line preceded by a header
# line. Cells are split on '|'. A value containing a newline makes psql emit an
# extra line with a different number of cells; such a line is appended to the
# previous row so no data is silently dropped.
# ---------------------------------------------------------------------------
def _is_separator(line: str) -> bool:
    stripped = line.strip()
    if len(stripped) < 3:
        return False
    return set(stripped) <= set("-+ ") and "-" in stripped


class ResultSet:
    __slots__ = ("columns", "rows", "raw")

    def __init__(self, columns, rows, raw):
        self.columns = columns
        self.rows = rows
        self.raw = raw

    def index_of(self, *names):
        for name in names:
            if name in self.columns:
                return self.columns.index(name)
        return -1

    def get(self, row, *names):
        i = self.index_of(*names)
        if i < 0 or i >= len(row):
            return ""
        return row[i]

    def dicts(self):
        for row in self.rows:
            yield dict(zip(self.columns, row))


def parse_psql(text: str):
    """Split psql aligned output into ResultSet objects (best effort, never raises)."""
    if not text:
        return []
    lines = text.splitlines()
    total = len(lines)
    results = []
    i = 0
    while i < total:
        if not _is_separator(lines[i]):
            i += 1
            continue
        header_idx = i - 1
        while header_idx >= 0 and not lines[header_idx].strip():
            header_idx -= 1
        if header_idx < 0 or not lines[header_idx].strip():
            i += 1
            continue
        columns = [c.strip() for c in lines[header_idx].split("|")]
        if not any(columns):
            i += 1
            continue
        rows = []
        k = i + 1
        while k < total:
            line = lines[k]
            if ROWCOUNT_RE.match(line.strip()):
                k += 1
                break
            if _is_separator(line) or not line.strip():
                break
            cells = [c.strip() for c in line.split("|")]
            if len(cells) == len(columns):
                rows.append(cells)
            elif rows:
                # wrapped / multi-line cell: glue it back onto the previous row
                tail = line.rstrip()
                rows[-1][-1] = (rows[-1][-1] + "\n" + tail) if rows[-1][-1] else tail.strip()
            else:
                rows.append((cells + [""] * len(columns))[: len(columns)])
            k += 1
        results.append(ResultSet(columns, rows, "\n".join(lines[header_idx:k]).strip()))
        i = k
    return results


# ---------------------------------------------------------------------------
# result-set classification
#
# Titles come from the real column headers, so a section is named correctly even
# if a future SQL change adds or reorders result sets.
# ---------------------------------------------------------------------------
def classify(columns):
    cols = set(columns)

    def has(*names):
        return all(n in cols for n in names)

    if has("section", "metric", "value"):
        return "overview"
    if has("database_name", "database_size"):
        return "server_databases"
    if has("schema_name", "tables", "partitioned_tables", "routines"):
        return "schema_summary"
    if has("object_type", "object_name") and has("schema_name"):
        return "object_inventory"
    if has("root_table", "partition_tree"):
        return "partition_tree"
    if has("est_rows_reltuples", "table_kind"):
        return "tables"
    if has("usage_status", "est_live_rows"):
        return "volume_usage"
    if has("column_name", "null_pct"):
        return "column_stats"
    if has("pct_of_user_data",):
        return "data_distribution"
    if has("data_type", "column_count", "tables_using_it"):
        return "type_usage"
    if has("column_name", "ordinal_position", "data_type"):
        return "columns"
    if has("identical_indexes",):
        return "duplicate_indexes"
    if has("index_name", "stats_reset_at"):
        return "unused_indexes"
    if has("index_name", "is_valid", "is_ready"):
        return "invalid_indexes"
    if has("index_name", "full_definition"):
        return "indexes"
    if has("view_name",):
        return "views"
    if has("routine_name",):
        return "routines"
    if has("trigger_name",):
        return "triggers"
    if has("sequence_name",):
        return "sequences"
    if has("child_table", "parent_table"):
        return "fks"
    if has("constraint_name", "constraint_type"):
        return "constraints"
    if has("extension", "installed_version"):
        return "extensions"
    if has("has_some_unique_index",):
        return "no_pk_tables"
    if has("type_name", "kind"):
        return "types"
    if has("object_type", "table_name", "object_name", "definition") and has("detail"):
        return "rls"
    return "unknown"


KIND_TITLES = {
    "overview": "Overview metrics",
    "server_databases": "Server database list",
    "schema_summary": "Schema summary",
    "object_inventory": "Object inventory",
    "partition_tree": "Partition hierarchy",
    "tables": "Tables",
    "volume_usage": "Table volume and usage",
    "column_stats": "Column statistics (pg_stats)",
    "data_distribution": "Data distribution",
    "type_usage": "Data type usage",
    "columns": "Columns",
    "duplicate_indexes": "Duplicate index candidates",
    "unused_indexes": "Unused / rarely used index candidates",
    "invalid_indexes": "Invalid or not-ready indexes",
    "indexes": "Index inventory",
    "views": "Views and materialized views",
    "routines": "Functions and procedures",
    "triggers": "Triggers",
    "sequences": "Sequences",
    "fks": "Foreign keys",
    "constraints": "Table constraints",
    "extensions": "Extensions",
    "no_pk_tables": "Tables without a primary key",
    "types": "User-defined types",
    "rls": "Row level security policies",
    "unknown": "Result set",
}

# preferred (narrow) column sets for the wide inventory tables
PREFERRED = {
    "tables": ["schema_name", "table_name", "table_kind", "persistence", "owner",
               "est_rows_reltuples", "total_size", "column_count", "index_count",
               "has_primary_key", "user_triggers", "last_analyze"],
    "columns": ["schema_name", "table_name", "ordinal_position", "column_name", "data_type",
                "is_nullable", "default_expression", "is_primary_key", "foreign_key_to",
                "in_unique_constraint"],
    "indexes": ["schema_name", "table_name", "index_name", "index_type", "key_columns",
                "role", "is_unique", "is_valid", "index_size", "scans_since_stats_reset"],
    "volume_usage": ["schema_name", "table_name", "est_rows_reltuples", "est_live_rows",
                     "total_size", "seq_scans", "idx_scans", "last_analyzed", "usage_status"],
    "routines": ["schema_name", "routine_name", "routine_type", "arguments", "returns",
                 "language", "volatility", "security_definer", "owner", "comment"],
    "constraints": ["schema_name", "table_name", "constraint_name", "constraint_type",
                    "definition", "validated"],
    "fks": ["child_table", "child_columns", "parent_table", "parent_columns",
            "constraint_name", "on_delete", "on_update", "validated", "has_supporting_index"],
    "sequences": ["schema_name", "sequence_name", "data_type", "last_value",
                  "pct_of_range_used", "owned_by_column"],
    "column_stats": ["schema_name", "table_name", "column_name", "null_pct",
                     "est_distinct_values", "uniqueness_hint", "avg_width_bytes",
                     "physical_correlation"],
    "object_inventory": ["schema_name", "object_type", "object_name", "detail"],
    "data_distribution": ["schema_name", "table_name", "total_size", "pct_of_user_data",
                          "cumulative_pct"],
    "types": ["schema_name", "type_name", "kind", "owner", "definition"],
    "views": ["schema_name", "view_name", "view_type", "owner", "matview_is_populated",
              "matview_size", "column_count", "definition"],
    "triggers": ["schema_name", "table_name", "trigger_name", "timing", "events", "level",
                 "state", "trigger_function", "is_constraint_trigger"],
    "extensions": ["extension", "installed_version", "server_default_version",
                   "update_available", "installed_in_schema", "relocatable", "description"],
    "rls": ["schema_name", "table_name", "object_name", "object_type", "detail", "definition"],
}


# ---------------------------------------------------------------------------
# blocks: one neutral representation, two renderers
# ---------------------------------------------------------------------------
def b_p(text):
    return {"t": "p", "text": text}


def b_note(level, text):
    return {"t": "note", "level": level, "text": text}


def b_kv(rows, notes=None):
    return {"t": "kv", "rows": [(str(k), v) for k, v in rows], "notes": notes or []}


def b_table(columns, rows, note=None, kind="unknown", caption=None):
    return {"t": "table", "columns": list(columns), "rows": [list(r) for r in rows],
            "note": note, "kind": kind, "caption": caption}


def b_list(items, ordered=False):
    return {"t": "list", "items": [str(i) for i in items], "ordered": ordered}


def b_metrics(items):
    return {"t": "metrics", "items": [tuple(i) for i in items]}


def b_bars(items, caption=None):
    return {"t": "bars", "items": [(str(a), b, str(c)) for a, b, c in items], "caption": caption}


def b_links(items):
    """items: (label, folder, status). Paths are built per renderer."""
    return {"t": "links", "items": [(str(a), str(b), str(c)) for a, b, c in items]}


def b_raw(title, text):
    return {"t": "raw", "title": title, "text": text}


def b_code(text):
    return {"t": "code", "text": text}


def narrow(block, max_columns=MD_MAX_COLUMNS):
    """Markdown-only narrowing: keep the most useful columns of a wide table."""
    if block["t"] != "table":
        return block
    preferred = PREFERRED.get(block["kind"])
    columns = block["columns"]
    if preferred and len(columns) > max_columns and block["rows"]:
        keep = [c for c in preferred if c in columns]
        if keep and len(keep) < len(columns):
            idx = [columns.index(c) for c in keep]
            return {
                "t": "table",
                "columns": keep,
                "rows": [[r[i] if i < len(r) else "" for i in idx] for r in block["rows"]],
                "note": (block["note"] or "") + " (narrowed view; the HTML report and the TXT file list every column)",
                "kind": block["kind"],
                "caption": block["caption"],
            }
    return block


# ---------------------------------------------------------------------------
# Markdown renderer
# ---------------------------------------------------------------------------
FENCE = chr(96) * 4          # a fence longer than any content fence can be


def md_inline(value):
    """Escape text destined for a Markdown sink that a viewer may render as HTML."""
    return str(value).replace("<", "&lt;").replace(">", "&gt;")


def md_cell(value):
    text = md_inline(truncate(value))
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")


def md_blocks(blocks, out):
    for block in blocks:
        kind = block["t"]
        if kind == "p":
            out.append(md_inline(block["text"]))
            out.append("")
        elif kind == "note":
            label = {"warn": "Warning", "error": "Error", "info": "Note"}.get(block["level"], "Note")
            out.append("> **%s:** %s" % (label, md_inline(block["text"]).replace("\n", " ")))
            out.append("")
        elif kind == "kv":
            out.append("| Field | Value |")
            out.append("| --- | --- |")
            for key, value in block["rows"]:
                shown = value if value not in (None, "") else UNKNOWN
                out.append("| %s | %s |" % (md_cell(key), md_cell(shown)))
            out.append("")
            for note in block["notes"]:
                out.append("- " + note)
            if block["notes"]:
                out.append("")
        elif kind == "table":
            block = narrow(block)
            if block["caption"]:
                out.append("**%s**" % block["caption"])
                out.append("")
            if not block["rows"]:
                out.append("_(%s)_" % md_inline(block["note"] or "No rows were returned by this inspection."))
                out.append("")
                continue
            if block["note"]:
                out.append("_" + md_inline(block["note"]) + "_")
                out.append("")
            out.append("| " + " | ".join(md_cell(c) for c in block["columns"]) + " |")
            out.append("| " + " | ".join("---" for _ in block["columns"]) + " |")
            shown = block["rows"][:MAX_MD_ROWS]
            for row in shown:
                out.append("| " + " | ".join(md_cell(c) for c in row) + " |")
            if len(block["rows"]) > len(shown):
                out.append("")
                out.append("_Showing %d of %d rows. The HTML report and the TXT file carry the full list._"
                           % (len(shown), len(block["rows"])))
            out.append("")
        elif kind == "list":
            for n, item in enumerate(block["items"], 1):
                out.append("%d. %s" % (n, md_inline(item)) if block["ordered"]
                           else "- " + md_inline(item))
            out.append("")
        elif kind == "metrics":
            out.append("| Metric | Value | Detail |")
            out.append("| --- | --- | --- |")
            for label, value, sub in block["items"]:
                out.append("| %s | %s | %s |" % (md_cell(label), md_cell(value), md_cell(sub or "")))
            out.append("")
        elif kind == "bars":
            if block["caption"]:
                out.append("**%s**" % block["caption"])
                out.append("")
            width = max([b for _, b, _ in block["items"]] + [1])
            for label, value, text in block["items"]:
                filled = int(round(20.0 * value / width)) if width else 0
                out.append("- %s \u2014 %s  \x60%s\x60"
                           % (md_inline(label), md_inline(text), "#" * filled))
            out.append("")
        elif kind == "links":
            out.append("| Database | Report | Status |")
            out.append("| --- | --- | --- |")
            for label, folder, status in block["items"]:
                # angle brackets so a folder name containing spaces stays a valid link
                out.append("| %s | [Markdown](<./%s/database_report.md>) &middot; [HTML](<./%s/database_report.html>) | %s |"
                           % (md_cell(label), folder, folder, md_cell(status)))
            out.append("")
        elif kind == "raw":
            out.append("<details>")
            out.append("<summary>%s (verbatim TXT output)</summary>" % block["title"])
            out.append("")
            out.append(FENCE + "text")
            out.append(block["text"])
            out.append(FENCE)
            out.append("</details>")
            out.append("")
        elif kind == "code":
            out.append(FENCE + "sql")
            out.append(block["text"])
            out.append(FENCE)
            out.append("")
    return out


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"


def render_markdown_document(title, subtitle_lines, sections, footer):
    out = ["# " + title, ""]
    for line in subtitle_lines:
        out.append(line)
    out.append("")
    out.append("## Table of contents")
    out.append("")
    for index, (sec_id, sec_title, _blocks) in enumerate(sections, 1):
        out.append("%d. [%s](#%s)" % (index, sec_title, sec_id))
    out.append("")
    for sec_id, sec_title, blocks in sections:
        out.append('<a id="%s"></a>' % sec_id)
        out.append("")
        out.append("## " + sec_title)
        out.append("")
        md_blocks(blocks, out)
    out.append("---")
    out.append("")
    out.append(footer)
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# HTML renderer
# ---------------------------------------------------------------------------
CSS = r"""
:root{
  --bg:#f6f7f9; --panel:#ffffff; --ink:#141b24; --muted:#5b6b7c; --line:#e2e7ee;
  --accent:#1f6feb; --accent-soft:#e8f0fe;
  --ok:#1a7f4b; --ok-soft:#e6f5ec; --warn:#9a6400; --warn-soft:#fdf3e0;
  --bad:#b42318; --bad-soft:#fdecea; --bar:#1f6feb; --bar2:#6f9ded;
  --radius:12px; --shadow:0 1px 2px rgba(16,24,40,.06),0 1px 3px rgba(16,24,40,.1);
}
@media (prefers-color-scheme: dark){
  :root{
    --bg:#0f1419; --panel:#161d24; --ink:#e6edf3; --muted:#9aa8b6; --line:#26313c;
    --accent:#6ea8fe; --accent-soft:#17293f;
    --ok:#5dd39e; --ok-soft:#132b21; --warn:#e2b04a; --warn-soft:#2c2415;
    --bad:#ff8f85; --bad-soft:#331917; --bar:#6ea8fe; --bar2:#3d6fb5;
    --shadow:0 1px 2px rgba(0,0,0,.4);
  }
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
code,pre,.mono{font-family:ui-monospace,SFMono-Regular,Consolas,"Liberation Mono",monospace}
header.top{background:var(--panel);border-bottom:1px solid var(--line);padding:28px 32px}
header.top h1{margin:0 0 6px;font-size:26px;letter-spacing:-.01em}
header.top .sub{color:var(--muted);font-size:14px}
.wrap{max-width:1180px;margin:0 auto;padding:24px 32px 64px}
.layout{display:grid;grid-template-columns:250px minmax(0,1fr);gap:28px;align-items:start}
nav.toc{position:sticky;top:18px;background:var(--panel);border:1px solid var(--line);
  border-radius:var(--radius);padding:14px 16px;font-size:13.5px;box-shadow:var(--shadow)}
nav.toc strong{display:block;margin-bottom:8px;font-size:12px;text-transform:uppercase;
  letter-spacing:.06em;color:var(--muted)}
nav.toc ol{margin:0;padding-left:18px}
nav.toc li{margin:5px 0}
section.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);
  box-shadow:var(--shadow);margin-bottom:20px;overflow:hidden}
section.card>h2{margin:0;font-size:17px;padding:15px 20px;border-bottom:1px solid var(--line);
  display:flex;align-items:center;gap:10px;cursor:pointer;user-select:none}
section.card>h2 .chev{margin-left:auto;color:var(--muted);font-size:12px;transition:transform .15s}
section.card.collapsed>h2 .chev{transform:rotate(-90deg)}
section.card.collapsed>.body{display:none}
.body{padding:18px 20px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(178px,1fr));gap:12px}
.metric{background:var(--accent-soft);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.metric .k{font-size:11.5px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}
.metric .v{font-size:20px;font-weight:650;margin-top:4px;word-break:break-word}
.metric .s{font-size:12px;color:var(--muted);margin-top:2px}
table{width:100%;border-collapse:collapse;font-size:13.5px;margin:2px 0 6px}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{background:var(--accent-soft);font-weight:600;font-size:12.5px;position:relative;
   white-space:nowrap;border-bottom:1px solid var(--line)}
th[data-sortable]{cursor:pointer;padding-right:20px}
th[data-sortable]:after{content:"";position:absolute;right:8px;top:50%;margin-top:-2px;
  border:4px solid transparent}
th[data-sortable][data-dir=asc]:after{border-bottom-color:var(--accent);margin-top:-6px}
th[data-sortable][data-dir=desc]:after{border-top-color:var(--accent);margin-top:1px}
tbody tr:hover{background:var(--accent-soft)}
.scroll{overflow-x:auto;max-width:100%;border:1px solid var(--line);border-radius:8px}
.scroll>table{margin:0}
.cap{font-size:12.5px;color:var(--muted);margin:6px 0 0}
.tsearch{width:100%;max-width:340px;padding:7px 10px;margin:0 0 10px;font:inherit;font-size:13.5px;
  color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:8px}
.note{border-left:3px solid var(--accent);background:var(--accent-soft);padding:9px 13px;
  border-radius:6px;margin:10px 0;font-size:13.5px}
.note.warn{border-color:var(--warn);background:var(--warn-soft)}
.note.error{border-color:var(--bad);background:var(--bad-soft)}
.badge{display:inline-block;font-size:11.5px;font-weight:600;padding:2px 9px;border-radius:999px;
  background:var(--accent-soft);color:var(--accent);border:1px solid var(--line)}
.badge.ok{background:var(--ok-soft);color:var(--ok)}
.badge.warn{background:var(--warn-soft);color:var(--warn)}
.badge.bad{background:var(--bad-soft);color:var(--bad)}
.kv{display:grid;grid-template-columns:minmax(160px,290px) 1fr;gap:0;font-size:13.5px}
.kv div{padding:6px 10px;border-bottom:1px solid var(--line)}
.kv div:nth-child(odd){color:var(--muted)}
details.raw{margin-top:10px}
details.raw summary{cursor:pointer;color:var(--muted);font-size:13px}
pre{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:12px;
  overflow:auto;max-height:420px;font-size:12.5px;white-space:pre-wrap;word-break:break-word}
ul.tight{margin:6px 0;padding-left:20px}
ul.tight li{margin:3px 0}
svg.chart{width:100%;height:auto;display:block;margin:8px 0}
svg.chart text{fill:var(--ink);font-size:11.5px;font-family:inherit}
svg.chart .bar{fill:var(--bar)}
svg.chart .bar2{fill:var(--bar2)}
svg.chart .track{fill:var(--line)}
footer.foot{border-top:1px solid var(--line);color:var(--muted);font-size:12.5px;
  padding:18px 32px;text-align:center}
.toolbar{display:flex;gap:10px;align-items:center;margin-bottom:14px;flex-wrap:wrap}
.toolbar button{font:inherit;font-size:13px;padding:6px 12px;border-radius:8px;cursor:pointer;
  background:var(--panel);color:var(--ink);border:1px solid var(--line)}
.toolbar button:hover{border-color:var(--accent);color:var(--accent)}
@media (max-width:900px){
  .layout{grid-template-columns:1fr}
  nav.toc{position:static}
  .wrap,header.top,footer.foot{padding-left:18px;padding-right:18px}
  .kv{grid-template-columns:1fr}
  .kv div:nth-child(odd){padding-bottom:0;border-bottom:none}
}
@media print{
  body{background:#fff}
  nav.toc,.toolbar,.tsearch{display:none!important}
  section.card{break-inside:avoid;box-shadow:none;border-color:#ccc}
  section.card.collapsed>.body{display:block!important}
  .scroll{overflow:visible}
  header.top,footer.foot{background:#fff}
}
"""

JS = r"""
(function(){
  function cellText(row, i){
    var c = row.cells[i];
    return c ? (c.getAttribute('data-v') || c.textContent || '').trim() : '';
  }
  function numeric(s){
    var m = s.replace(/[,\s]/g,'').match(/-?\d+(\.\d+)?/);
    return m ? parseFloat(m[0]) : null;
  }
  function sortTable(table, index, asc){
    var body = table.tBodies[0];
    if(!body) return;
    var rows = Array.prototype.slice.call(body.rows);
    rows.sort(function(a,b){
      var x = cellText(a,index), y = cellText(b,index);
      var nx = numeric(x), ny = numeric(y);
      var r;
      if(nx !== null && ny !== null){ r = nx - ny; }
      else { r = x.localeCompare(y, undefined, {sensitivity:'base'}); }
      return asc ? r : -r;
    });
    rows.forEach(function(r){ body.appendChild(r); });
  }
  document.querySelectorAll('table[data-sortable]').forEach(function(table){
    Array.prototype.forEach.call(table.tHead ? table.tHead.rows[0].cells : [], function(th, i){
      th.setAttribute('data-sortable','1');
      th.addEventListener('click', function(){
        var asc = th.getAttribute('data-dir') !== 'asc';
        Array.prototype.forEach.call(table.querySelectorAll('th'), function(o){
          o.removeAttribute('data-dir');
        });
        th.setAttribute('data-dir', asc ? 'asc' : 'desc');
        sortTable(table, i, asc);
      });
    });
  });
  document.querySelectorAll('input.tsearch').forEach(function(box){
    var table = document.getElementById(box.getAttribute('data-target'));
    if(!table || !table.tBodies[0]) return;
    var rows = Array.prototype.slice.call(table.tBodies[0].rows);
    box.addEventListener('input', function(){
      var needle = box.value.toLowerCase();
      rows.forEach(function(r){
        r.style.display = (!needle || r.textContent.toLowerCase().indexOf(needle) >= 0) ? '' : 'none';
      });
    });
  });
  document.addEventListener('click', function(e){
    var h2 = e.target.closest ? e.target.closest('section.card > h2') : null;
    if(h2 && h2.parentNode){ h2.parentNode.classList.toggle('collapsed'); }
  });
  var all = document.getElementById('toggle-all');
  if(all){
    all.addEventListener('click', function(){
      var cards = document.querySelectorAll('section.card');
      if(!cards.length) return;
      var collapse = !cards[0].classList.contains('collapsed');
      Array.prototype.forEach.call(cards, function(c){
        if(collapse){ c.classList.add('collapsed'); } else { c.classList.remove('collapsed'); }
      });
      all.textContent = collapse ? 'Expand all sections' : 'Collapse all sections';
    });
  }
})();
"""


def html_blocks(blocks, out, uid):
    for n, block in enumerate(blocks):
        kind = block["t"]
        if kind == "p":
            out.append("<p>%s</p>" % esc(block["text"]))
        elif kind == "note":
            out.append('<div class="note %s">%s</div>' % (esc(block["level"]), esc(block["text"])))
        elif kind == "kv":
            out.append('<div class="kv">')
            for key, value in block["rows"]:
                shown = value if value not in (None, "") else UNKNOWN
                cls = "" if shown != UNKNOWN else ' style="font-style:italic"'
                out.append("<div>%s</div><div%s>%s</div>" % (esc(key), cls, esc(shown)))
            out.append("</div>")
            for note in block["notes"]:
                out.append('<div class="note">%s</div>' % esc(note))
        elif kind == "table":
            table_id = "t%d_%d" % (uid, n)
            if block["caption"]:
                out.append("<p><strong>%s</strong></p>" % esc(block["caption"]))
            if not block["rows"]:
                out.append('<p class="cap">%s</p>'
                           % esc(block["note"] or "No rows were returned by this inspection."))
                continue
            if block["note"]:
                out.append('<p class="cap">%s</p>' % esc(block["note"]))
            if len(block["rows"]) > 12:
                out.append('<input class="tsearch" type="search" data-target="%s" '
                           'placeholder="Filter %d rows\u2026" aria-label="Filter table">'
                           % (esc(table_id), len(block["rows"])))
            out.append('<div class="scroll"><table id="%s" data-sortable="1"><thead><tr>' % esc(table_id))
            for column in block["columns"]:
                out.append("<th>%s</th>" % esc(column))
            out.append("</tr></thead><tbody>")
            shown = block["rows"][:MAX_HTML_ROWS]
            for row in shown:
                out.append("<tr>")
                for value in row:
                    full = "" if value is None else str(value)
                    out.append('<td data-v="%s" title="%s">%s</td>'
                               % (esc(truncate(full)), esc(truncate(full, 800)), esc(truncate(full))))
                out.append("</tr>")
            out.append("</tbody></table></div>")
            if len(block["rows"]) > len(shown):
                out.append('<p class="cap">Showing %d of %d rows; the TXT file holds the complete list.</p>'
                           % (len(shown), len(block["rows"])))
        elif kind == "list":
            tag = "ol" if block["ordered"] else "ul"
            out.append('<%s class="tight">' % tag)
            for item in block["items"]:
                out.append("<li>%s</li>" % esc(item))
            out.append("</%s>" % tag)
        elif kind == "metrics":
            out.append('<div class="grid">')
            for label, value, sub in block["items"]:
                out.append('<div class="metric"><div class="k">%s</div><div class="v">%s</div>'
                           '<div class="s">%s</div></div>'
                           % (esc(label), esc(value), esc(sub or "")))
            out.append("</div>")
        elif kind == "bars":
            out.append(svg_bars(block["items"]))
            if block["caption"]:
                out.append('<p class="cap">%s</p>' % esc(block["caption"]))
        elif kind == "links":
            out.append('<div class="scroll"><table><thead><tr><th>Database</th><th>Report</th>'
                       '<th>Status</th></tr></thead><tbody>')
            for label, folder, status in block["items"]:
                href = quote_path(folder) + "/database_report.html"
                cls = {"OK": "ok", "PARTIAL": "warn", "FAILED": "bad"}.get(status, "")
                out.append('<tr><td data-v="%s">%s</td><td>'
                           '<a href="./%s">HTML report</a> &middot; '
                           '<a href="./%s/database_report.md">Markdown</a></td>'
                           '<td data-v="%s"><span class="badge %s">%s</span></td></tr>'
                           % (esc(label), esc(label), href, href.rsplit("/", 1)[0],
                              esc(status), cls, esc(status)))
            out.append("</tbody></table></div>")
        elif kind == "raw":
            out.append('<details class="raw"><summary>%s (verbatim TXT output)</summary><pre>%s</pre></details>'
                       % (esc(block["title"]), esc(block["text"])))
        elif kind == "code":
            out.append("<pre>%s</pre>" % esc(block["text"]))
    return out


def svg_bars(items, label_width=230, bar_width=430, row_height=24):
    """Inline SVG horizontal bar chart; only real values are plotted."""
    if not items:
        return ""
    height = len(items) * row_height + 6
    width = label_width + bar_width + 70
    top = max([value for _, value, _ in items] + [1]) or 1
    parts = ['<svg class="chart" viewBox="0 0 %d %d" preserveAspectRatio="xMinYMin meet" role="img">'
             % (width, height)]
    for index, (label, value, text) in enumerate(items):
        y = index * row_height + 6
        length = max(2, int(bar_width * (value / top))) if top else 2
        parts.append('<text x="0" y="%d">%s</text>' % (y + 13, esc(truncate(label, 30))))
        parts.append('<rect class="track" x="%d" y="%d" width="%d" height="11" rx="3"></rect>'
                     % (label_width, y + 3, bar_width))
        parts.append('<rect class="bar" x="%d" y="%d" width="%d" height="11" rx="3"></rect>'
                     % (label_width, y + 3, length))
        parts.append('<text x="%d" y="%d">%s</text>' % (label_width + bar_width + 8, y + 13, esc(text)))
    parts.append("</svg>")
    return "".join(parts)


def render_html_document(title, subtitle_html, sections, footer, toolbar_html="", summary_tables=""):
    parts = ["<!DOCTYPE html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             "<title>%s</title>" % esc(title),
             "<style>%s</style>" % CSS,
             "</head>", "<body>"]
    parts.append('<header class="top"><h1>%s</h1><div class="sub">%s</div></header>'
                 % (esc(title), subtitle_html))
    parts.append('<div class="wrap">')
    if summary_tables:
        parts.append(summary_tables)
    if toolbar_html:
        parts.append(toolbar_html)
    parts.append('<div class="layout">')
    parts.append('<nav class="toc"><strong>On this page</strong><ol>')
    for sec_id, sec_title, _ in sections:
        parts.append('<li><a href="#%s">%s</a></li>' % (esc(sec_id), esc(sec_title)))
    parts.append("</ol></nav>")
    parts.append("<main>")
    for uid, (sec_id, sec_title, blocks) in enumerate(sections):
        parts.append('<section class="card" id="%s"><h2>%s<span class="chev">\u25bc</span></h2><div class="body">'
                     % (esc(sec_id), esc(sec_title)))
        html_blocks(blocks, parts, uid)
        parts.append("</div></section>")
    parts.append("</main></div></div>")
    parts.append('<footer class="foot">%s</footer>' % footer)
    parts.append("<script>%s</script>" % JS)
    parts.append("</body></html>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# model: one inspected database
# ---------------------------------------------------------------------------
class Database:
    def __init__(self, name, path: Path):
        self.name = name
        self.path = path
        self.sets = {}        # script stem -> [ResultSet]
        self.raw = {}         # script stem -> text
        self.errors = []      # error lines found in output
        self.err_files = []   # non-empty .err siblings
        self.missing = []     # catalog scripts with no file
        self.overview = {}    # metric -> value
        self.overview_sections = {}
        self.metrics = {}
        self.warnings = []
        self.status = "FAILED"
        self.inspected_at = None

    # -- loading -----------------------------------------------------------
    def load(self):
        for stem, _ in SCRIPTS:
            txt = self.path / (stem + ".txt")
            err = self.path / (stem + ".err")
            if err.exists() and err.stat().st_size > 0:
                self.err_files.append(stem)
            if not txt.exists():
                if stem in CATALOG_SCRIPTS:
                    self.missing.append(stem)
                continue
            text = read_text(txt)
            self.raw[stem] = text
            self.sets[stem] = parse_psql(text)
            for match in ERROR_LINE_RE.finditer(text):
                line = match.group(0).strip()
                if line not in self.errors:
                    self.errors.append(line)
        self._read_overview()
        self._derive()
        return self

    def _read_overview(self):
        for result in self.sets.get("01_database_overview", []):
            if classify(result.columns) != "overview":
                continue
            for row in result.rows:
                section = result.get(row, "section")
                metric = result.get(row, "metric")
                value = result.get(row, "value")
                if not metric:
                    continue
                self.overview[metric] = value
                self.overview_sections.setdefault(section, []).append((metric, value))

    def group(self, *names):
        for name in names:
            if name in self.overview:
                return self.overview[name]
        return None

    # -- metric extraction -------------------------------------------------
    def _tables_rows(self):
        for result in self.sets.get("03_table_inspection", []):
            if classify(result.columns) == "tables":
                return result
        return None

    def _derive(self):
        g = self.group
        self.metrics["size_text"] = g("database size")
        self.metrics["size_bytes"] = as_bytes(g("database size"))
        self.metrics["schemas"] = as_int(g("schemas (user)"))
        self.metrics["tables"] = as_int(g("tables (incl. partitions)"))
        self.metrics["partitioned_parents"] = as_int(g("of which partitioned parents"))
        self.metrics["partitions"] = as_int(g("of which partitions"))
        self.metrics["views"] = as_int(g("views"))
        self.metrics["matviews"] = as_int(g("materialized views"))
        self.metrics["foreign_tables"] = as_int(g("foreign tables"))
        self.metrics["indexes"] = as_int(g("indexes"))
        self.metrics["sequences"] = as_int(g("sequences"))
        self.metrics["functions"] = as_int(g("functions"))
        self.metrics["procedures"] = as_int(g("procedures"))
        self.metrics["triggers"] = as_int(g("triggers (non-internal)"))
        self.metrics["constraints"] = as_int(g("constraints (table-level)"))
        self.metrics["types"] = as_int(g("user-defined types (enum/domain/range)"))
        self.metrics["extensions"] = as_int(g("extensions installed"))
        self.metrics["rls_policies"] = as_int(g("RLS policies"))
        self.metrics["version"] = g("version")
        self.metrics["owner"] = g("owner")
        self.metrics["encoding"] = g("encoding")
        self.metrics["collation"] = g("collation (LC_COLLATE)")
        self.metrics["ctype"] = g("ctype (LC_CTYPE)")
        self.metrics["stats_reset"] = g("statistics reset at")
        self.metrics["exact_available"] = bool(self.sets.get("08_exact_counts"))

        result = self._tables_rows()
        rows = result.rows if result else []
        if result is None:
            # the table-inspection result set is absent: totals are unknown, not zero
            self.metrics["est_rows"] = None
            self.metrics["largest_table"] = None
            self.metrics["largest_table_bytes"] = None
        else:
            top = [r for r in rows if result.get(r, "table_kind") in ("regular", "partitioned parent")]
            est = [as_int(result.get(r, "est_rows_reltuples")) for r in top]
            self.metrics["est_rows"] = sum(v for v in est if v is not None)
            largest, largest_size = None, None
            for row in top:
                size = as_bytes(result.get(row, "total_bytes"))
                if size is not None and (largest_size is None or size > largest_size):
                    largest, largest_size = result.get(row, "schema_name") + "." + result.get(row, "table_name"), size
            self.metrics["largest_table"] = largest
            self.metrics["largest_table_bytes"] = largest_size
        self._assess()

    def _assess(self):
        if not self.raw:
            self.status = "FAILED"
            self.warnings.append("No inspection output was produced for this database.")
            return
        blocking = not self.overview
        self.status = "PARTIAL" if (blocking or self.errors or self.err_files or self.missing) else "OK"

        if blocking:
            self.warnings.append("The overview output (01) is missing or unreadable, so database metrics are unavailable.")
        if self.missing:
            self.warnings.append("Missing inspection output: %s." % ", ".join(self.missing))
        if self.errors or self.err_files:
            where = ", ".join(sorted(set(self.err_files))) or "output"
            self.warnings.append("PostgreSQL reported errors during inspection (%s). Some sections are incomplete." % where)

        for rs in self.sets.get("05_index_inspection", []):
            kind = classify(rs.columns)
            if kind == "invalid_indexes" and rs.rows:
                self.warnings.append("%d invalid or not-ready index(es) found; they are maintained on writes but never used."
                                     % len(rs.rows))
            if kind == "duplicate_indexes" and rs.rows:
                self.warnings.append("%d duplicate index group(s) found; each pair is pure write overhead."
                                     % len(rs.rows))
            if kind == "unused_indexes" and rs.rows:
                self.warnings.append("%d index(es) never used since statistics were reset (candidate, not proof)."
                                     % len(rs.rows))
        for rs in self.sets.get("06_database_objects", []):
            kind = classify(rs.columns)
            if kind == "no_pk_tables" and rs.rows:
                self.warnings.append("%d table(s) have no primary key." % len(rs.rows))
            if kind == "fks" and rs.rows:
                unindexed = [r for r in rs.rows if not is_true(rs.get(r, "has_supporting_index"))]
                if unindexed:
                    self.warnings.append("%d foreign key(s) have no supporting index (slow parent deletes)."
                                         % len(unindexed))
            if kind == "views" and rs.rows:
                unpopulated = [r for r in rs.rows
                               if rs.get(r, "view_type") == "materialized view"
                               and not is_true(rs.get(r, "matview_is_populated"))]
                if unpopulated:
                    self.warnings.append("%d materialized view(s) are not populated and cannot be queried until refreshed."
                                         % len(unpopulated))
            if kind == "constraints" and rs.rows:
                not_valid = [r for r in rs.rows if not is_true(rs.get(r, "validated"))]
                if not_valid:
                    self.warnings.append("%d constraint(s) are NOT VALID: old rows were never checked." % len(not_valid))
            if kind == "sequences" and rs.rows:
                near = [r for r in rs.rows if (as_float(rs.get(r, "pct_of_range_used")) or 0) >= 80]
                if near:
                    self.warnings.append("%d sequence(s) have used 80%% or more of their range." % len(near))
        for rs in self.sets.get("07_data_statistics", []):
            if classify(rs.columns) != "volume_usage":
                continue
            never = [r for r in rs.rows if "never analyzed" in rs.get(r, "usage_status").lower()]
            if never:
                self.warnings.append("%d table(s) have never been analyzed, so row estimates are unreliable."
                                     % len(never))
            if ("never reset" in str(self.metrics.get("stats_reset", "")).lower()) and self.metrics.get("indexes"):
                self.warnings.append("Statistics have never been reset, so usage counters cover the whole database lifetime.")
        for rs in self.sets.get("03_table_inspection", []):
            if classify(rs.columns) != "tables":
                continue
            dead = [(rs.get(r, "schema_name") + "." + rs.get(r, "table_name"), as_float(rs.get(r, "dead_pct")))
                    for r in rs.rows]
            dead = [(n, p) for n, p in dead if p is not None and p >= 20]
            if dead:
                self.warnings.append("%d table(s) have 20%% or more dead rows; consider vacuuming." % len(dead))
            break
        if self.metrics.get("tables") == 0:
            self.warnings.append("The database has no user tables.")


# ---------------------------------------------------------------------------
# detail report: sections built from the model
# ---------------------------------------------------------------------------
def largest_label(metrics):
    if metrics.get("largest_table"):
        return metrics["largest_table"]
    return "(no user tables)" if metrics.get("tables") == 0 else UNKNOWN


def metric_card_items(db: Database):
    m = db.metrics
    return [
        ("Database size", m.get("size_text") or UNKNOWN, "exact (pg_database_size)"),
        ("Schemas", fmt_int(m.get("schemas")), "user schemas"),
        ("Tables", fmt_int(m.get("tables")), "incl. partitions"),
        ("Views", fmt_int(m.get("views")), "materialized: " + fmt_int(m.get("matviews"))),
        ("Indexes", fmt_int(m.get("indexes")), "exact count"),
        ("Sequences", fmt_int(m.get("sequences")), "exact count"),
        ("Functions", fmt_int(m.get("functions")), "procedures: " + fmt_int(m.get("procedures"))),
        ("Constraints", fmt_int(m.get("constraints")), "PK / FK / UNIQUE / CHECK"),
        ("Extensions", fmt_int(m.get("extensions")), "installed"),
        ("Estimated rows", fmt_int(m.get("est_rows")), "estimate (reltuples)"),
        ("Largest table", largest_label(m), fmt_bytes(m.get("largest_table_bytes"))),
        ("Inspection status", db.status, "warnings: %d" % len(db.warnings)),
    ]


def block_from_result(result: ResultSet, source: str, caption=None):
    kind = classify(result.columns)
    note = None
    if not result.rows:
        note = "Empty result. With the permissions of the connecting role this may mean 'nothing to show'."
    return b_table(result.columns, result.rows, note=note, kind=kind,
                   caption=caption or KIND_TITLES.get(kind, "Result set") + "  (" + source + ".txt)")


def raw_fallback(db: Database, stem: str, blocks):
    """If a script produced text but no parsable result set, expose it verbatim."""
    text = db.raw.get(stem, "")
    if text.strip() and not db.sets.get(stem):
        blocks.append(b_raw(SCRIPT_NAMES.get(stem, stem), text))


def detail_sections(db: Database):
    m = db.metrics
    sections = []

    # 1 -- Database overview
    blocks = [b_metrics(metric_card_items(db))]
    blocks.append(b_p("Every number below is read from the inspection output already written to this folder. "
                      "Values that could not be read are shown as %s; a real zero is shown as 0."
                      % UNKNOWN))
    for section_name in ("Identity", "Objects", "Activity"):
        rows = db.overview_sections.get(section_name)
        if rows:
            blocks.append(b_kv(rows))
    raw_fallback(db, "01_database_overview", blocks)
    sections.append(("overview", "Database Overview", blocks))

    # 2 -- Configuration and metadata
    blocks = []
    for section_name in ("Server", "Storage & locale"):
        rows = db.overview_sections.get(section_name)
        if rows:
            blocks.append(b_kv(rows))
    if not blocks:
        blocks.append(b_note("warn", "Server and locale metadata is not available for this database."))
    notes = ["Estimated rows come from the planner (reltuples) and are only refreshed by VACUUM / ANALYZE. "
             "Exact counts are produced only by the opt-in 08_exact_counts script."]
    blocks.append(b_kv([
        ("Inspection timestamp", db.inspected_at or UNKNOWN),
        ("Statistics reset at", m.get("stats_reset") or UNKNOWN),
        ("Exact row counts", "included" if m.get("exact_available") else "not run (opt-in script 08)"),
    ], notes=notes))
    sections.append(("configuration", "Database Configuration & Metadata", blocks))

    # 3 -- Schema inventory
    blocks = []
    found = False
    for result in db.sets.get("02_schema_inspection", []):
        kind = classify(result.columns)
        if kind == "schema_summary":
            found = True
            blocks.append(block_from_result(result, "02_schema_inspection", "Schema summary"))
            if result.rows:
                bars = []
                for row in result.rows[:15]:
                    name = result.get(row, "schema_name")
                    size = as_bytes(result.get(row, "total_bytes"))
                    bars.append((name, size or 0, fmt_bytes(size)))
                if bars:
                    blocks.append(b_bars(bars, "Schema size in bytes (top %d of %d)" % (len(bars), len(result.rows))))
        elif kind == "object_inventory":
            found = True
            blocks.append(block_from_result(result, "02_schema_inspection", "Object inventory (tables, views, sequences)"))
    if not found:
        blocks.append(b_note("warn", "Schema inspection output is not available."))
    raw_fallback(db, "02_schema_inspection", blocks)
    sections.append(("schemas", "Schema Inventory", blocks))

    # 4 -- Table inventory
    blocks = []
    found = False
    for result in db.sets.get("03_table_inspection", []):
        kind = classify(result.columns)
        if kind == "tables":
            found = True
            blocks.append(block_from_result(result, "03_table_inspection", "Tables (row counts are estimates)"))
        elif kind == "partition_tree":
            found = True
            blocks.append(block_from_result(result, "03_table_inspection", "Partition hierarchy"))
    if not found:
        blocks.append(b_note("warn", "Table inspection output is not available."))
    raw_fallback(db, "03_table_inspection", blocks)
    sections.append(("tables", "Table Inventory", blocks))

    # 5 -- Table size and statistics
    blocks = []
    result = db._tables_rows()
    if result and result.rows:
        rows = []
        for row in sorted(result.rows, key=lambda r: as_bytes(result.get(r, "total_bytes")) or -1, reverse=True):
            rows.append([result.get(row, c) for c in
                         ["schema_name", "table_name", "est_rows_reltuples", "est_live_rows_stats",
                          "est_dead_rows", "dead_pct", "heap_size", "indexes_size", "total_size",
                          "last_vacuum", "last_autoanalyze", "seq_scan", "idx_scan"]])
        blocks.append(b_table(
            ["schema_name", "table_name", "est_rows", "est_live", "est_dead", "dead_pct",
             "heap_size", "indexes_size", "total_size", "last_vacuum", "last_autoanalyze",
             "seq_scan", "idx_scan"],
            rows, kind="tables", caption="Size and maintenance statistics (largest first)",
            note="est_rows is an estimate (reltuples); sizes are exact."))
        bars = []
        for result_row in result.rows[:12]:
            size = as_bytes(result.get(result_row, "total_bytes"))
            name = result.get(result_row, "schema_name") + "." + result.get(result_row, "table_name")
            bars.append((name, size or 0, fmt_bytes(size)))
        if bars:
            blocks.append(b_bars(bars, "Table size in bytes (top %d)" % len(bars)))
    else:
        blocks.append(b_note("info", "No user tables were found, so there is nothing to size."))
    blocks.append(b_p("The opt-in script 08_exact_counts replaces these estimates with exact counts and "
                      "scans the tables; it is not run by default. Estimated and exact values are labelled "
                      "separately everywhere in this report."))
    if m.get("exact_available"):
        for result in db.sets.get("08_exact_counts", []):
            blocks.append(block_from_result(result, "08_exact_counts", "Exact counts (script 08 was run)"))
    if not result:
        raw_fallback(db, "03_table_inspection", blocks)
    sections.append(("sizes", "Table Size & Statistics", blocks))

    # 6 -- Column inventory
    blocks = []
    column_total = None
    for result in db.sets.get("04_column_inspection", []):
        kind = classify(result.columns)
        if kind == "columns":
            blocks.append(block_from_result(result, "04_column_inspection", "Columns"))
            column_total = len(result.rows)
        elif kind == "type_usage":
            blocks.append(block_from_result(result, "04_column_inspection", "Data type usage"))
            if result.rows:
                bars = []
                for row in result.rows[:12]:
                    bars.append((result.get(row, "data_type"), as_int(result.get(row, "column_count")) or 0,
                                 result.get(row, "column_count") + " columns"))
                blocks.append(b_bars(bars, "Most used data types"))
    if column_total is None and not blocks:
        blocks.append(b_note("warn", "Column inspection output is not available."))
    raw_fallback(db, "04_column_inspection", blocks)
    sections.append(("columns", "Column Inventory", blocks))

    # 7 -- Index inventory
    blocks = []
    found = False
    order = ["indexes", "unused_indexes", "duplicate_indexes", "invalid_indexes"]
    for wanted in order:
        for result in db.sets.get("05_index_inspection", []):
            if classify(result.columns) != wanted:
                continue
            found = True
            blocks.append(block_from_result(result, "05_index_inspection",
                                            KIND_TITLES[wanted] + " (psql: " + "05_index_inspection.txt" + ")"))
    if not found:
        blocks.append(b_note("warn", "Index inspection output is not available."))
    blocks.append(b_note("info", "An unused index is a candidate, not a verdict: counters are cumulative "
                                 "since the last statistics reset and may miss a seasonal workload."))
    raw_fallback(db, "05_index_inspection", blocks)
    sections.append(("indexes", "Index Inventory", blocks))

    # 8 -- Constraints and relationships
    blocks = []
    found = False
    for wanted in ["constraints", "fks", "no_pk_tables"]:
        for result in db.sets.get("06_database_objects", []):
            if classify(result.columns) != wanted:
                continue
            found = True
            blocks.append(block_from_result(result, "06_database_objects", KIND_TITLES[wanted]))
    if not found:
        blocks.append(b_note("warn", "Constraint output is not available."))
    sections.append(("constraints", "Constraints & Relationships", blocks))

    # 9 -- Views, functions, triggers, sequences, extensions, types, RLS
    groups = [
        ("views", "Views & Materialized Views", ["views"]),
        ("routines", "Functions & Procedures", ["routines"]),
        ("triggers", "Triggers", ["triggers"]),
        ("sequences", "Sequences", ["sequences"]),
        ("extensions", "Extensions", ["extensions"]),
        ("types-and-rls", "User-Defined Types & Row Level Security", ["types", "rls"]),
    ]
    for sec_id, sec_title, wanted_kinds in groups:
        blocks = []
        for wanted in wanted_kinds:
            for result in db.sets.get("06_database_objects", []):
                if classify(result.columns) == wanted:
                    blocks.append(block_from_result(result, "06_database_objects", KIND_TITLES[wanted]))
        if not blocks:
            blocks.append(b_note("info", "This script produced no output for this section, "
                                         "or the connecting role could not read it."))
        sections.append((sec_id, sec_title, blocks))

    # 10 -- Data statistics
    blocks = []
    found = False
    for result in db.sets.get("07_data_statistics", []):
        kind = classify(result.columns)
        if kind in ("volume_usage", "column_stats", "data_distribution"):
            found = True
            blocks.append(block_from_result(result, "07_data_statistics", KIND_TITLES[kind]))
    if not found:
        blocks.append(b_note("warn", "Data statistics output is not available."))
    blocks.append(b_note("info", "All values in this section are planner/statistics estimates, not exact counts."))
    raw_fallback(db, "07_data_statistics", blocks)
    sections.append(("statistics", "Data Statistics", blocks))

    # 11 -- Warnings and findings
    blocks = []
    if db.warnings:
        blocks.append(b_list(db.warnings, ordered=True))
    else:
        blocks.append(b_note("info", "No warnings were derived from the available output."))
    sections.append(("findings", "Warnings & Important Findings", blocks))

    # 12 -- Limitations
    blocks = []
    limitations = [
        "This report was generated from the TXT files produced by the inspection run. It did not "
        "connect to the database and did not repeat any inspection query.",
        "Row counts shown as estimates come from reltuples / n_live_tup and are only as fresh as the "
        "last VACUUM or ANALYZE. Exact counts require the opt-in 08_exact_counts script.",
        "Activity counters (inserts, updates, deletes, seq scans, index scans) are cumulative since the "
        "last statistics reset and are never a rate. PostgreSQL does not record the time of the last DML.",
        "An index with zero scans is evidence, not proof of disuse.",
        "Objects the connecting role cannot see are absent from the output, not absent from the database.",
    ]
    if db.missing:
        limitations.append("Missing inspection files for this run: " + ", ".join(db.missing) + ".")
    if db.errors:
        limitations.append("PostgreSQL error lines found in the output: " + "; ".join(db.errors[:5]) + ".")
    if db.status == "PARTIAL":
        limitations.append("This database was only partially inspected; treat the report as incomplete.")
    if db.status == "FAILED":
        limitations.append("Inspection of this database did not produce usable output.")
    blocks.append(b_list(limitations, ordered=True))
    # colour-safe: verification
    sections.append(("limitations", "Inspection Limitations", blocks))
    return sections


# ---------------------------------------------------------------------------
# rendering one database
# ---------------------------------------------------------------------------
def render_database(db: Database, config, result_log):
    title = "Database Report \u2014 " + db.name
    stamp = config["inspected_at"] or config["run_name"]
    subtitle = ("PostgreSQL database intelligence report &middot; run <span class=\"mono\">%s</span> &middot; "
                "generated %s" % (esc(config["run_name"]), esc(config["generated_at"])))
    status_class = {"OK": "ok", "PARTIAL": "warn", "FAILED": "bad"}.get(db.status, "")
    subtitle += ' &nbsp;<span class="badge %s">%s</span>' % (status_class, esc(db.status))
    footer = ("Generated by pgscout reporting engine &middot; %s &middot; source: inspection TXT output "
              "&middot; offline, single-file report" % esc(config["generated_at"]))
    db.inspected_at = config["inspected_at"]
    sections = detail_sections(db)

    md = render_markdown_document(
        title,
        ["- Run: \x60%s\x60" % config["run_name"],
         "- Inspection timestamp: %s" % (stamp if stamp else UNKNOWN),
         "- Generated: %s" % config["generated_at"],
         "- Inspection status: **%s**" % db.status,
         "- Source: TXT inspection output in this folder (no database connection was made)"],
        sections,
        "Generated by the pgscout reporting engine on %s. "
        "This report is derived from the inspection TXT files; it reconnects to nothing." % config["generated_at"])
    (db.path / "database_report.md").write_text(md, encoding="utf-8")

    html_doc = render_html_document(title, subtitle, sections, footer)
    (db.path / "database_report.html").write_text(html_doc, encoding="utf-8")
    result_log.append((db.name, db.status, len(db.warnings)))
    return len(md), len(html_doc)


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------
def server_rows(run):
    for result in run.server_tables:
        if classify(result.columns) == "server_databases":
            return result
    return None


def build_summary(run, config):
    result = server_rows(run)
    identified = result.rows if result else []
    inspected = {db.name: db for db in run.databases}
    ok = [db for db in run.databases if db.status == "OK"]
    partial = [db for db in run.databases if db.status == "PARTIAL"]
    failed = [db for db in run.databases if db.status == "FAILED"]

    total_size = sum([db.metrics.get("size_bytes") or 0 for db in run.databases])
    known_size = [db for db in run.databases if db.metrics.get("size_bytes") is not None]
    total_schemas = sum([db.metrics.get("schemas") or 0 for db in run.databases])
    total_tables = sum([db.metrics.get("tables") or 0 for db in run.databases])
    total_indexes = sum([db.metrics.get("indexes") or 0 for db in run.databases])
    total_est_rows = sum([db.metrics.get("est_rows") or 0 for db in run.databases])

    # ---- overview cards
    cards = [
        ("Databases identified", fmt_int(len(identified)) if result else UNKNOWN, "server-level catalog"),
        ("Databases inspected", fmt_int(len(run.databases)), "one folder per database"),
        ("Successful", fmt_int(len(ok)), "complete output"),
        ("Partial", fmt_int(len(partial)), "some sections missing or errors"),
        ("Failed", fmt_int(len(failed)), "no usable output"),
        ("Total size (inspected)", fmt_bytes(total_size), "sum over %d of %d databases with a readable size"
         % (len(known_size), len(run.databases))),
        ("Total schemas", fmt_int(total_schemas), "user schemas"),
        ("Total tables", fmt_int(total_tables), "incl. partitions"),
        ("Total indexes", fmt_int(total_indexes), "exact counts"),
        ("Total estimated rows", fmt_int(total_est_rows), "estimate (reltuples), partial coverage possible"),
    ]

    sections = []
    sections.append(("overview", "General Overview",
                     [b_metrics(cards),
                      b_p("Counts are summed from the per-database overview output. A database whose overview "
                          "could not be read contributes nothing and is listed as partial or failed below, so "
                          "the totals are a lower bound, never an invented number.")]))

    # ---- comparison
    columns = ["Database", "Size", "Schemas", "Tables", "Views", "Indexes", "Functions",
               "Procedures", "Est. rows", "Largest table", "Largest size", "Status"]
    rows = []
    for db in sorted(run.databases, key=lambda d: (d.metrics.get("size_bytes") or -1), reverse=True):
        m = db.metrics
        rows.append([db.name, m.get("size_text") or UNKNOWN, fmt_int(m.get("schemas")),
                     fmt_int(m.get("tables")), fmt_int(m.get("views")), fmt_int(m.get("indexes")),
                     fmt_int(m.get("functions")), fmt_int(m.get("procedures")),
                     fmt_int(m.get("est_rows")), largest_label(m),
                     fmt_bytes(m.get("largest_table_bytes")), db.status])
    comparison = b_table(columns, rows, kind="summary",
                         note="All rows come from the inspected databases. Empty cells in the source are "
                              "reported as %s, never as zero." % UNKNOWN)
    sections.append(("comparison", "Database Comparison", [comparison]))

    # ---- server catalog table
    if result:
        sections.append(("server", "Server Database Catalog",
                         [b_table(result.columns, result.rows, kind="server",
                                  caption="pg_database for the whole server (" + SERVER_FILE + ")")]))
    else:
        sections.append(("server", "Server Database Catalog",
                         [b_note("warn", SERVER_FILE + " is missing, so the server database list is unavailable.")]))

    # ---- findings
    findings = []
    measured = [db for db in run.databases if db.metrics.get("size_bytes") is not None]
    if measured:
        biggest = sorted(measured, key=lambda d: d.metrics["size_bytes"], reverse=True)[:5]
        findings.append(("Largest databases", [(d.name, d.metrics["size_bytes"], d.metrics["size_text"])
                                               for d in biggest]))
    by_tables = [db for db in run.databases if db.metrics.get("tables") is not None]
    if by_tables:
        most = sorted(by_tables, key=lambda d: d.metrics["tables"], reverse=True)[:5]
        findings.append(("Databases with the most tables", [(d.name, d.metrics["tables"],
                                                             "%d tables" % d.metrics["tables"]) for d in most]))
    biggest_tables = []
    for db in run.databases:
        rs = db._tables_rows()
        if not rs:
            continue
        for row in rs.rows:
            if rs.get(row, "table_kind") not in ("regular", "partitioned parent"):
                continue
            size = as_bytes(rs.get(row, "total_bytes"))
            if size:
                biggest_tables.append((db.name + "." + rs.get(row, "schema_name") + "." + rs.get(row, "table_name"),
                                       size, rs.get(row, "total_size")))
    biggest_tables.sort(key=lambda t: t[1], reverse=True)
    if biggest_tables:
        findings.append(("Largest tables across the server", biggest_tables[:10]))
    if by_tables:
        indexes = [db for db in run.databases if db.metrics.get("indexes") is not None]
        if indexes:
            most_idx = sorted(indexes, key=lambda d: d.metrics["indexes"], reverse=True)[:5]
            findings.append(("Databases with the most indexes",
                             [(d.name, d.metrics["indexes"], "%d indexes" % d.metrics["indexes"])
                              for d in most_idx]))

    finding_blocks = []
    for heading, items in findings:
        finding_blocks.append(b_bars([(label, value, text) for label, value, text in items], heading))
    if not finding_blocks:
        finding_blocks.append(b_note("info", "No comparable metrics were available across the inspected databases."))
    sections.append(("findings", "Important Findings", finding_blocks))

    # ---- warnings roll-up
    warn_rows = []
    for db in run.databases:
        for warning in db.warnings:
            warn_rows.append([db.name, warning])
    warn_blocks = []
    if warn_rows:
        warn_blocks.append(b_table(["Database", "Finding"], warn_rows, kind="warnings",
                                   caption="Warnings collected from every inspected database"))
    else:
        warn_blocks.append(b_note("info", "No warnings were derived for any inspected database."))
    risky = [db.name for db in run.databases if "never been analyzed" in " ".join(db.warnings)]
    if risky:
        warn_blocks.append(b_note("warn", "Databases with never-analyzed tables (unreliable estimates): "
                                          + ", ".join(risky)))
    incomplete = [db.name for db in run.databases if db.status != "OK"]
    if incomplete:
        warn_blocks.append(b_note("warn", "Databases whose inspection is incomplete: " + ", ".join(incomplete)))
    sections.append(("warnings", "Warnings & Inspection Status", warn_blocks))

    # ---- links
    link_rows = [(db.name, db.name, db.status)
                 for db in sorted(run.databases, key=lambda d: d.name.lower())]
    sections.append(("links", "Detailed Reports",
                     [b_links(link_rows),
                      b_p("Links are relative to this summary file, so the whole run folder can be moved "
                          "or archived and the links keep working.")]))

    # ---- limitations
    limitations = [
        "Database totals are lower bounds: a database whose overview output was not readable contributes nothing.",
        "Row counts are estimates (reltuples) unless the opt-in 08_exact_counts script was run.",
        "Usage counters are cumulative since each database's last statistics reset; they are not rates.",
        "Undersized or missing sections are stated explicitly; no value is fabricated.",
    ]
    unlisted = [d.name for d in run.databases if d.name not in {result.get(r, "database_name") for r in identified}] if result else []
    if unlisted:
        limitations.append("Inspected but not present in the server catalog listing: " + ", ".join(unlisted) + ".")
    if not result:
        limitations.append(SERVER_FILE + " was not readable, so the server catalog is unavailable.")
    sections.append(("limitations", "Limitations & Method", [b_list(limitations, ordered=True),
                      b_p("Method: the inspection scripts write plain TXT; this generator parses those files, "
                          "derives metrics, and renders Markdown and HTML. It never connects to PostgreSQL.")]))
    return sections, cards


def quote_path(name: str) -> str:
    from urllib.parse import quote
    return quote(name, safe="")


def render_summary(run, config):
    sections, cards = build_summary(run, config)
    title = "PGScout Executive Summary \u2014 " + config["run_name"]
    stamp = config["inspected_at"] or ""
    subtitle = ("%d databases inspected &middot; %d successful, %d partial, %d failed"
                % (len(run.databases),
                   len([d for d in run.databases if d.status == "OK"]),
                   len([d for d in run.databases if d.status == "PARTIAL"]),
                   len([d for d in run.databases if d.status == "FAILED"])))
    if stamp:
        subtitle += " &middot; inspection run " + esc(stamp)
    footer = ("Generated by the pgscout reporting engine on %s &middot; point of entry for every detailed "
              "report in this run &middot; offline" % config["generated_at"])

    md = render_markdown_document(
        title,
        ["- Run: \x60%s\x60" % config["run_name"],
         "- Inspection timestamp: %s" % (stamp or UNKNOWN),
         "- Generated: %s" % config["generated_at"],
         "- Databases inspected: %d" % len(run.databases)],
        sections,
        "Generated by the pgscout reporting engine on %s." % config["generated_at"])
    (run.dir / "summary.md").write_text(md, encoding="utf-8")

    toolbar = ('<div class="toolbar"><button id="toggle-all" type="button">Collapse all sections</button>'
               '<span class="badge">%d databases</span>'
               '<span class="badge ok">%d OK</span><span class="badge warn">%d partial</span>'
               '<span class="badge bad">%d failed</span></div>'
               % (len(run.databases),
                  len([d for d in run.databases if d.status == "OK"]),
                  len([d for d in run.databases if d.status == "PARTIAL"]),
                  len([d for d in run.databases if d.status == "FAILED"])))
    html_doc = render_html_document(title, subtitle, sections, footer, toolbar_html=toolbar)
    (run.dir / "summary.html").write_text(html_doc, encoding="utf-8")
    return len(md), len(html_doc)


# ---------------------------------------------------------------------------
# run discovery and entry point
# ---------------------------------------------------------------------------
class Run:
    def __init__(self, run_dir: Path):
        self.dir = run_dir
        self.name = run_dir.name
        self.server_tables = parse_psql(read_text(run_dir / SERVER_FILE))
        self.databases = []
        for child in sorted(run_dir.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir():
                self.databases.append(Database(child.name, child))


def newest_run(reports_root: Path):
    if not reports_root.is_dir():
        return None
    candidates = [p for p in reports_root.iterdir() if p.is_dir() and p.name.startswith("pgscout_")]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Render pgscout Markdown/HTML reports from an existing inspection run.")
    parser.add_argument("run_dir", nargs="?", help="reports/pgscout_YYYYMMDD_HHMMSS (default: newest)")
    parser.add_argument("--reports-root", default="reports", help="where to look for the newest run")
    parser.add_argument("--only", choices=["all", "summary", "databases"], default="all",
                        help="render everything (default), only the summary, or only the detail reports")
    args = parser.parse_args(argv)

    if args.run_dir:
        run_dir = Path(args.run_dir)
    else:
        run_dir = newest_run(Path(args.reports_root))
    if not run_dir or not run_dir.is_dir():
        print("pgscout report: no inspection run found (looked at %r)." % (args.run_dir or args.reports_root),
              file=sys.stderr)
        return 2

    config = {
        "run_name": run_dir.name,
        "inspected_at": (parse_run_stamp(run_dir.name).strftime("%Y-%m-%d %H:%M:%S")
                         if parse_run_stamp(run_dir.name) else None),
        "generated_at": _dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z"),
    }

    run = Run(run_dir)
    failures = []
    if args.only in ("all", "databases"):
        for db in run.databases:
            try:
                db.load()
            except Exception as exc:                      # one bad folder must not stop the rest
                db.status = "FAILED"
                db.warnings.append("Report data could not be read: %s" % exc)
                failures.append((db.name, "load: %s" % exc))
                continue
            try:
                render_database(db, config, [])
            except Exception as exc:
                failures.append((db.name, "render: %s" % exc))
                print("pgscout report: %s report failed: %s" % (db.name, exc), file=sys.stderr)

    if args.only in ("all", "summary"):
        for db in run.databases:
            if not db.raw:
                try:
                    db.load()
                except Exception:
                    db.status = "FAILED"
        try:
            render_summary(run, config)
        except Exception as exc:
            failures.append(("summary", str(exc)))
            print("pgscout report: summary failed: %s" % exc, file=sys.stderr)

    written = sorted(p.relative_to(run_dir).as_posix()
                     for p in run_dir.rglob("*.md") if p.name in ("summary.md", "database_report.md"))
    written += sorted(p.relative_to(run_dir).as_posix()
                      for p in run_dir.rglob("*.html") if p.name in ("summary.html", "database_report.html"))
    print("pgscout report: %d databases, %d report files written to %s" %
          (len(run.databases), len(written), run_dir))
    for path in written:
        print("  " + path)
    if failures:
        print("pgscout report: %d failure(s):" % len(failures), file=sys.stderr)
        for name, why in failures:
            print("  %s: %s" % (name, why), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
