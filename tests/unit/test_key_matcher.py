"""Unit tests for the pure prefix-match logic."""

from __future__ import annotations

from boomi_keyfinder.analyzers.key_matcher import (
    MASK,
    allowed_statuses,
    key_status,
    mask_key,
    match_prefix,
    normalize,
)

PREFIX = "ab12x"

APPS = {
    "app-acme": {
        "applicationId": "app-acme",
        "applicationName": "acme_hr_system",
        "companyName": "Acme Corp",
    },
    "app-globex": {
        "applicationId": "app-globex",
        "applicationName": "globex_crm",
        "companyName": "Globex Inc",
    },
}


def _key(key, app_id="app-acme", *, enabled=True, deleted=False):
    return {
        "key": key,
        "applicationId": app_id,
        "apiId": "api-aaa",
        "planId": "plan-bronze",
        "environmentId": "env-test",
        "enabled": enabled,
        "deleted": deleted,
        "generatedBy": "alice@acme.example",
        "generatedAt": "2025-01-15T09:00:00Z",
    }


PLANS = {"plan-bronze": "Bronze", "plan-silver": "Silver"}
ENVIRONMENTS = {"env-test": "Test Environment", "env-prod": "Production Environment"}
APIS = {"api-aaa": {"name": "Acme Orders API", "published_name": "Acme Orders Public"}}


def test_allowed_statuses_active_only_default():
    assert allowed_statuses() == {"active"}


def test_allowed_statuses_widen():
    assert allowed_statuses(include_disabled=True) == {"active", "disabled"}
    assert allowed_statuses(include_deleted=True) == {"active", "deleted"}
    assert allowed_statuses(True, True) == {"active", "disabled", "deleted"}


def test_key_status_derivation():
    assert key_status(_key("k", enabled=True, deleted=False)) == "active"
    assert key_status(_key("k", enabled=False, deleted=False)) == "disabled"
    assert key_status(_key("k", enabled=True, deleted=True)) == "deleted"
    assert key_status(_key("k", enabled=False, deleted=True)) == "deleted"


def test_key_status_handles_string_booleans():
    assert key_status({"key": "k", "enabled": "false", "deleted": "false"}) == "disabled"
    assert key_status({"key": "k", "enabled": "true", "deleted": "true"}) == "deleted"


def test_active_only_filter_by_default():
    records = [
        _key("ab12xAAAA", enabled=True, deleted=False),
        _key("ab12xBBBB", enabled=False, deleted=False),
        _key("ab12xCCCC", enabled=True, deleted=True),
    ]
    rows = match_prefix(records, PREFIX, APPS)
    assert [r["status"] for r in rows] == ["Active"]


def test_prefix_matches_correct_application():
    records = [
        _key("ab12xMATCH", app_id="app-acme"),
        _key("zz99yOTHER", app_id="app-globex"),
    ]
    rows = match_prefix(records, PREFIX, APPS)
    assert len(rows) == 1
    assert rows[0]["application"] == "acme_hr_system"


def test_multiple_matches_active_ranked_first():
    records = [
        _key("ab12xDISA", enabled=False, deleted=False),
        _key("ab12xACTV", enabled=True, deleted=False),
        _key("ab12xDELE", enabled=True, deleted=True),
    ]
    rows = match_prefix(records, PREFIX, APPS, include_disabled=True, include_deleted=True)
    assert [r["status"] for r in rows] == ["Active", "Disabled", "Deleted"]


def test_no_match_returns_empty_list():
    records = [_key("zz99yNOPE")]
    assert match_prefix(records, PREFIX, APPS) == []


def test_include_disabled_widens():
    records = [
        _key("ab12xAAAA", enabled=True, deleted=False),
        _key("ab12xBBBB", enabled=False, deleted=False),
    ]
    assert len(match_prefix(records, PREFIX, APPS)) == 1
    assert len(match_prefix(records, PREFIX, APPS, include_disabled=True)) == 2


def test_include_deleted_widens():
    records = [
        _key("ab12xAAAA", enabled=True, deleted=False),
        _key("ab12xCCCC", enabled=True, deleted=True),
    ]
    assert len(match_prefix(records, PREFIX, APPS)) == 1
    assert len(match_prefix(records, PREFIX, APPS, include_deleted=True)) == 2


def test_unresolved_application_falls_back_to_placeholder():
    records = [_key("ab12xORPHAN", app_id="app-missing")]
    rows = match_prefix(records, PREFIX, APPS)
    assert rows[0]["application"] == "(unknown application)"


def test_mask_key_always_prefix_plus_ten_bullets():
    assert mask_key("ab12xVERYLONGKEYVALUE") == "ab12x" + MASK
    assert mask_key("ab12xVERYLONGKEYVALUE").count("•") == 10
    # Short or empty keys still render a 10-bullet mask.
    assert mask_key("") == MASK
    assert mask_key(None) == MASK


def test_normalize_never_carries_raw_key():
    row = normalize(_key("ab12xSECRETKEYVALUE"), APPS["app-acme"])
    assert "ab12xSECRETKEYVALUE" not in str(row)
    assert row["key_preview"] == "ab12x" + MASK


def test_normalize_includes_enrichment_fields():
    row = normalize(
        _key("ab12xKEY"),
        APPS["app-acme"],
        plan_name="Bronze",
        environment_name="Test Environment",
        api={"name": "Acme Orders API", "published_name": "Acme Orders Public"},
    )
    assert row["plan"] == "Bronze"
    assert row["environment"] == "Test Environment"
    assert row["api_name"] == "Acme Orders API"
    assert row["api_published_name"] == "Acme Orders Public"


def test_normalize_enrichment_defaults_to_dash():
    row = normalize(_key("ab12xKEY"), APPS["app-acme"])
    assert row["plan"] == "—"
    assert row["environment"] == "—"
    assert row["api_name"] == "—"
    assert row["api_published_name"] == "—"


def test_match_prefix_resolves_enrichment_lookups():
    records = [_key("ab12xMATCH")]
    rows = match_prefix(
        records,
        PREFIX,
        APPS,
        plans=PLANS,
        environments=ENVIRONMENTS,
        apis=APIS,
    )
    assert rows[0]["plan"] == "Bronze"
    assert rows[0]["environment"] == "Test Environment"
    assert rows[0]["api_name"] == "Acme Orders API"
    assert rows[0]["api_published_name"] == "Acme Orders Public"
