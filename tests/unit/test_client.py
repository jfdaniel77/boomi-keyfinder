"""Unit tests for the APIM client: key query, app resolve, pagination, retries."""

from __future__ import annotations

import threading

import httpx
import pytest
import respx

from boomi_keyfinder.client import (
    BoomiAPIError,
    BoomiAuthError,
    BoomiClient,
    PaginationError,
    RateLimitError,
)
from boomi_keyfinder.config import Config

BASE_URL = "https://api.boomi.com/apim/api/rest/v1/ACME-123456"
KEY_QUERY = f"{BASE_URL}/APIKey/query"
KEY_QUERY_MORE = f"{BASE_URL}/APIKey/queryMore"
APP_QUERY = f"{BASE_URL}/Application/query"
PLAN_QUERY = f"{BASE_URL}/Plan/query"
# The Platform API is the same host with the /apim/ path segment removed.
PLATFORM_BASE = "https://api.boomi.com/api/rest/v1/ACME-123456"
ENV_QUERY = f"{PLATFORM_BASE}/Environment/query"


def make_client(**kwargs) -> BoomiClient:
    cfg = Config("ACME-123456", "admin@example.com", "test-token-1234567890")
    kwargs.setdefault("delay", 0)
    kwargs.setdefault("show_progress", False)
    return BoomiClient(cfg, **kwargs)


def _result(records, token=None):
    body = {"@type": "ApimQueryResult", "result": records}
    if token:
        body["queryToken"] = token
    return body


# --------------------------- Phase 1: key query ---------------------------- #


@respx.mock
def test_query_api_keys_happy_path():
    records = [{"key": "ab12xKEY", "applicationId": "app-1", "enabled": True, "deleted": False}]
    respx.post(KEY_QUERY).mock(return_value=httpx.Response(200, json=_result(records)))
    with make_client() as client:
        assert client.query_api_keys("ab12x") == records


@respx.mock
def test_query_api_keys_sends_like_prefix_filter():
    route = respx.post(KEY_QUERY).mock(return_value=httpx.Response(200, json=_result([])))
    with make_client() as client:
        client.query_api_keys("ab12x")
    body = route.calls[0].request.content
    import json as _json

    expression = _json.loads(body)["QueryFilter"]["expression"]
    assert expression["operator"] == "LIKE"
    assert expression["property"] == "key"
    assert expression["argument"] == ["ab12x%"]


@respx.mock
def test_query_api_keys_401_raises_auth_error():
    respx.post(KEY_QUERY).mock(return_value=httpx.Response(401, json={}))
    with make_client() as client, pytest.raises(BoomiAuthError):
        client.query_api_keys("ab12x")


@respx.mock
def test_query_api_keys_404_raises_api_error():
    respx.post(KEY_QUERY).mock(return_value=httpx.Response(404, json={}))
    with make_client() as client, pytest.raises(BoomiAPIError):
        client.query_api_keys("ab12x")


@respx.mock
def test_query_api_keys_500_exhausts_retries():
    respx.post(KEY_QUERY).mock(return_value=httpx.Response(500, json={}))
    with make_client(max_retries=2) as client, pytest.raises(BoomiAPIError):
        client.query_api_keys("ab12x")


@respx.mock
def test_query_api_keys_malformed_json_raises():
    respx.post(KEY_QUERY).mock(return_value=httpx.Response(200, content=b"not json"))
    with make_client() as client, pytest.raises(BoomiAPIError) as exc:
        client.query_api_keys("ab12x")
    assert "Malformed" in str(exc.value)


# --------------------------- Phase 2: app resolve -------------------------- #


def _mock_apps(apps: dict[str, dict]):
    def side_effect(request: httpx.Request):
        import json as _json

        body = _json.loads(request.content or b"{}")
        app_id = body["QueryFilter"]["expression"]["argument"][0]
        record = apps.get(app_id)
        return httpx.Response(200, json=_result([record] if record else []))

    respx.post(APP_QUERY).mock(side_effect=side_effect)


@respx.mock
def test_fetch_applications_concurrent_all_resolved():
    apps = {
        f"app-{i}": {"applicationId": f"app-{i}", "applicationName": f"App {i}"}
        for i in range(5)
    }
    _mock_apps(apps)
    with make_client(workers=4) as client:
        resolved = client.fetch_applications(list(apps), show_progress=False)
    assert set(resolved) == set(apps)


@respx.mock
def test_fetch_applications_deduplicates_ids():
    apps = {"app-1": {"applicationId": "app-1", "applicationName": "One"}}
    route = respx.post(APP_QUERY).mock(
        return_value=httpx.Response(200, json=_result([apps["app-1"]]))
    )
    with make_client(workers=4) as client:
        resolved = client.fetch_applications(["app-1", "app-1", "app-1"], show_progress=False)
    assert set(resolved) == {"app-1"}
    assert route.call_count == 1  # duplicates resolved once


@respx.mock
def test_fetch_applications_missing_app_skipped():
    apps = {"app-1": {"applicationId": "app-1", "applicationName": "One"}}
    _mock_apps(apps)  # app-2 returns an empty result
    with make_client(workers=4) as client:
        resolved = client.fetch_applications(["app-1", "app-2"], show_progress=False)
    assert set(resolved) == {"app-1"}


@respx.mock
def test_fetch_applications_workers_1_same_as_4():
    apps = {
        f"app-{i}": {"applicationId": f"app-{i}", "applicationName": f"App {i}"}
        for i in range(5)
    }
    ids = list(apps)
    _mock_apps(apps)
    with make_client(workers=1) as c1:
        r1 = set(c1.fetch_applications(ids, show_progress=False))
    with make_client(workers=4) as c4:
        r4 = set(c4.fetch_applications(ids, show_progress=False))
    assert r1 == r4


# --------------------------- Pagination ------------------------------------ #


@respx.mock
def test_pagination_single_page():
    respx.post(KEY_QUERY).mock(
        return_value=httpx.Response(200, json=_result([{"key": "a"}, {"key": "b"}]))
    )
    with make_client() as client:
        assert len(client.paginate("APIKey")) == 2


@respx.mock
def test_pagination_multi_page_merges():
    respx.post(KEY_QUERY).mock(
        return_value=httpx.Response(200, json=_result([{"key": "a"}], token="T1"))
    )
    respx.post(KEY_QUERY_MORE).mock(
        side_effect=[
            httpx.Response(200, json=_result([{"key": "b"}], token="T2")),
            httpx.Response(200, json=_result([{"key": "c"}])),
        ]
    )
    with make_client() as client:
        keys = [r["key"] for r in client.paginate("APIKey")]
    assert keys == ["a", "b", "c"]


@respx.mock
def test_query_more_sends_raw_token_body():
    respx.post(KEY_QUERY).mock(
        return_value=httpx.Response(200, json=_result([{"key": "a"}], token="RAWTOKEN"))
    )
    more = respx.post(KEY_QUERY_MORE).mock(
        return_value=httpx.Response(200, json=_result([{"key": "b"}]))
    )
    with make_client() as client:
        client.paginate("APIKey")
    request = more.calls[0].request
    assert request.content == b"RAWTOKEN"  # raw token, not JSON
    assert request.headers["Content-Type"] == "text/plain"


@respx.mock
def test_pagination_empty_result():
    respx.post(KEY_QUERY).mock(return_value=httpx.Response(200, json=_result([])))
    with make_client() as client:
        assert client.paginate("APIKey") == []


@respx.mock
def test_pagination_cache_returns_cached():
    route = respx.post(KEY_QUERY).mock(
        return_value=httpx.Response(200, json=_result([{"key": "a"}]))
    )
    with make_client() as client:
        client.paginate("APIKey")
        client.paginate("APIKey")
    assert route.call_count == 1  # second call served from cache


@respx.mock
def test_pagination_cache_is_lock_guarded():
    respx.post(KEY_QUERY).mock(return_value=httpx.Response(200, json=_result([{"key": "a"}])))
    with make_client() as client:
        errors: list[Exception] = []

        def worker():
            try:
                client.paginate("APIKey")
            except Exception as exc:  # noqa: BLE001 - record for assertion
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []


@respx.mock
def test_pagination_infinite_loop_guard():
    respx.post(KEY_QUERY).mock(
        return_value=httpx.Response(200, json=_result([{"key": "a"}], token="STUCK"))
    )
    # queryMore keeps returning the same token with no data → must abort.
    respx.post(KEY_QUERY_MORE).mock(
        return_value=httpx.Response(200, json=_result([], token="STUCK"))
    )
    with make_client() as client, pytest.raises(PaginationError) as exc:
        client.paginate("APIKey")
    assert "STUCK" in str(exc.value)


# --------------------------- Retry / rate limit ---------------------------- #


@respx.mock
def test_429_exhausted_raises_rate_limit_error():
    respx.post(KEY_QUERY).mock(return_value=httpx.Response(429, json={}))
    with make_client(max_retries=2) as client, pytest.raises(RateLimitError):
        client.query_api_keys("ab12x")
    assert client.rate_limit_hits >= 1


@respx.mock
def test_429_then_success_recovers():
    respx.post(KEY_QUERY).mock(
        side_effect=[
            httpx.Response(429, json={}),
            httpx.Response(200, json=_result([{"key": "a"}])),
        ]
    )
    with make_client(max_retries=3) as client:
        assert client.query_api_keys("ab12x") == [{"key": "a"}]


# --------------------------- Enrichment ------------------------------------ #

COMPONENT_XML = (
    '<bns:Component xmlns:bns="http://api.platform.boomi.com/" '
    'componentId="api-aaa" name="Acme Orders API" type="webservice.external">'
    '<bns:object><ExternalWebservice xmlns="">'
    '<publicationInfo apiType="rest" basePath="acme/orders/v1" '
    'title="Acme Orders Public" version="1.0"/>'
    "</ExternalWebservice></bns:object></bns:Component>"
)

# A real (non-proxy) webservice carries the published title in <metaInfo>
# instead of <publicationInfo>.
WEBSERVICE_XML = (
    '<bns:Component xmlns:bns="http://api.platform.boomi.com/" '
    'componentId="api-ws" name="Acme Reports API" type="webservice">'
    '<bns:object><webservice xmlns="" urlPath="acme-reports">'
    '<metaInfo contactEmail="" title="Acme Reports API" version="1.0">'
    "<description>Acme Reports API</description></metaInfo>"
    "</webservice></bns:object></bns:Component>"
)


@respx.mock
def test_fetch_plans_maps_id_to_name():
    respx.post(PLAN_QUERY).mock(
        return_value=httpx.Response(
            200,
            json=_result(
                [
                    {"planId": "plan-bronze", "name": "Bronze"},
                    {"planId": "plan-silver", "name": "Silver"},
                ]
            ),
        )
    )
    with make_client() as client:
        plans = client.fetch_plans(["plan-bronze"], show_progress=False)
    assert plans == {"plan-bronze": "Bronze", "plan-silver": "Silver"}


def test_fetch_plans_no_ids_makes_no_call():
    with make_client() as client:
        assert client.fetch_plans([], show_progress=False) == {}


@respx.mock
def test_fetch_plans_error_is_best_effort():
    respx.post(PLAN_QUERY).mock(return_value=httpx.Response(403, json={}))
    with make_client() as client:
        assert client.fetch_plans(["plan-bronze"], show_progress=False) == {}


@respx.mock
def test_fetch_environments_maps_id_to_name():
    respx.post(ENV_QUERY).mock(
        return_value=httpx.Response(
            200,
            json={
                "result": [
                    {"id": "env-test", "name": "Test Environment"},
                    {"id": "env-prod", "name": "Production Environment"},
                ]
            },
        )
    )
    with make_client() as client:
        envs = client.fetch_environments(["env-test"], show_progress=False)
    assert envs == {"env-test": "Test Environment", "env-prod": "Production Environment"}


@respx.mock
def test_fetch_environments_error_is_best_effort():
    respx.post(ENV_QUERY).mock(return_value=httpx.Response(403, json={}))
    with make_client() as client:
        assert client.fetch_environments(["env-test"], show_progress=False) == {}


@respx.mock
def test_fetch_apis_parses_component_xml():
    respx.get(f"{PLATFORM_BASE}/Component/api-aaa").mock(
        return_value=httpx.Response(200, text=COMPONENT_XML)
    )
    with make_client() as client:
        apis = client.fetch_apis(["api-aaa"], show_progress=False)
    assert apis == {
        "api-aaa": {"name": "Acme Orders API", "published_name": "Acme Orders Public"}
    }


@respx.mock
def test_fetch_apis_skips_failed_component():
    respx.get(f"{PLATFORM_BASE}/Component/api-bad").mock(
        return_value=httpx.Response(404, text="<Error/>")
    )
    with make_client() as client:
        assert client.fetch_apis(["api-bad"], show_progress=False) == {}


def test_fetch_apis_no_ids_makes_no_call():
    with make_client() as client:
        assert client.fetch_apis([], show_progress=False) == {}


def test_parse_component_extracts_name_and_published_name():
    from boomi_keyfinder.client import _parse_component

    parsed = _parse_component(COMPONENT_XML)
    assert parsed == {"name": "Acme Orders API", "published_name": "Acme Orders Public"}


def test_parse_component_uses_meta_info_title_for_webservice():
    from boomi_keyfinder.client import _parse_component

    parsed = _parse_component(WEBSERVICE_XML)
    assert parsed == {
        "name": "Acme Reports API",
        "published_name": "Acme Reports API",
    }


def test_parse_component_handles_empty_or_invalid():
    from boomi_keyfinder.client import _parse_component

    assert _parse_component("") is None
    assert _parse_component(None) is None
    assert _parse_component("<not-valid") is None


def test_parse_component_rejects_billion_laughs():
    """A malicious entity-expansion payload must not hang or expand (M-4)."""
    from boomi_keyfinder.client import _parse_component

    payload = (
        '<?xml version="1.0"?>'
        "<!DOCTYPE lolz ["
        '<!ENTITY lol "lol">'
        '<!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
        '<!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">'
        '<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">'
        "]>"
        "<component>&lol3;</component>"
    )
    # defusedxml forbids the entities outright; we just get None, no expansion.
    assert _parse_component(payload) is None


# ---------------------- Client-layer prefix validation --------------------- #


def test_key_prefix_filter_rejects_like_metacharacters():
    """The LIKE filter cannot be widened by a library caller (M-1)."""
    from boomi_keyfinder.client import _key_prefix_filter

    for bad in ("%", "a_b%c", "ab cd", "ab'12", ""):
        with pytest.raises(ValueError):
            _key_prefix_filter(bad)


@respx.mock
def test_query_api_keys_rejects_wildcard_prefix():
    route = respx.post(KEY_QUERY).mock(return_value=httpx.Response(200, json=_result([])))
    with make_client() as client, pytest.raises(ValueError):
        client.query_api_keys("%")
    assert route.call_count == 0  # no request was ever sent


def test_workers_clamped_to_max():
    """An oversized worker count is clamped so the pool can't flood the API (P-3)."""
    from boomi_keyfinder.client import MAX_WORKERS

    with make_client(workers=100000) as client:
        assert client.workers == MAX_WORKERS
    with make_client(workers=0) as client:
        assert client.workers == 1


