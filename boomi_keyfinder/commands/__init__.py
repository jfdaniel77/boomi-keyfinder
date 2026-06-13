"""Shared helpers for keyfinder commands.

Commands resolve config, build the client, and emit results here; the pure
prefix-match logic lives in boomi_keyfinder.analyzers.key_matcher.
"""

from __future__ import annotations

import functools
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import typer

from .. import formatters
from ..analyzers.key_matcher import PREFIX_LENGTH
from ..client import MAX_WORKERS, BoomiAPIError, BoomiClient, err_console
from ..config import (
    DEFAULT_MAX_RETRIES,
    ENV_MAX_RETRIES,
    ConfigError,
    load_config,
    permission_warning,
)

_ALNUM = re.compile(r"^[A-Za-z0-9]+$")


def keyfinder_command(fn: Callable) -> Callable:
    """Convert internal errors into human-readable messages + exit code 1."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (ConfigError, BoomiAPIError) as exc:
            err_console.print(str(exc))
            raise typer.Exit(1) from exc

    return wrapper


def validate_prefix(prefix: str) -> None:
    """Fail fast on a bad prefix BEFORE any network activity.

    A bad input should fail within milliseconds, not after a 30-second fetch.
    Raises typer.BadParameter so the message is shown and the command aborts
    with a non-zero exit code and zero API calls made.
    """
    if len(prefix) != PREFIX_LENGTH:
        raise typer.BadParameter(
            f"❌ Prefix must be exactly {PREFIX_LENGTH} characters. Got: {len(prefix)}"
        )
    if not _ALNUM.match(prefix):
        raise typer.BadParameter(f"❌ Prefix must be alphanumeric only. Got: {prefix}")


def validate_options(
    *, delay: float, workers: int | None, max_records: int, fmt: str
) -> None:
    """Validate numeric/choice flags BEFORE any network activity.

    Catches the inputs that would otherwise crash mid-run (a negative --delay
    raises deep inside time.sleep with a traceback) or cause harm (a huge
    --workers floods the API). Raises typer.BadParameter so the message is shown
    and the command exits non-zero with zero API calls made.
    """
    if fmt not in formatters.FORMATS:
        raise typer.BadParameter(
            f"❌ Invalid --format: {fmt!r}. Choose from: {', '.join(formatters.FORMATS)}"
        )
    if delay < 0:
        raise typer.BadParameter(f"❌ --delay must be >= 0. Got: {delay}")
    if workers is not None and not (1 <= workers <= MAX_WORKERS):
        raise typer.BadParameter(
            f"❌ --workers must be between 1 and {MAX_WORKERS}. Got: {workers}"
        )
    if max_records < 0:
        raise typer.BadParameter(
            f"❌ --max-records must be >= 0 (0 = unlimited). Got: {max_records}"
        )


def _max_retries() -> int:
    raw = os.environ.get(ENV_MAX_RETRIES)
    if raw and raw.isdigit():
        return int(raw)
    return DEFAULT_MAX_RETRIES


def build_client(
    *,
    delay: float = 0.1,
    workers: int | None = None,
    fmt: str = "table",
    output: Path | None = None,
) -> BoomiClient:
    config = load_config(workers=workers)
    warning = permission_warning()
    if warning:
        err_console.print(warning)
    # Progress (stderr) stays on for table mode and whenever --output writes
    # the report to a file (then stdout is not the result stream). It is the
    # ONE exception to "always visible": piping json/csv to stdout must stay
    # clean. Phase 2's progress bar is shown regardless (see find.py).
    show_progress = fmt == "table" or output is not None
    return BoomiClient(
        config,
        delay=delay,
        workers=config.workers,
        show_progress=show_progress,
        max_retries=_max_retries(),
    )


def emit(
    rows: list[dict],
    fmt: str,
    output: Path | None,
    force: bool,
    title: str | None = None,
) -> None:
    """Render rows to stdout, or to a file when --output is given."""
    if output is not None:
        content = formatters.to_json(rows) if fmt == "json" else formatters.to_csv(rows)
        formatters.write_output(content, output, force=force)
        return
    formatters.render(rows, fmt, title=title)
