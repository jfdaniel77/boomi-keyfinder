"""Integration tests: the find command end-to-end with respx-mocked HTTP."""

from __future__ import annotations

import json
import time

import httpx
import respx
from typer.testing import CliRunner

from boomi_keyfinder.cli import app
from boomi_keyfinder.client import BoomiClient
from boomi_keyfinder.config import Config

BASE_URL = "https://api.boomi.com/apim/api/rest/v1/ACME-123456"
KEY_QUERY = f"{BASE_URL}/APIKey/query"
KEY_QUERY_MORE = f"{BASE_URL}/APIKey/queryMore"
APP_QUERY = f"{BASE_URL}/Application/query"
RAW_KEY = "ab12x-active-key-0001"  # full key for acme — must never appear in output

# Captured at import, before the autouse no_sleep fixture patches time.sleep
# globally — the concurrency test needs a real delay to overlap workers.
_REAL_SLEEP = time.sleep


def make_runner() -> CliRunner:
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:  # click >= 8.2 separates stdout/stderr by default
        return CliRunner()


def _streams(result):
    out = result.stdout
    try:
        err = result.stderr
    except Exception:  # noqa: BLE001 - some click versions mix streams
        err = ""
    return out, err


def test_find_returns_correct_application(mock_boomi):
    result = make_runner().invoke(app, ["find", "--key-prefix", "ab12x"])
    assert result.exit_code == 0
    out, err = _streams(result)
    assert "acme_hr_system" in out
    assert RAW_KEY not in (out + err)


def test_invalid_prefix_fails_with_zero_api_calls(mock_boomi):
    result = make_runner().invoke(app, ["find", "--key-prefix", "ab1"])
    assert result.exit_code != 0
    assert len(mock_boomi.calls) == 0  # validation fired before any network call


def test_non_alphanumeric_prefix_zero_api_calls(mock_boomi):
    result = make_runner().invoke(app, ["find", "--key-prefix", "ab!2x"])
    assert result.exit_code != 0
    assert len(mock_boomi.calls) == 0


def test_no_match_shows_tip(mock_boomi):
    result = make_runner().invoke(app, ["find", "--key-prefix", "zz000"])
    assert result.exit_code == 0
    out, err = _streams(result)
    combined = out + err
    assert "No active API keys found" in combined
    assert "--include-disabled" in combined


def test_include_disabled_surfaces_disabled(mock_boomi):
    result = make_runner().invoke(app, ["find", "--key-prefix", "zz99y", "--include-disabled"])
    out, _ = _streams(result)
    assert "Disabled" in out
    assert "initech_payroll" in out


def test_include_deleted_surfaces_deleted(mock_boomi):
    result = make_runner().invoke(app, ["find", "--key-prefix", "dd00z", "--include-deleted"])
    out, _ = _streams(result)
    assert "Deleted" in out
    assert "acme_hr_system" in out


def test_workers_1_same_results_as_4(mock_boomi):
    runner = make_runner()
    r1 = runner.invoke(app, ["find", "--key-prefix", "ab12x", "--workers", "1", "--format", "json"])
    r4 = runner.invoke(app, ["find", "--key-prefix", "ab12x", "--workers", "4", "--format", "json"])
    assert json.loads(r1.stdout) == json.loads(r4.stdout)


def test_concurrent_app_resolve_faster_than_serial():
    # 10 application lookups, each sleeping 30ms. Serial (workers=1) ≈ 300ms;
    # concurrent (workers=4) should be well under that. Exercised against the
    # client with a thread-safe MockTransport (respx serializes requests).
    ids = [f"app-{i:03}" for i in range(1, 11)]
    cfg = Config("ACME-123456", "admin@example.com", "test-token-1234567890")

    def handler(request: httpx.Request) -> httpx.Response:
        _REAL_SLEEP(0.03)  # real latency to exercise concurrency
        app_id = json.loads(request.content)["QueryFilter"]["expression"]["argument"][0]
        return httpx.Response(
            200,
            json={
                "@type": "ApimQueryResult",
                "result": [{"applicationId": app_id, "applicationName": app_id}],
            },
        )

    def run(workers: int) -> float:
        transport = httpx.MockTransport(handler)
        with BoomiClient(
            cfg, delay=0, workers=workers, show_progress=False, transport=transport
        ) as client:
            start = time.perf_counter()
            resolved = client.fetch_applications(ids, show_progress=False)
            assert len(resolved) == len(ids)
            return time.perf_counter() - start

    serial = run(1)
    concurrent = run(4)
    assert concurrent < serial * 0.7  # 4 workers must clearly beat a serial resolve


def test_pagination_infinite_loop_guard_triggers():
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as router:
        router.post(path__regex=r"/APIKey/query$").mock(
            return_value=httpx.Response(
                200,
                json={
                    "@type": "ApimQueryResult",
                    "result": [{"key": "ab12xA", "applicationId": "app-acme"}],
                    "queryToken": "STUCK",
                },
            )
        )
        router.post(path__regex=r"/APIKey/queryMore$").mock(
            return_value=httpx.Response(
                200, json={"@type": "ApimQueryResult", "result": [], "queryToken": "STUCK"}
            )
        )
        result = make_runner().invoke(app, ["find", "--key-prefix", "ab12x"])
    assert result.exit_code == 1
    out, err = _streams(result)
    assert "Pagination cursor repeated" in (out + err)
    assert "Traceback" not in (out + err)


def test_pagination_merges_multi_page():
    page1 = [{"key": "ab12x-page-one-01", "applicationId": "app-acme",
              "enabled": True, "deleted": False}]
    page2 = [{"key": "ab12x-page-two-02", "applicationId": "app-globex",
              "enabled": True, "deleted": False}]
    apps = {
        "app-acme": {"applicationId": "app-acme", "applicationName": "acme_hr_system"},
        "app-globex": {"applicationId": "app-globex", "applicationName": "globex_crm"},
    }
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as router:
        router.post(path__regex=r"/APIKey/query$").mock(
            return_value=httpx.Response(
                200,
                json={"@type": "ApimQueryResult", "result": page1, "queryToken": "T1"},
            )
        )
        router.post(path__regex=r"/APIKey/queryMore$").mock(
            return_value=httpx.Response(
                200, json={"@type": "ApimQueryResult", "result": page2}
            )
        )

        def app_side_effect(request: httpx.Request):
            app_id = json.loads(request.content)["QueryFilter"]["expression"]["argument"][0]
            record = apps.get(app_id)
            return httpx.Response(
                200,
                json={"@type": "ApimQueryResult", "result": [record] if record else []},
            )

        router.post(path__regex=r"/Application/query$").mock(side_effect=app_side_effect)
        result = make_runner().invoke(app, ["find", "--key-prefix", "ab12x"])
    assert result.exit_code == 0
    assert "acme_hr_system" in result.stdout
    assert "globex_crm" in result.stdout


def test_output_file_overwrite_prompt(mock_boomi, tmp_path):
    target = tmp_path / "result.csv"
    target.write_text("OLD CONTENT")
    # Decline the overwrite prompt → file must be left untouched.
    result = make_runner().invoke(
        app,
        ["find", "--key-prefix", "ab12x", "--format", "csv", "--output", str(target)],
        input="n\n",
    )
    assert result.exit_code == 0
    assert target.read_text() == "OLD CONTENT"


def test_output_file_force_overwrites(mock_boomi, tmp_path):
    target = tmp_path / "result.csv"
    target.write_text("OLD CONTENT")
    result = make_runner().invoke(
        app,
        ["find", "--key-prefix", "ab12x", "--format", "csv", "--output", str(target), "--force"],
    )
    assert result.exit_code == 0
    assert "acme_hr_system" in target.read_text()
    assert RAW_KEY not in target.read_text()


def test_bad_credentials_human_readable_no_traceback():
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as router:
        router.post(path__regex=r"/APIKey/query$").mock(
            return_value=httpx.Response(401, json={})
        )
        result = make_runner().invoke(app, ["find", "--key-prefix", "ab12x"])
    assert result.exit_code == 1
    out, err = _streams(result)
    combined = out + err
    assert "Auth failed" in combined
    assert "Traceback" not in combined


def test_key_never_unmasked_in_any_format(mock_boomi):
    runner = make_runner()
    for fmt in ("table", "json", "csv"):
        result = runner.invoke(app, ["find", "--key-prefix", "ab12x", "--format", fmt])
        out, err = _streams(result)
        assert RAW_KEY not in (out + err)
        assert "ab12x••••••••••" in out


def test_json_stdout_is_clean(mock_boomi):
    # Progress/spinner go to stderr — stdout must be parseable JSON only.
    result = make_runner().invoke(app, ["find", "--key-prefix", "ab12x", "--format", "json"])
    assert result.exit_code == 0
    parsed = json.loads(result.stdout)
    assert {row["application"] for row in parsed} == {"acme_hr_system", "globex_crm"}


def test_enrichment_columns_in_json(mock_boomi):
    result = make_runner().invoke(app, ["find", "--key-prefix", "qw45r", "--format", "json"])
    assert result.exit_code == 0
    row = json.loads(result.stdout)[0]
    assert row["plan"] == "Silver"
    assert row["environment"] == "Production Environment"
    assert row["api_name"] == "Globex CRM API"
    assert row["api_published_name"] == "Globex CRM Public"
