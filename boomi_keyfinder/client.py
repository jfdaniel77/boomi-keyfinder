"""Boomi API Management (APIM) API client.

Targets the API Management API (``.../apim/api/rest/v1/{accountId}``), NOT the
AtomSphere Platform API — API keys and applications are exposed only here.

Fetch strategy:

* Phase 1 — POST /APIKey/query with a server-side ``key LIKE '<prefix>%'``
  filter. Each ApiKey record already carries the full ``key`` plus its
  ``applicationId`` and ``enabled``/``deleted`` flags, so a single query yields
  everything needed to prefix-match (no per-record detail fetch required).
* Phase 2 — POST /Application/query (``applicationId EQUALS <id>``) per distinct
  application, concurrently via a thread pool, to resolve human-readable
  application names and contact/company details.

Pagination is handled transparently: paginate() follows the queryToken cursor
(sent back as the raw request body, which is what the APIM queryMore endpoint
expects) and returns the merged record list. It guards against a repeating
cursor (a genuine infinite-loop risk). Retries 429/5xx with exponential
backoff (1s → 2s → 4s by default), per worker thread.
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import defusedxml.ElementTree as ET
import httpx
from defusedxml.common import DefusedXmlException
from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn

from .config import Config

err_console = Console(stderr=True)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Hard cap on concurrent workers. An unbounded pool would flood the Boomi API
# (self-DoS and an abuse vector against the platform). The CLI rejects values
# above this with a clear error; this clamp also protects library callers.
MAX_WORKERS = 64

# A key prefix is interpolated into a server-side ``key LIKE '<prefix>%'``
# filter. Only alphanumeric prefixes are allowed so a caller can never inject
# LIKE metacharacters (``%``/``_``) — a bare ``%`` would match every key in the
# account and silently broaden the result set the masking guarantees rely on.
_VALID_PREFIX = re.compile(r"^[A-Za-z0-9]+$")

# API Management API object types.
APIKEY_OBJECT = "APIKey"
APPLICATION_OBJECT = "Application"
PLAN_OBJECT = "Plan"

# AtomSphere Platform API object types (used to enrich results — environment
# names and API component names/published titles live there, not in the APIM
# API). The Platform API is the same host with the /apim/ segment removed.
ENVIRONMENT_OBJECT = "Environment"
COMPONENT_OBJECT = "Component"


class BoomiAPIError(Exception):
    """Generic Boomi API failure with a human-readable message."""


class BoomiAuthError(BoomiAPIError):
    """Authentication failed (401/403)."""


class RateLimitError(BoomiAPIError):
    """Retries exhausted on 429/5xx responses."""


class PaginationError(BoomiAPIError):
    """The queryToken cursor repeated with no new data — aborted to avoid a loop."""


class BoomiClient:
    def __init__(
        self,
        config: Config,
        *,
        max_retries: int = 3,
        delay: float = 0.1,
        workers: int = 4,
        show_progress: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.max_retries = max_retries
        self.delay = delay
        self.workers = min(max(1, workers), MAX_WORKERS)
        self.show_progress = show_progress
        self._rate_limit_hits = 0
        self._rate_limit_lock = threading.Lock()
        # Per-run response cache: a lookup treats the account as an immutable
        # snapshot, so identical queries are fetched once. The lock matters
        # because paginate() may be called from worker threads.
        self._cache: dict[tuple, list[dict]] = {}
        self._cache_lock = threading.Lock()
        # Boomi API tokens authenticate as "BOOMI_TOKEN.<username>"; a plain
        # username with a token yields 403. Add the prefix if it's missing.
        username = config.username
        if not username.startswith("BOOMI_TOKEN."):
            username = f"BOOMI_TOKEN.{username}"
        # httpx.Client is thread-safe, so a single client backs all workers.
        self._http = httpx.Client(
            base_url=f"{config.base_url.rstrip('/')}/{config.account_id}",
            auth=(username, config.api_token),
            headers={"Accept": "application/json"},
            timeout=30.0,
            transport=transport,
        )
        # Second client for the AtomSphere Platform API (environment + API
        # component lookups). Same credentials/host, just without the /apim/
        # path segment. Enrichment is best-effort: if these calls fail the core
        # key lookup still succeeds (the enrichment columns show "—").
        if "/apim/" in config.base_url:
            platform_base = config.base_url.replace("/apim/", "/", 1)
        else:
            # A custom base URL without the /apim/ segment can't be mapped to a
            # distinct Platform host; reuse it so the core lookup still works,
            # but warn that enrichment may target the wrong path.
            platform_base = config.base_url
            err_console.print(
                "⚠️  base_url has no '/apim/' segment — enrichment (environment/API "
                "names) may be unavailable."
            )
        self._platform_http = httpx.Client(
            base_url=f"{platform_base.rstrip('/')}/{config.account_id}",
            auth=(username, config.api_token),
            headers={"Accept": "application/json"},
            timeout=30.0,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()
        self._platform_http.close()

    def __enter__(self) -> BoomiClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def rate_limit_hits(self) -> int:
        return self._rate_limit_hits

    def _note_rate_limit(self) -> None:
        with self._rate_limit_lock:
            self._rate_limit_hits += 1

    def _raw_request(
        self, method: str, path: str, *, http: httpx.Client | None = None, **kwargs: Any
    ) -> httpx.Response:
        client = http or self._http
        response: httpx.Response | None = None
        backoff = 1.0
        for attempt in range(self.max_retries + 1):
            try:
                response = client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                # Dropped connections, keep-alive races, and timeouts are as
                # transient as a 503 — retry them too (queries are read-only,
                # so resending is safe), then fail with a readable message.
                if attempt == self.max_retries:
                    raise BoomiAPIError(
                        f"❌ Network error talking to Boomi: {exc} — "
                        f"retried {self.max_retries} times. "
                        "Check connectivity and try again."
                    ) from exc
                time.sleep(min(backoff, 30.0))
                backoff = min(backoff * 2, 30.0)
                continue
            if response.status_code not in RETRYABLE_STATUS:
                break
            if response.status_code == 429:
                self._note_rate_limit()
            if attempt == self.max_retries:
                if response.status_code == 429:
                    raise RateLimitError(
                        f"❌ Rate limit hit — retried {self.max_retries} times. "
                        "Try again or use --delay flag"
                    )
                raise BoomiAPIError(
                    f"❌ Boomi API error {response.status_code} — "
                    f"retried {self.max_retries} times. Try again later."
                )
            # Boomi throttles bursts with 429/503; prefer its Retry-After hint,
            # otherwise back off exponentially (capped). Applied per worker.
            retry_after = response.headers.get("Retry-After", "")
            wait = float(retry_after) if retry_after.isdigit() else backoff
            time.sleep(min(wait, 30.0))
            backoff = min(backoff * 2, 30.0)

        assert response is not None
        if response.status_code == 401:
            raise BoomiAuthError("❌ Auth failed — check your BOOMI_API_TOKEN")
        if response.status_code == 403:
            raise BoomiAuthError(
                "❌ Access denied (403) — check that your API token is valid, was created "
                "for this account, and that your user has API access in Boomi."
            )
        if response.status_code == 404:
            raise BoomiAPIError(f"❌ Not found: {path} — check your account ID and the API path")
        if response.status_code >= 400:
            # Boomi 4xx responses carry a useful explanation — surface it.
            detail = response.text.strip()[:300]
            suffix = f": {detail}" if detail else ""
            raise BoomiAPIError(f"❌ Boomi API error {response.status_code} for {path}{suffix}")
        return response

    def _request(
        self, method: str, path: str, *, http: httpx.Client | None = None, **kwargs: Any
    ) -> dict:
        response = self._raw_request(method, path, http=http, **kwargs)
        try:
            return response.json()
        except ValueError as exc:
            raise BoomiAPIError(
                "❌ Malformed response from Boomi API — expected JSON. "
                "Check the Accept header and API availability."
            ) from exc

    def query(self, object_type: str, query_filter: dict | None = None) -> dict:
        body: dict = {"QueryFilter": query_filter} if query_filter else {}
        return self._request("POST", f"/{object_type}/query", json=body)

    def query_more(self, object_type: str, token: str) -> dict:
        # The APIM queryMore endpoint expects the queryToken as the RAW request
        # body (text/plain). Sending it as JSON yields "Query token is not valid".
        return self._request(
            "POST",
            f"/{object_type}/queryMore",
            content=token,
            headers={"Content-Type": "text/plain"},
        )

    def paginate(
        self,
        object_type: str,
        query_filter: dict | None = None,
        *,
        max_records: int = 0,
        show_progress: bool | None = None,
        description: str | None = None,
    ) -> list[dict]:
        """Fetch every page of a query and return the merged record list.

        max_records=0 means unlimited. When the cap is hit a warning is printed
        to stderr so piped stdout stays clean. Repeated identical queries within
        one client lifetime are served from a lock-guarded cache.

        Guards against a Boomi bug where the queryToken cursor repeats with no
        new data — the one scenario that could otherwise loop forever.
        """
        if show_progress is None:
            show_progress = self.show_progress
        label = description or f"Fetching {object_type}..."

        cache_key = (object_type, json.dumps(query_filter, sort_keys=True), max_records)
        with self._cache_lock:
            cached = self._cache.get(cache_key)
        if cached is not None:
            return list(cached)

        if show_progress:
            # The progress bar below only appears once pagination starts; the
            # spinner covers the first request so slow fetches never look hung.
            with err_console.status(f"⠋ {label}"):
                first = self.query(object_type, query_filter)
        else:
            first = self.query(object_type, query_filter)
        records: list[dict] = list(first.get("result") or [])
        token = first.get("queryToken")
        total = int(first.get("numberOfResults") or len(records))

        progress: Progress | None = None
        task_id = None
        if token and show_progress:
            progress = Progress(
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TextColumn("{task.completed} records"),
                console=err_console,
                transient=True,
            )
            progress.start()
            task_id = progress.add_task(label, total=total or None, completed=len(records))

        try:
            while token and (max_records == 0 or len(records) < max_records):
                time.sleep(self.delay)
                page = self.query_more(object_type, token)
                page_records = page.get("result") or []
                records.extend(page_records)
                next_token = page.get("queryToken")
                # Infinite-loop guard: if the cursor repeats AND no new data
                # came back, Boomi is misbehaving — abort rather than spin.
                if next_token == token and not page_records:
                    raise PaginationError(
                        "❌ Pagination cursor repeated with no data — possible Boomi API "
                        f"bug. Aborting to prevent infinite loop. (token={token!r})"
                    )
                token = next_token
                if progress is not None and task_id is not None:
                    progress.update(task_id, completed=len(records))
        finally:
            if progress is not None:
                progress.stop()

        if max_records and (token or len(records) > max_records):
            records = records[:max_records]
            err_console.print(
                f"⚠️  Results capped at {max_records}. Use --max-records 0 for all records."
            )
        with self._cache_lock:
            self._cache[cache_key] = records
        return list(records)

    # ------------------------------------------------------------------ #
    # Phase 1: key lookup by prefix
    # ------------------------------------------------------------------ #

    def query_api_keys(
        self,
        prefix: str,
        *,
        max_records: int = 0,
    ) -> list[dict]:
        """Phase 1 \u2014 list ApiKey records whose ``key`` starts with ``prefix``.

        The server-side ``key LIKE '<prefix>%'`` filter narrows the result to a
        tiny set (a 5-char hex prefix collides rarely), so this single query
        almost never paginates. Each record already includes ``key``,
        ``applicationId`` and the ``enabled``/``deleted`` flags.
        """
        query_filter = _key_prefix_filter(prefix)
        return self.paginate(
            APIKEY_OBJECT,
            query_filter,
            max_records=max_records,
            description="Searching API keys...",
        )

    # ------------------------------------------------------------------ #
    # Phase 2: resolve application names
    # ------------------------------------------------------------------ #

    def fetch_application(self, application_id: str) -> dict | None:
        """Phase 2 (single) \u2014 resolve one application by id, or None if absent."""
        time.sleep(self.delay)  # be polite between calls within a worker
        result = self.query(APPLICATION_OBJECT, _application_filter(application_id))
        records = result.get("result") or []
        return records[0] if records else None

    def fetch_applications(
        self,
        application_ids: list[str],
        *,
        show_progress: bool | None = None,
    ) -> dict[str, dict]:
        """Phase 2 \u2014 resolve application records concurrently via a thread pool.

        Returns a ``{applicationId: applicationRecord}`` map. Each worker
        resolves one application independently; per-worker retry handles
        429/5xx. An application that 404s or returns nothing is skipped rather
        than failing the whole run. Auth failures are fatal and propagate.
        """
        if show_progress is None:
            show_progress = self.show_progress
        resolved: dict[str, dict] = {}
        resolved_lock = threading.Lock()
        unique_ids = list(dict.fromkeys(aid for aid in application_ids if aid))
        total = len(unique_ids)
        if total == 0:
            return resolved

        progress: Progress | None = None
        task_id = None
        if show_progress:
            progress = Progress(
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TextColumn("{task.completed}/{task.total} applications"),
                console=err_console,
                transient=True,
            )
            progress.start()
            task_id = progress.add_task("Resolving applications...", total=total)

        def worker(app_id: str) -> tuple[str, dict | None]:
            try:
                return app_id, self.fetch_application(app_id)
            except BoomiAuthError:
                raise  # auth failure is fatal \u2014 let it propagate and abort
            except BoomiAPIError as exc:
                # One bad application must not sink the rest; note and skip.
                err_console.print(f"\u26a0\ufe0f  Skipped application {app_id}: {exc}")
                return app_id, None

        try:
            with ThreadPoolExecutor(max_workers=self.workers) as executor:
                futures = {executor.submit(worker, aid): aid for aid in unique_ids}
                for future in as_completed(futures):
                    app_id, record = future.result()
                    if record is not None:
                        with resolved_lock:
                            resolved[app_id] = record
                    if progress is not None and task_id is not None:
                        progress.advance(task_id)
        finally:
            if progress is not None:
                progress.stop()

        if self._rate_limit_hits:
            err_console.print(
                "⚠️  429s detected — consider reducing --workers "
                f"(current: {self.workers})"
            )
        return resolved

    # ------------------------------------------------------------------ #
    # Enrichment: plan / environment / API names (best-effort)
    # ------------------------------------------------------------------ #

    def fetch_plans(
        self, plan_ids: list[str], *, show_progress: bool | None = None
    ) -> dict[str, str]:
        """Resolve ``planId -> plan name`` via the APIM ``Plan`` object.

        Best-effort: returns ``{}`` (with a warning) on any API error so a
        missing plan never breaks the core key lookup. Returns ``{}`` without a
        request when no plan ids are present.
        """
        if not any(plan_ids):
            return {}
        try:
            records = self.paginate(
                PLAN_OBJECT,
                show_progress=bool(show_progress),
                description="Resolving plans...",
            )
        except BoomiAPIError as exc:
            err_console.print(f"⚠️  Could not resolve plan names: {exc}")
            return {}
        plans: dict[str, str] = {}
        for record in records:
            plan_id = record.get("planId") or record.get("id")
            if plan_id:
                plans[str(plan_id)] = record.get("name") or ""
        return plans

    def fetch_environments(
        self, environment_ids: list[str], *, show_progress: bool | None = None
    ) -> dict[str, str]:
        """Resolve ``environmentId -> environment name`` via the Platform API.

        Best-effort (see ``fetch_plans``). Environments are few, so a single
        unfiltered query is fetched and mapped by id.
        """
        if not any(environment_ids):
            return {}
        try:
            result = self._request(
                "POST", f"/{ENVIRONMENT_OBJECT}/query", http=self._platform_http, json={}
            )
        except BoomiAPIError as exc:
            err_console.print(f"⚠️  Could not resolve environment names: {exc}")
            return {}
        environments: dict[str, str] = {}
        for record in result.get("result") or []:
            env_id = record.get("id")
            if env_id:
                environments[str(env_id)] = record.get("name") or ""
        return environments

    def fetch_apis(
        self, api_ids: list[str], *, show_progress: bool | None = None
    ) -> dict[str, dict]:
        """Resolve ``apiId -> {name, published_name}`` via the Platform API.

        Each API is a Platform ``Component`` fetched as XML (concurrently); the
        root ``name`` attribute is the API name and ``publicationInfo/@title``
        is the published name. Best-effort per API: a component that fails to
        fetch/parse is skipped rather than failing the run.
        """
        if show_progress is None:
            show_progress = self.show_progress
        unique_ids = list(dict.fromkeys(aid for aid in api_ids if aid))
        if not unique_ids:
            return {}

        resolved: dict[str, dict] = {}
        resolved_lock = threading.Lock()

        progress: Progress | None = None
        task_id = None
        if show_progress:
            progress = Progress(
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TextColumn("{task.completed}/{task.total} APIs"),
                console=err_console,
                transient=True,
            )
            progress.start()
            task_id = progress.add_task("Resolving APIs...", total=len(unique_ids))

        def worker(api_id: str) -> tuple[str, dict | None]:
            try:
                time.sleep(self.delay)
                response = self._raw_request(
                    "GET",
                    f"/{COMPONENT_OBJECT}/{api_id}",
                    http=self._platform_http,
                    headers={"Accept": "application/xml"},
                )
                return api_id, _parse_component(response.text)
            except BoomiAuthError:
                raise  # auth failure is fatal — propagate and abort
            except BoomiAPIError as exc:
                err_console.print(f"⚠️  Skipped API {api_id}: {exc}")
                return api_id, None

        try:
            with ThreadPoolExecutor(max_workers=self.workers) as executor:
                futures = {executor.submit(worker, aid): aid for aid in unique_ids}
                for future in as_completed(futures):
                    api_id, record = future.result()
                    if record is not None:
                        with resolved_lock:
                            resolved[api_id] = record
                    if progress is not None and task_id is not None:
                        progress.advance(task_id)
        finally:
            if progress is not None:
                progress.stop()
        return resolved


def _parse_component(xml_text: str | None) -> dict | None:
    """Extract ``{name, published_name}`` from a Platform Component XML payload.

    Parsed with ``defusedxml`` (not the stdlib ElementTree, which is documented
    as unsafe against maliciously constructed data) so a misbehaving or
    compromised upstream cannot mount a billion-laughs / entity-expansion DoS
    against the worker. Returns ``None`` if the payload is empty, not parseable,
    or contains forbidden constructs (DTDs/entities).
    """
    if not xml_text:
        return None
    try:
        root = ET.fromstring(xml_text)
    except (ET.ParseError, DefusedXmlException):
        return None
    name = root.attrib.get("name", "")
    published_name = ""
    meta_title = ""
    for element in root.iter():
        # Strip the XML namespace ("{ns}tag") to match on the local name.
        local = element.tag.split("}")[-1]
        if local == "publicationInfo":
            # Proxy APIs (webservice.external) carry the published title here.
            published_name = element.attrib.get("title", "") or element.attrib.get("basePath", "")
            break
        if local == "metaInfo" and not meta_title:
            # Real APIs (webservice) carry the published title in metaInfo
            # instead; remember it as a fallback if no publicationInfo exists.
            meta_title = element.attrib.get("title", "")
    published_name = published_name or meta_title
    if not name and not published_name:
        return None
    return {"name": name, "published_name": published_name}


def _key_prefix_filter(prefix: str) -> dict:
    """Build a server-side QueryFilter: ApiKey ``key LIKE '<prefix>%'``.

    Re-validates the prefix here, not only at the CLI layer, so the LIKE filter
    cannot be widened by a library caller passing ``%``, ``_``, whitespace, or
    quotes. Defense-in-depth: the masking guarantees only hold if the result
    set is the one we intended.
    """
    if not prefix or not _VALID_PREFIX.match(prefix):
        raise ValueError(
            "Key prefix must be non-empty and alphanumeric only "
            "(no LIKE wildcards such as '%' or '_')."
        )
    return {
        "expression": {
            "operator": "LIKE",
            "property": "key",
            "argument": [f"{prefix}%"],
        }
    }


def _application_filter(application_id: str) -> dict:
    """Build a server-side QueryFilter: Application ``applicationId EQUALS <id>``."""
    return {
        "expression": {
            "operator": "EQUALS",
            "property": "applicationId",
            "argument": [application_id],
        }
    }
