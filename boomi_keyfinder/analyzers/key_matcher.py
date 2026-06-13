"""Prefix-match logic for APIM API keys.

Pure functions only: this module never calls the API or imports the client/CLI.
It takes plain ApiKey records (Phase 1) plus a resolved application lookup
(Phase 2) and returns matched, normalized rows ready for the formatters.

Boomi APIM has no active/expired/suspended status field. An API key's state is
derived from two booleans on the record:

* ``deleted=True``                -> "deleted"
* ``enabled=False`` (not deleted) -> "disabled"
* otherwise                       -> "active"

Key masking is enforced here AND in the formatters — a full key must never
reach any output. Masking is a fixed prefix + exactly 10 bullets regardless of
the real key length, so the rendered preview never hints at the key's size.
"""

from __future__ import annotations

from typing import Any

PREFIX_LENGTH = 5
MASK_BULLETS = 10
MASK = "•" * MASK_BULLETS

STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"
STATUS_DELETED = "deleted"

# Order used to rank matches: active first, then disabled, then deleted.
_STATUS_RANK = {STATUS_ACTIVE: 0, STATUS_DISABLED: 1, STATUS_DELETED: 2}

NO_MATCH_TIP = "   Tip: try --include-disabled or --include-deleted to widen search"


def allowed_statuses(include_disabled: bool = False, include_deleted: bool = False) -> set[str]:
    """The API-key states to search. Active-only by default."""
    statuses = {STATUS_ACTIVE}
    if include_disabled:
        statuses.add(STATUS_DISABLED)
    if include_deleted:
        statuses.add(STATUS_DELETED)
    return statuses


def mask_key(api_key: str | None, prefix_length: int = PREFIX_LENGTH) -> str:
    """Mask a key as ``<prefix>••••••••••`` (fixed 10 bullets, any key length)."""
    if not api_key:
        return MASK
    return api_key[:prefix_length] + MASK


def _first(record: dict, *keys: str) -> Any:
    """Return the first present, non-empty value among ``keys`` (case-tolerant)."""
    lowered = {k.lower(): v for k, v in record.items()}
    for key in keys:
        value = lowered.get(key.lower())
        if value not in (None, ""):
            return value
    return None


def _as_bool(value: Any) -> bool:
    """Coerce a Boomi boolean (true/false, or the strings "true"/"false")."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


def _key_of(record: dict) -> str:
    return str(_first(record, "key", "apiKey", "api_key") or "")


def key_status(record: dict) -> str:
    """Derive the API key state from its ``deleted`` / ``enabled`` flags."""
    if _as_bool(_first(record, "deleted")):
        return STATUS_DELETED
    if not _as_bool(record.get("enabled", True)):
        return STATUS_DISABLED
    return STATUS_ACTIVE


def normalize(
    key_record: dict,
    application: dict | None = None,
    *,
    plan_name: str | None = None,
    environment_name: str | None = None,
    api: dict | None = None,
) -> dict:
    """Build a display row from an ApiKey record + its resolved lookups.

    The full key is read here but is masked immediately into ``key_preview`` —
    the raw value is never carried forward on the normalized row. ``application``
    resolves the owning app; ``plan_name``/``environment_name`` resolve the plan
    and environment; ``api`` is ``{name, published_name}`` for the API component.
    """
    application = application or {}
    api = api or {}
    status = key_status(key_record)
    # ``generatedBy`` (the real user email that created the key) is deliberately
    # NOT copied onto the row — it is never displayed, so keeping it out avoids
    # holding PII in memory or risking it leaking into a future output column.
    return {
        "application": _first(application, "applicationName", "application", "name")
        or "(unknown application)",
        "key_preview": mask_key(_key_of(key_record)),
        "status": status.capitalize(),
        "api_name": _first(api, "name", "apiName") or "—",
        "api_published_name": _first(api, "published_name", "publishedName", "title") or "—",
        "environment": environment_name or "—",
        "plan": plan_name or "—",
        "company": _first(application, "companyName", "company") or "—",
        "generated_at": _first(key_record, "generatedAt", "createdAt", "dateGenerated") or "—",
        # Internal: kept for ranking/summary, not displayed by formatters.
        "_status": status,
    }


def match_prefix(
    key_records: list[dict],
    prefix: str,
    applications: dict[str, dict] | None = None,
    *,
    plans: dict[str, str] | None = None,
    environments: dict[str, str] | None = None,
    apis: dict[str, dict] | None = None,
    include_disabled: bool = False,
    include_deleted: bool = False,
) -> list[dict]:
    """Return normalized rows whose key starts with ``prefix``.

    Active-only by default; --include-disabled / --include-deleted widen the
    accepted states. ``applications`` maps applicationId -> application record;
    ``plans``/``environments`` map planId/environmentId -> name; ``apis`` maps
    apiId -> ``{name, published_name}``. Matches are ranked active first.
    Returns [] on no match (the caller prints the widen-search tip).
    """
    applications = applications or {}
    plans = plans or {}
    environments = environments or {}
    apis = apis or {}
    wanted = allowed_statuses(include_disabled, include_deleted)
    matches: list[dict] = []
    for record in key_records:
        if key_status(record) not in wanted:
            continue
        if not _key_of(record).startswith(prefix):
            continue
        app_id = _first(record, "applicationId", "application_id")
        plan_id = _first(record, "planId", "plan_id")
        env_id = _first(record, "environmentId", "environment_id")
        api_id = _first(record, "apiId", "api_id")
        matches.append(
            normalize(
                record,
                applications.get(str(app_id)) if app_id else None,
                plan_name=plans.get(str(plan_id)) if plan_id else None,
                environment_name=environments.get(str(env_id)) if env_id else None,
                api=apis.get(str(api_id)) if api_id else None,
            )
        )
    matches.sort(key=lambda row: _STATUS_RANK.get(row["_status"], 99))
    return matches

