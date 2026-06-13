# Security Policy

## Reporting a vulnerability

Please report security issues **privately**. Do not open a public issue for a
suspected vulnerability.

- Use [GitHub private vulnerability reporting](https://github.com/jfdaniel77/boomi-keyfinder/security/advisories/new)
  (Security → Advisories → "Report a vulnerability"), or
- Open a regular issue **only** to ask for a private contact channel — without
  any exploit details.

Please include a description, reproduction steps, and the impact. We aim to
acknowledge reports promptly and will coordinate a fix and disclosure timeline
with you.

## Supported versions

This project is pre-1.0 (alpha). Only the latest `main` is supported.

## Security model & trust boundaries

`boomi-keyfinder` authenticates to Boomi with your **username + full API
token** (HTTP Basic auth) and retrieves API key records. Understand these
boundaries before running it:

- **Run it only on a trusted host.** To prefix-match, Phase 1 asks the server
  for the matching API key records, which means the **full keys transit the
  network and live briefly in process memory** before output is masked. Output
  is always masked (`ab12x••••••••••`), but the host running the tool sees the
  plaintext keys in transit/memory.
- **`BOOMI_BASE_URL` is a trust boundary.** Your credentials are sent to
  whatever host this names. Only `https://` URLs are accepted (cleartext
  `http://` is rejected), and by default only Boomi's own domain (`*.boomi.com`)
  is allowed so the token cannot be redirected to an attacker-controlled
  endpoint. Set `BOOMI_ALLOW_INSECURE_HOST=1` to deliberately target another
  HTTPS host (e.g. an internal proxy) — an explicit, auditable opt-out.
- **Use a least-privilege token.** Create a Boomi API token scoped to
  **read-only** APIM / Platform access — not an admin token. This is the single
  most impactful control for a tool that holds credentials.
- **The config file** (`~/.boomi-keyfinder/config.json`) is created `chmod 600`
  on POSIX systems. **On Windows, POSIX permission bits do not apply** — protect
  the file (and prefer environment variables) yourself.
- **Tokens are never logged.** They are masked in errors and `__repr__`
  (`supe••••••••`).
