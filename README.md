# boomi-keyfinder

[![CI](https://github.com/jfdaniel77/boomi-keyfinder/actions/workflows/ci.yml/badge.svg)](https://github.com/jfdaniel77/boomi-keyfinder/actions/workflows/ci.yml)
![coverage](https://img.shields.io/badge/coverage-80%25%2B-brightgreen)

A minimal CLI that answers one question:

> **Given the first 5 characters of an API key, which application owns an
> active API key with that prefix in Boomi API Management?**

You hand it a 5-character key prefix; it tells you the owning application, the
key's status, the API it belongs to (name + published name), the environment,
the plan, the company, and when the key was generated — searching **active**
keys only by default.

## Why

API keys are secret, so all you ever have in a log, ticket, or alert is the
first few characters. `boomi-keyfinder` turns that fragment into the answer
"this is `acme_hr_system`'s key" without ever displaying or storing the full
key.

## Install

```bash
pip install -e ".[dev]"   # from a clone
```

Requires Python 3.10+.

## Run with Docker

No Python on the machine? Run it in a container instead — handy when you just
need a quick answer (e.g. while triaging an alert) without setting up a venv.

```bash
# 1. Build the image
docker build -t boomi-keyfinder .

# 2. Run the CLI in a throwaway container, forwarding your credentials
docker run --rm \
  -e BOOMI_ACCOUNT_ID -e BOOMI_USERNAME -e BOOMI_API_TOKEN \
  boomi-keyfinder find --key-prefix ab12x
```

Notes:

- `--rm` discards the container after each run; `-e` forwards credentials from
  your current shell **without baking them into the image**. Make sure they are
  exported first (e.g. `set -a; source .env; set +a`).
- To write a report out of the container, mount a directory and point
  `--output` at it:

  ```bash
  docker run --rm \
    -e BOOMI_ACCOUNT_ID -e BOOMI_USERNAME -e BOOMI_API_TOKEN \
    -v "$PWD/out:/out" \
    boomi-keyfinder find --key-prefix ab12x --format csv --output /out/result.csv
  ```

- The image runs as a non-root user and contains only the runtime (no tests or
  dev tools). `make docker-build` and `make docker-run ARGS="find --key-prefix ab12x"`
  wrap these commands.

## Quickstart

```bash
# 1. Provide credentials (env vars, .env, or the config file — see below)
cp .env.example .env        # then edit .env

# 2. Find the application owning a key prefix
boomi-keyfinder find --key-prefix ab12x
```

```text
⠋ Searching API keys...                           ← spinner on the first request
Resolving applications... ██████████ 2/2 applications

┌────────────────┬─────────────────┬────────┬────────────┬────────────────────┬───────────────────┬────────┬───────────┬──────────────────────┐
│ Application    │ Key Preview     │ Status │ API Name   │ API Published Name │ Environment       │ Plan   │ Company   │ Generated At         │
├────────────────┼─────────────────┼────────┼────────────┼────────────────────┼───────────────────┼────────┼───────────┼──────────────────────┤
│ acme_hr_system │ ab12x•••••••••• │ Active │ Orders API │ Acme Orders Public │ Production        │ Silver │ Acme Corp │ 2025-01-15T09:00:00Z │
└────────────────┴─────────────────┴────────┴────────────┴────────────────────┴───────────────────┴────────┴───────────┴──────────────────────┘
✓ 1 match found.
```

The columns are:

| Column               | Source                                                        |
| -------------------- | ------------------------------------------------------------- |
| `Application`        | Owning application name (APIM `Application`).                  |
| `Key Preview`        | The prefix + a fixed mask — the full key is never shown.       |
| `Status`             | `Active` / `Disabled` / `Deleted` (see below).                |
| `API Name`           | The API component name (Platform API `Component`).            |
| `API Published Name` | The published API title (`publicationInfo/@title`).           |
| `Environment`        | The deployment environment name (Platform API `Environment`). |
| `Plan`               | The subscription plan name (APIM `Plan`).                     |
| `Company`            | The application's company name.                               |
| `Generated At`       | When the API key was generated.                               |

Input is validated **before any network call** — a bad prefix fails in
milliseconds:

```text
❌ Prefix must be exactly 5 characters. Got: 3
❌ Prefix must be alphanumeric only. Got: ab!2x
```

## The `find` command

```bash
boomi-keyfinder find --key-prefix ab12x
```

| Flag                  | Default     | Purpose                                              |
| --------------------- | ----------- | ---------------------------------------------------- |
| `--key-prefix`        | (required)  | First 5 characters of the API key (alphanumeric).    |
| `--include-disabled`  | off         | Also search disabled API keys.                       |
| `--include-deleted`   | off         | Also search deleted API keys.                        |
| `--workers`           | 4           | Concurrent application-resolve workers.              |
| `--delay`             | 0.1         | Seconds between API calls per worker.                |
| `--max-records`       | 0 (all)     | Safety cap on the key query.                         |
| `--format`            | table       | `table` \| `json` \| `csv`.                          |
| `--output`            | (stdout)    | Write `json`/`csv` to a file.                        |
| `--force`             | off         | Overwrite the output file without prompting.         |

### Active-only by default

Boomi API Management has no active/expired/suspended status — a key's state is
derived from its `enabled` and `deleted` flags:

| State      | Meaning                          |
| ---------- | -------------------------------- |
| `Active`   | `enabled=true`, `deleted=false`  |
| `Disabled` | `enabled=false`, `deleted=false` |
| `Deleted`  | `deleted=true`                   |

Only **active** keys are searched unless you widen the net:

```bash
boomi-keyfinder find --key-prefix ab12x --include-disabled
boomi-keyfinder find --key-prefix ab12x --include-deleted
boomi-keyfinder find --key-prefix ab12x --include-disabled --include-deleted
```

No match? You get a hint:

```text
✗ No active API keys found matching prefix: zz000
   Tip: try --include-disabled or --include-deleted to widen search
```

### Workers — speed vs. API pressure

The owning applications are resolved concurrently. More workers is faster but
puts more pressure on the Boomi API:

```bash
boomi-keyfinder find --key-prefix ab12x --workers 8   # faster
boomi-keyfinder find --key-prefix ab12x --workers 1   # safe / debug
```

**If you see `429` rate-limit warnings, reduce `--workers`** (or raise
`--delay`).

### Output formats

```bash
boomi-keyfinder find --key-prefix ab12x --format json
boomi-keyfinder find --key-prefix ab12x --format csv --output result.csv
```

Spinner and progress bars always go to **stderr**, so `--format json` / `csv`
keep **stdout** clean for piping.

## How it works

`boomi-keyfinder` talks to the Boomi **API Management API**
(`https://api.boomi.com/apim/api/rest/v1/{accountId}`) — note the `/apim/`
prefix; this is a different API surface from the AtomSphere Platform API.

1. **Phase 1** — `POST /APIKey/query`, filtered server-side with
   `key LIKE '<prefix>%'`, returns matching `ApiKey` records. Each record
   already carries the full `key`, its `applicationId`, and the
   `enabled`/`deleted` flags, so the prefix match needs no per-record fetch.
2. **Phase 2** — `POST /Application/query` (`applicationId EQUALS <id>`) for
   each distinct owning application, run concurrently in a thread pool, to
   resolve human-readable application names and company details.
3. **Phase 3 (enrichment, best-effort)** — resolves the plan name (APIM
   `Plan`), and — via the AtomSphere **Platform API**
   (`https://api.boomi.com/api/rest/v1/{accountId}`, same credentials) — the
   environment name (`Environment`) and the API name + published name (the
   `Component` XML). If the token lacks Platform API access these columns show
   `—`; the core key lookup still succeeds.

The prefix match then runs client-side against the full keys, and the result is
status-filtered (active-only by default).

Pagination is handled transparently (the `queryToken` cursor, sent back as the
raw request body the APIM `queryMore` endpoint expects), with a guard that
aborts if Boomi ever returns a repeating cursor with no data.

## Security

- **The full key is never displayed.** Output is always masked after the
  prefix: `ab12x••••••••••` — a fixed 10-bullet mask regardless of key length.
  Masking is enforced in the analyzer and again in the formatters; CSV exports
  are masked too.
- API tokens are never logged or printed; they are masked in errors
  (`supe••••••••`).
- The config file at `~/.boomi-keyfinder/config.json` is created `chmod 600`,
  and the tool warns if it is world-readable. **On Windows, POSIX permission
  bits do not apply** — protect the file yourself (or prefer env vars).
- **Run it only on a trusted host.** To prefix-match, the tool retrieves the
  matching API key records from the server, so the full keys briefly transit
  the network and live in process memory before output is masked.
- **Use a least-privilege, read-only token.** Create a Boomi API token scoped to
  read-only APIM / Platform access rather than an admin token.
- **`BOOMI_BASE_URL` is a trust boundary.** Credentials are sent to whatever
  host it names; only `https://` URLs are accepted (`http://` is rejected) and
  only `*.boomi.com` hosts by default. Set `BOOMI_ALLOW_INSECURE_HOST=1` to
  target another HTTPS host (e.g. an internal proxy).

See [SECURITY.md](SECURITY.md) for the full security model and how to report a
vulnerability.

## Configuration

Priority (highest first):

1. CLI flags
2. Environment variables: `BOOMI_ACCOUNT_ID`, `BOOMI_USERNAME`,
   `BOOMI_API_TOKEN`, `BOOMI_WORKERS`
3. `~/.boomi-keyfinder/config.json` (written by `boomi-keyfinder init`)

```bash
boomi-keyfinder init   # prompts and stores credentials (chmod 600)
```

## Development

```bash
make install   # editable install with dev extras
make test      # pytest + coverage (fails under 80%)
make lint      # ruff
make build     # build sdist/wheel
```

All HTTP is mocked via `respx` — the test suite makes zero real API calls.

## License

MIT — see [LICENSE](LICENSE).
