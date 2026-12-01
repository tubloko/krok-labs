# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's
[private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
("Report a vulnerability" on the repository's Security tab), not in public issues.
This is a paused personal research project: reports are read on a best-effort basis and
there is no guaranteed response time.

## Scope and supported versions

Only the `main` branch is maintained. There are no releases.

## Operating notes for anyone running this code

- Secrets live only in environment files (`.env`, `apps/web/.env.local`, `.env.prod`), all
  gitignored. The committed `*.example` files contain placeholders only.
- Exchange API keys must never have withdrawal rights; restrict them to trusted IPs.
  Testnet is the default (`KROK_BINANCE_TESTNET=true`) and live entries are disabled in
  `apps/engine/config/risk.toml`.
- The engine HTTP API has **no authentication**. Bind it to `127.0.0.1` (the default) or to
  an internal container network that publishes no port. Only the web app may reach it.
- The web app is protected by a single password and an encrypted session cookie; use a long
  password and a random `SESSION_SECRET` of at least 32 characters, and serve it over HTTPS.
- If a machine holding exchange keys may be compromised, delete the API key on the exchange
  first and investigate second.
