"""The ``find`` command — the only command.

Given a 5-character key prefix, find which application owns an APIM API key
whose ``key`` starts with that prefix. Uses the API Management API (see
client.py): Phase 1 queries APIKey records with a server-side ``key LIKE``
prefix filter, Phase 2 resolves the owning applications by id (concurrently),
then the matcher does the client-side prefix match + status filtering.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer

from ..analyzers.key_matcher import NO_MATCH_TIP, match_prefix
from ..client import err_console
from . import build_client, emit, keyfinder_command, validate_options, validate_prefix


def _application_id(record: dict) -> str | None:
    lowered = {k.lower(): v for k, v in record.items()}
    value = lowered.get("applicationid") or lowered.get("application_id")
    return str(value) if value else None


def _field(record: dict, *names: str) -> str | None:
    lowered = {k.lower(): v for k, v in record.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value:
            return str(value)
    return None


def _distinct(records: list[dict], *names: str) -> list[str]:
    ids = (_field(r, *names) for r in records)
    return list(dict.fromkeys(i for i in ids if i))


def collect_matches(
    client: Any,
    prefix: str,
    *,
    include_disabled: bool = False,
    include_deleted: bool = False,
    max_records: int = 0,
) -> list[dict]:
    """Run both phases and return matched, normalized rows.

    Pure-ish: takes a client (real or fake), returns rows. The command wrapper
    handles validation, output, and exit codes.
    """
    # Phase 1: server-side key-prefix query (each record already carries the key).
    keys = client.query_api_keys(prefix, max_records=max_records)
    # Phase 2: resolve the distinct owning applications for human-readable names.
    app_ids = [aid for aid in (_application_id(r) for r in keys) if aid]
    applications = client.fetch_applications(app_ids, show_progress=True)
    # Phase 3 (enrichment, best-effort): resolve plan, environment, and API
    # names for the keys. Each resolver is a no-op when its ids are absent.
    plans = client.fetch_plans(_distinct(keys, "planId"), show_progress=True)
    environments = client.fetch_environments(_distinct(keys, "environmentId"), show_progress=True)
    apis = client.fetch_apis(_distinct(keys, "apiId"), show_progress=True)
    return match_prefix(
        keys,
        prefix,
        applications,
        plans=plans,
        environments=environments,
        apis=apis,
        include_disabled=include_disabled,
        include_deleted=include_deleted,
    )


@keyfinder_command
def find(
    key_prefix: str = typer.Option(..., "--key-prefix", help="First 5 characters of the API key"),
    include_disabled: bool = typer.Option(
        False, "--include-disabled", help="Also search disabled API keys"
    ),
    include_deleted: bool = typer.Option(
        False, "--include-deleted", help="Also search deleted API keys"
    ),
    workers: int | None = typer.Option(
        None, "--workers", help="Concurrent application-resolve workers (default: 4)"
    ),
    delay: float = typer.Option(0.1, "--delay", help="Seconds between API calls per worker"),
    max_records: int = typer.Option(0, "--max-records", help="Safety cap (0 = unlimited)"),
    fmt: str = typer.Option("table", "--format", help="table | json | csv"),
    output: Path | None = typer.Option(None, "--output", help="Write csv/json to file"),
    force: bool = typer.Option(False, "--force", help="Overwrite output file without asking"),
) -> None:
    """Find the application owning an APIM API key by key prefix."""
    # Fail fast: validate BEFORE any network activity (zero API calls on a bad
    # prefix). Validation lives in cli/commands, never after Phase 1.
    validate_prefix(key_prefix)
    validate_options(delay=delay, workers=workers, max_records=max_records, fmt=fmt)

    with build_client(delay=delay, workers=workers, fmt=fmt, output=output) as client:
        rows = collect_matches(
            client,
            key_prefix,
            include_disabled=include_disabled,
            include_deleted=include_deleted,
            max_records=max_records,
        )

    if not rows:
        err_console.print(f"✗ No active API keys found matching prefix: {key_prefix}")
        if not (include_disabled and include_deleted):
            err_console.print(NO_MATCH_TIP)
        raise typer.Exit(0)

    emit(rows, fmt, output, force, title="APIM key matches")
    active = sum(1 for r in rows if r.get("_status") == "active")
    summary = f"✓ {len(rows)} match{'es' if len(rows) != 1 else ''} found"
    if active != len(rows):
        summary += f" ({active} active)"
    err_console.print(f"{summary}.")

