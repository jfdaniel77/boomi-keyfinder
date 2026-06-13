# Contributing

Thanks for your interest in improving **boomi-keyfinder**.

## Development setup

Requires Python 3.10+.

```bash
git clone https://github.com/jfdaniel77/boomi-keyfinder
cd boomi-keyfinder
make install        # pip install -e ".[dev]"
```

## Running tests

```bash
make test           # pytest + coverage, fails below 80%
make coverage       # HTML coverage report in htmlcov/
make lint           # ruff
```

All HTTP is mocked with `respx` — tests never hit the real Boomi API. Add your
credentials to a local `.env` (gitignored) only for manual end-to-end checks.

## Pull request guidelines

- Any user-visible change needs **both a unit test and an integration test**.
- Add a `CHANGELOG.md` entry under `[Unreleased]` (Keep a Changelog / SemVer).
- Keep `ruff check .` clean and coverage at or above 80%.
- Use type hints; keep functions small and single-purpose; use `pathlib.Path`
  for file paths.

## Security & privacy rules

- **Never display a full subscription key.** Output is masked after the prefix
  (`ab12x••••••••••`). Masking is enforced in `analyzers/key_matcher.py` and
  again in `formatters.py`.
- **Never log or print API tokens.** Mask them in errors.
- **No real identities.** Code, fixtures, comments, and docs must use only
  generic placeholder values (e.g. `acme_hr_system`, `admin@example.com`,
  `ACME-123456`, prefixes like `ab12x`). No real organization, person, or
  system names anywhere.

## Reporting issues

Open an issue describing the behavior, expected result, and reproduction steps.
Never paste real keys, tokens, or account identifiers into an issue.
