# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Enriched `find` results with five extra fields: **API Name** and **API
  Published Name** (Platform API `Component`), **Environment** (Platform API
  `Environment`), and **Plan** (APIM `Plan`). The key generation timestamp is
  shown as **Generated At**.
- Phase 3 enrichment also calls the AtomSphere **Platform API**
  (`/api/rest/v1/{accountId}`, same credentials). Enrichment is best-effort: if
  the token lacks Platform API access, those columns show `—` and the core key
  lookup still succeeds.
- `Dockerfile` (multi-stage, non-root, Python 3.13-slim) and `.dockerignore` so
  the CLI can run without a local Python install via
  `docker run --rm -e BOOMI_ACCOUNT_ID -e BOOMI_USERNAME -e BOOMI_API_TOKEN boomi-keyfinder find --key-prefix <PREFIX>`.
  Added `make docker-build` / `make docker-run` targets and a README section.

### Security

- Default-allow only `*.boomi.com` hosts for `BOOMI_BASE_URL` so credentials
  cannot be redirected to an attacker-controlled endpoint; an explicit
  `BOOMI_ALLOW_INSECURE_HOST=1` opt-out targets another HTTPS host.
- Sanitize CSV output: strip control characters (terminal-injection) and prefix
  cells starting with `= + - @` (spreadsheet formula injection).
- Validate `--delay` (>= 0), `--workers` (1–64), `--max-records` (>= 0), and
  `--format` before any network call — a negative `--delay` previously crashed
  with a traceback and a huge `--workers` spawned an unbounded thread pool. The
  worker count is also clamped in the client for library callers.
- Reject non-`https://` `BOOMI_BASE_URL` values so the API token can never be
  sent over cleartext, and documented `BOOMI_BASE_URL` as a trust boundary.
- Re-validate the key prefix inside the client (`_key_prefix_filter`), not only
  at the CLI, so a library caller cannot inject LIKE wildcards (`%`/`_`) to
  broaden the server-side query.
- Parse Platform `Component` XML with `defusedxml` instead of the stdlib
  ElementTree, removing the entity-expansion (billion-laughs) DoS risk.
- Stop collecting `generatedBy` (real user emails) onto result rows — it was
  never displayed; this keeps the PII out of memory entirely.
- Pinned upper bounds on dependencies and added a Dependabot config.
- Added `SECURITY.md` (disclosure policy + security model) and expanded the
  README Security section (trusted-host, least-privilege token, Windows caveat).

## [0.1.0] - 2026-06-12

### Added

- `find --key-prefix <PREFIX>` — find the application owning a Boomi API
  Management `ApiKey` whose `key` starts with a 5-character prefix.
- Targets the API Management API (`/apim/api/rest/v1/{accountId}`): Phase 1
  queries `APIKey` with a server-side `key LIKE '<prefix>%'` filter, Phase 2
  resolves owning `Application` records concurrently (`--workers`, default 4).
- Fail-fast prefix validation (exactly 5 alphanumeric chars) before any
  network activity.
- Active-only search by default (status derived from the `enabled`/`deleted`
  flags), with `--include-disabled` and `--include-deleted` to widen the search.
- Transparent pagination (raw-token `queryMore`) with a repeated-cursor
  infinite-loop guard and a lock-guarded per-run cache.
- Rate-limit / 5xx retry with exponential backoff (per worker) and `--delay`.
- Output formats: `table` (status-colored), `json`, `csv`, with `--output`
  and `--force`; progress on stderr keeps piped stdout clean.
- Key masking (`ab12x••••••••••`) enforced everywhere; token masking in errors.
- `init` (chmod 600 config) and `version` commands.

[Unreleased]: https://github.com/jfdaniel77/boomi-keyfinder/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/jfdaniel77/boomi-keyfinder/releases/tag/v0.1.0
