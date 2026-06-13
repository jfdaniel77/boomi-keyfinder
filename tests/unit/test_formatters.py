"""Unit tests for output formatters (table colors, json, csv, masking)."""

from __future__ import annotations

import csv
import io
import json

from boomi_keyfinder.formatters import build_table, render, to_csv, to_json

ROWS = [
    {
        "application": "acme_hr_system",
        "key_preview": "ab12x••••••••••",
        "status": "Active",
        "api_name": "Acme Orders API",
        "api_published_name": "Acme Orders Public",
        "environment": "Test Environment",
        "plan": "Bronze",
        "company": "Acme Corp",
        "generated_by": "alice@acme.example",
        "generated_at": "2025-01-15T09:00:00Z",
        "_status": "active",
    },
    {
        "application": "globex_crm",
        "key_preview": "ab12x••••••••••",
        "status": "Disabled",
        "api_name": "Globex CRM API",
        "api_published_name": "Globex CRM Public",
        "environment": "Production Environment",
        "plan": "Silver",
        "company": "Globex Inc",
        "generated_by": "bob@globex.example",
        "generated_at": "2025-02-20T10:30:00Z",
        "_status": "disabled",
    },
    {
        "application": "initech_payroll",
        "key_preview": "ab12x••••••••••",
        "status": "Deleted",
        "api_name": "Initech Payroll API",
        "api_published_name": "Initech Payroll Public",
        "environment": "Test Environment",
        "plan": "Bronze",
        "company": "Initech LLC",
        "generated_by": "carol@initech.example",
        "generated_at": "2024-06-01T12:00:00Z",
        "_status": "deleted",
    },
]


def test_table_status_colors():
    table = build_table(ROWS)
    styles = [row.style for row in table.rows]
    assert styles == ["green", "yellow", "red"]


def test_json_is_valid_and_drops_internal_fields():
    parsed = json.loads(to_json(ROWS))
    assert isinstance(parsed, list) and len(parsed) == 3
    assert all("_status" not in row for row in parsed)
    assert parsed[0]["application"] == "acme_hr_system"


def test_csv_headers_and_masked_keys():
    reader = list(csv.reader(io.StringIO(to_csv(ROWS))))
    assert reader[0] == [
        "Application",
        "Key Preview",
        "Status",
        "API Name",
        "API Published Name",
        "Environment",
        "Plan",
        "Company",
        "Generated At",
    ]
    assert reader[1][1] == "ab12x••••••••••"


def test_no_raw_key_leaks_in_any_format():
    # Even if a raw key somehow reaches the row, the formatter only emits the
    # documented columns — there is no key column.
    rows = [{**ROWS[0], "key": "ab12xRAWSECRETVALUE"}]
    assert "ab12xRAWSECRETVALUE" not in to_json(rows)
    assert "ab12xRAWSECRETVALUE" not in to_csv(rows)


def test_generated_by_email_never_in_output():
    # generated_by (real user emails) is never a documented column, so even when
    # present on the row it must not appear in any output format (L-3).
    for email in ("alice@acme.example", "bob@globex.example", "carol@initech.example"):
        assert email not in to_json(ROWS)
        assert email not in to_csv(ROWS)


def test_csv_strips_control_characters():
    """Raw control bytes (terminal-injection vector) are stripped from CSV (P-2)."""
    rows = [{**ROWS[0], "application": "acme\x1b[2Jcorp", "company": "bel\x07co"}]
    out = to_csv(rows)
    assert "\x1b" not in out
    assert "\x07" not in out
    assert "acme[2Jcorp" in out


def test_csv_neutralizes_formula_injection():
    """A cell starting with a formula trigger is prefixed with a quote (P-2)."""
    rows = [
        {**ROWS[0], "application": "=HYPERLINK(\"http://evil\")"},
        {**ROWS[1], "company": "+1+1"},
        {**ROWS[2], "application": "-2+3"},
    ]
    reader = list(csv.reader(io.StringIO(to_csv(rows))))
    assert reader[1][0].startswith("'=")
    # Company is column index 7.
    assert reader[2][7].startswith("'+")
    assert reader[3][0].startswith("'-")




def test_render_json_writes_to_stdout(capsys):
    render(ROWS, "json")
    captured = capsys.readouterr()
    assert json.loads(captured.out)  # parseable JSON on stdout
    assert captured.err == ""  # nothing on stderr from the formatter
