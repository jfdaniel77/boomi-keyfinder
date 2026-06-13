"""Output rendering: Rich table (default), JSON, and CSV.

Results go to stdout; spinners/progress bars live on stderr (in the client),
so ``--format json`` / ``--format csv`` produce clean, pipeable stdout.

Keys are already masked into ``key_preview`` by the analyzer, but this module
is the last line of defence: it only ever emits the documented display columns
and drops any internal/underscore-prefixed fields, so a raw apiKey can never
reach table, JSON, or CSV output.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from rich.console import Console
from rich.prompt import Confirm
from rich.table import Table

console = Console()
err_console = Console(stderr=True)

FORMATS = ("table", "json", "csv")

# Display column order and the row keys they map to.
COLUMNS = (
    ("Application", "application"),
    ("Key Preview", "key_preview"),
    ("Status", "status"),
    ("API Name", "api_name"),
    ("API Published Name", "api_published_name"),
    ("Environment", "environment"),
    ("Plan", "plan"),
    ("Company", "company"),
    ("Generated At", "generated_at"),
)

STATUS_STYLES = {
    "active": "green",
    "disabled": "yellow",
    "deleted": "red",
}


def _public(row: dict) -> dict:
    """Project a row onto the documented display columns only.

    This is the last line of defence: even if a raw apiKey (or any other
    field) is present on the row, only the documented columns are ever
    emitted, so a full key can never leak into JSON/CSV output.
    """
    return {key: row.get(key, "") for _, key in COLUMNS}


def to_json(rows: list[dict]) -> str:
    # ensure_ascii=False keeps the bullet mask (•) readable instead of \u2022.
    return json.dumps([_public(r) for r in rows], indent=2, default=str, ensure_ascii=False)


def _csv_cell(value: object) -> str:
    """Sanitize a value before it is written to a CSV cell.

    Server-controlled fields (application/company names) are otherwise written
    verbatim, which enables two attacks when the file is later opened:

    * terminal injection — raw control bytes (ESC/BEL/CSI) execute escape
      sequences when the file is ``cat``-ed; we strip all control characters.
    * spreadsheet formula injection — a cell starting with ``= + - @`` is
      executed as a formula by Excel/Sheets; we prefix such cells with a
      single quote so they render as literal text.
    """
    text = "".join(ch for ch in str(value) if ch >= " " and ch != "\x7f")
    if text and text[0] in ("=", "+", "-", "@"):
        text = "'" + text
    return text


def to_csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([header for header, _ in COLUMNS])
    for row in rows:
        writer.writerow([_csv_cell(row.get(key, "")) for _, key in COLUMNS])
    return buffer.getvalue()


def build_table(rows: list[dict], title: str | None = None) -> Table:
    table = Table(title=title, expand=False)
    for header, _ in COLUMNS:
        table.add_column(header)
    for row in rows:
        style = STATUS_STYLES.get(str(row.get("status", "")).lower())
        table.add_row(*(str(row.get(key, "")) for _, key in COLUMNS), style=style)
    return table


def render(rows: list[dict], fmt: str = "table", title: str | None = None) -> str | None:
    """Render to stdout. Returns the raw string for json/csv (None for table)."""
    if fmt == "json":
        content = to_json(rows)
        print(content)
        return content
    if fmt == "csv":
        content = to_csv(rows)
        print(content, end="")
        return content
    console.print(build_table(rows, title=title))
    return None


def write_output(content: str, path: Path, force: bool = False) -> bool:
    """Write content to path, prompting before overwriting unless --force."""
    if path.exists() and not force:
        if not Confirm.ask(f"⚠️  File {path.name} exists. Overwrite?", default=False):
            err_console.print("Aborted — no file written.")
            return False
    path.write_text(content)
    err_console.print(f"✅ Wrote {path}")
    return True
