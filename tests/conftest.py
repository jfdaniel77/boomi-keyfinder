"""Shared test fixtures. All API traffic is mocked via respx — no real calls."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from boomi_keyfinder.client import BoomiClient
from boomi_keyfinder.config import Config

FIXTURES_DIR = Path(__file__).parent / "fixtures"
TEST_ACCOUNT = "ACME-123456"
BASE_URL = f"https://api.boomi.com/apim/api/rest/v1/{TEST_ACCOUNT}"


def load_fixture(name: str):
    return json.loads((FIXTURES_DIR / name).read_text())


@pytest.fixture
def fixture_loader():
    return load_fixture


@pytest.fixture(autouse=True)
def test_credentials(monkeypatch, tmp_path):
    """Force predictable credentials and keep any real config out of the suite."""
    monkeypatch.setenv("BOOMI_ACCOUNT_ID", TEST_ACCOUNT)
    monkeypatch.setenv("BOOMI_USERNAME", "admin@example.com")
    monkeypatch.setenv("BOOMI_API_TOKEN", "test-token-1234567890")
    monkeypatch.delenv("BOOMI_BASE_URL", raising=False)
    monkeypatch.delenv("BOOMI_WORKERS", raising=False)
    monkeypatch.delenv("BOOMI_MAX_RETRIES", raising=False)
    monkeypatch.setattr("boomi_keyfinder.config.CONFIG_PATH", tmp_path / "config.json")
    # A real .env in the project root (used for live testing) must never leak
    # into the suite — tests that clear env vars rely on this no-op.
    monkeypatch.setattr("boomi_keyfinder.config.load_dotenv", lambda *a, **kw: None)
    # Force a wide virtual terminal so Rich never truncates table cells with an
    # ellipsis under the captured (non-tty) test console.
    monkeypatch.setenv("COLUMNS", "200")


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Retry backoff and inter-call delays must not slow the test suite down."""
    monkeypatch.setattr("boomi_keyfinder.client.time.sleep", lambda _seconds: None)


@pytest.fixture
def config() -> Config:
    return Config(TEST_ACCOUNT, "admin@example.com", "test-token-1234567890")


@pytest.fixture
def client(config):
    with BoomiClient(config, delay=0, show_progress=False) as boomi_client:
        yield boomi_client


def _filter_argument(request: httpx.Request, prop: str) -> str | None:
    """Return the first filter argument for ``prop`` from a query request body."""
    try:
        body = json.loads(request.content or b"{}")
    except ValueError:
        return None
    expression = (body.get("QueryFilter") or {}).get("expression") or {}
    if expression.get("property") == prop:
        args = expression.get("argument") or []
        return args[0] if args else None
    return None


def _api_component_xml(api_id: str, meta: dict) -> str:
    """Render a minimal Platform Component XML payload like the real API."""
    return (
        '<bns:Component xmlns:bns="http://api.platform.boomi.com/" '
        f'componentId="{api_id}" name="{meta["name"]}" type="webservice.external">'
        '<bns:object><ExternalWebservice xmlns="">'
        f'<publicationInfo apiType="rest" basePath="{meta["basePath"]}" '
        f'title="{meta["title"]}" version="1.0"/>'
        "</ExternalWebservice></bns:object></bns:Component>"
    )


@pytest.fixture
def mock_boomi():
    """Full respx surface: APIKey + Application + Plan queries, plus the Platform
    API Environment query and Component (XML) lookups used for enrichment."""
    api_keys = load_fixture("api_keys.json")
    applications = {app["applicationId"]: app for app in load_fixture("applications.json")}
    plans = load_fixture("plans.json")
    environments = load_fixture("environments.json")
    apis = load_fixture("apis.json")

    # No base_url: path__regex matches both the APIM API (/apim/api/rest/v1/...)
    # and the Platform API (/api/rest/v1/...) used for environment/API lookups.
    with respx.mock(assert_all_called=False) as router:

        def key_query_side_effect(request: httpx.Request):
            argument = _filter_argument(request, "key") or ""
            prefix = argument.rstrip("%")
            records = [r for r in api_keys if str(r.get("key", "")).startswith(prefix)]
            return httpx.Response(
                200, json={"@type": "ApimQueryResult", "result": records}
            )

        def application_query_side_effect(request: httpx.Request):
            app_id = _filter_argument(request, "applicationId")
            record = applications.get(app_id)
            result = [record] if record is not None else []
            return httpx.Response(
                200, json={"@type": "ApimQueryResult", "result": result}
            )

        def component_side_effect(request: httpx.Request):
            api_id = request.url.path.rsplit("/", 1)[-1]
            meta = apis.get(api_id)
            if meta is None:
                return httpx.Response(404, text="<Error/>")
            return httpx.Response(200, text=_api_component_xml(api_id, meta))

        router.post(path__regex=r"/APIKey/query$").mock(side_effect=key_query_side_effect)
        router.post(path__regex=r"/Application/query$").mock(
            side_effect=application_query_side_effect
        )
        router.post(path__regex=r"/Plan/query$").mock(
            return_value=httpx.Response(
                200, json={"@type": "ApimQueryResult", "result": plans}
            )
        )
        router.post(path__regex=r"/Environment/query$").mock(
            return_value=httpx.Response(200, json={"result": environments})
        )
        router.get(path__regex=r"/Component/[^/]+$").mock(side_effect=component_side_effect)
        yield router


class FakeClient:
    """No-HTTP stand-in for BoomiClient in command unit tests.

    Phase 1 (``query_api_keys``) returns the fixture ApiKey records whose key
    starts with the prefix; Phase 2 (``fetch_applications``) resolves the
    requested application ids against the fixture applications.
    """

    def __init__(self, api_keys: list[dict], applications: list[dict]):
        self._keys = api_keys
        self._apps = {app["applicationId"]: app for app in applications}
        self._plans = {p["planId"]: p.get("name", "") for p in load_fixture("plans.json")}
        self._envs = {e["id"]: e.get("name", "") for e in load_fixture("environments.json")}
        self._apis = {
            aid: {"name": meta["name"], "published_name": meta["title"]}
            for aid, meta in load_fixture("apis.json").items()
        }
        self.show_progress = False
        self.workers = 4
        self.query_calls = 0
        self.resolve_calls = 0
        self.requested_prefix: str | None = None
        self.requested_app_ids: list[str] | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None

    def query_api_keys(self, prefix, *, max_records=0):
        self.query_calls += 1
        self.requested_prefix = prefix
        rows = [r for r in self._keys if str(r.get("key", "")).startswith(prefix)]
        if max_records:
            rows = rows[:max_records]
        return rows

    def fetch_applications(self, application_ids, *, show_progress=None):
        self.resolve_calls += 1
        self.requested_app_ids = list(application_ids)
        return {aid: self._apps[aid] for aid in application_ids if aid in self._apps}

    def fetch_plans(self, plan_ids, *, show_progress=None):
        return {pid: self._plans[pid] for pid in plan_ids if pid in self._plans}

    def fetch_environments(self, environment_ids, *, show_progress=None):
        return {eid: self._envs[eid] for eid in environment_ids if eid in self._envs}

    def fetch_apis(self, api_ids, *, show_progress=None):
        return {aid: self._apis[aid] for aid in api_ids if aid in self._apis}


@pytest.fixture
def fake_client_factory():
    def _make(
        api_keys: list[dict] | None = None,
        applications: list[dict] | None = None,
    ) -> FakeClient:
        if api_keys is None:
            api_keys = load_fixture("api_keys.json")
        if applications is None:
            applications = load_fixture("applications.json")
        return FakeClient(api_keys, applications)

    return _make

