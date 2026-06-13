"""Unit tests for the find command: validation fires before any API call."""

from __future__ import annotations

import pytest
import typer

from boomi_keyfinder.commands import validate_options, validate_prefix
from boomi_keyfinder.commands.find import collect_matches


def test_prefix_too_short_rejected():
    with pytest.raises(typer.BadParameter) as exc:
        validate_prefix("ab1")
    assert "exactly 5 characters" in str(exc.value)


def test_prefix_too_long_rejected():
    with pytest.raises(typer.BadParameter) as exc:
        validate_prefix("ab12xy")
    assert "exactly 5 characters" in str(exc.value)


def test_non_alphanumeric_prefix_rejected():
    with pytest.raises(typer.BadParameter) as exc:
        validate_prefix("ab!2x")
    assert "alphanumeric" in str(exc.value)


def test_valid_prefix_passes_validation():
    assert validate_prefix("ab12x") is None


def _ok_opts(**overrides):
    opts = {"delay": 0.1, "workers": 4, "max_records": 0, "fmt": "table"}
    opts.update(overrides)
    return opts


def test_negative_delay_rejected():
    """A negative --delay must be rejected up front, not crash inside time.sleep (P-3)."""
    with pytest.raises(typer.BadParameter) as exc:
        validate_options(**_ok_opts(delay=-1))
    assert "--delay" in str(exc.value)


def test_excessive_workers_rejected():
    with pytest.raises(typer.BadParameter) as exc:
        validate_options(**_ok_opts(workers=100000))
    assert "--workers" in str(exc.value)


def test_zero_workers_rejected():
    with pytest.raises(typer.BadParameter):
        validate_options(**_ok_opts(workers=0))


def test_negative_max_records_rejected():
    with pytest.raises(typer.BadParameter) as exc:
        validate_options(**_ok_opts(max_records=-1))
    assert "--max-records" in str(exc.value)


def test_unknown_format_rejected():
    with pytest.raises(typer.BadParameter) as exc:
        validate_options(**_ok_opts(fmt="xml"))
    assert "--format" in str(exc.value)


def test_valid_options_pass():
    assert validate_options(**_ok_opts()) is None
    # workers=None (use default) is allowed.
    assert validate_options(**_ok_opts(workers=None)) is None


def test_collect_matches_active_only(fake_client_factory):
    client = fake_client_factory()
    rows = collect_matches(client, "ab12x")
    assert client.query_calls == 1
    assert client.resolve_calls == 1
    assert client.requested_prefix == "ab12x"
    # Two active keys share the ab12x prefix → acme + globex, ranked active.
    assert {r["application"] for r in rows} == {"acme_hr_system", "globex_crm"}
    assert all(r["_status"] == "active" for r in rows)


def test_collect_matches_only_resolves_matched_applications(fake_client_factory):
    client = fake_client_factory()
    collect_matches(client, "qw45r")
    # qw45r matches one key owned by app-globex only.
    assert client.requested_app_ids == ["app-globex"]


def test_collect_matches_include_disabled(fake_client_factory):
    client = fake_client_factory()
    rows = collect_matches(client, "zz99y", include_disabled=True)
    assert [r["_status"] for r in rows] == ["disabled"]
    assert rows[0]["application"] == "initech_payroll"


def test_collect_matches_disabled_hidden_by_default(fake_client_factory):
    client = fake_client_factory()
    assert collect_matches(client, "zz99y") == []


def test_collect_matches_include_deleted(fake_client_factory):
    client = fake_client_factory()
    rows = collect_matches(client, "dd00z", include_deleted=True)
    assert [r["_status"] for r in rows] == ["deleted"]
    assert rows[0]["application"] == "acme_hr_system"


def test_collect_matches_no_match(fake_client_factory):
    client = fake_client_factory()
    assert collect_matches(client, "zzzzz") == []


def test_collect_matches_includes_enrichment_columns(fake_client_factory):
    client = fake_client_factory()
    rows = collect_matches(client, "qw45r")
    row = rows[0]
    assert row["plan"] == "Silver"
    assert row["environment"] == "Production Environment"
    assert row["api_name"] == "Globex CRM API"
    assert row["api_published_name"] == "Globex CRM Public"
