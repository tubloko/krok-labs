# VPS deploy runbook

One VPS (Hetzner CX32, Ubuntu 24.04) runs everything with docker compose
(`deploy/docker-compose.prod.yml`). Only Caddy is reachable from the internet; it terminates
HTTPS and proxies to the web app, which holds the password. The engine API and Postgres
live on an internal bridge network with no published ports.

| Service | Image | Role |
|---|---|---|
| `postgres` | postgres:17 | database, volume `postgres_data`; creates the app role `krok_app` on first start |
| `migrate` | engine | one-shot `alembic upgrade head` as the owner role, runs on every `up` before the API and scanner |
| `engine-api` | engine | `engine api serve` on 0.0.0.0:8777 inside its container only |
| `scanner` | engine | `engine scanner start`, 24/7 (pass at minute 1 of every UTC hour) |
| `web` | web | Next.js standalone on :3000, talks to `http://engine-api:8777` |
| `caddy` | caddy:2 | ports 80/443, Let's Encrypt for `SITE_ADDRESS` |
| `engine-cli` | engine | not started by `up`; target of `run --rm` for cron and manual CLI work |

Host cron (`/etc/cron.d/krok-labs`, from `deploy/crontab`), all UTC: every 30 minutes the
scanner dead-man check, 02:10 Postgres dump, 02:30 `engine data-update`; the 06:00 research
batch is shipped commented out (decisions journal 2026-11-08). Logs go to
`/opt/krok-labs/logs/`.

Inside the engine image: code at `/app` (the contents of `apps/engine`), venv at
`/app/.venv`, market config `/app/config/market.toml`, release provenance `/app/RELEASE`,
parquet archive `/data` (volume `krok_data`), research reports `/artifacts` (volume
`krok_artifacts`, which deploy.sh also fills with your workstation's final-test and validation
reports; see "Research artifacts").

Every service logs to Docker's json-file driver rotated at 10 MB x 3 files, and the
long-running ones have memory limits sized for a 2 GB VPS: scanner 600m, engine-api
400m, web 400m, postgres 512m. All are defaults; override them in `.env.prod`
(`LOG_MAX_SIZE`, `LOG_MAX_FILE`, `SCANNER_MEM_LIMIT`, `ENGINE_API_MEM_LIMIT`,
`WEB_MEM_LIMIT`, `POSTGRES_MEM_LIMIT`). A container that hits its limit is killed and
restarted (`restart: unless-stopped`); `docker inspect <container> | grep OOMKilled` tells.

All commands below use this shorthand on the server, from `/opt/krok-labs`:

```sh
COMPOSE="docker compose -f deploy/docker-compose.prod.yml --env-file .env.prod"
```

## Prerequisites

- The server exists, created with your SSH public key; you know its IPv4 address.
- `ssh root@<server-ip>` works from your workstation.
- Optional: a Hetzner Cloud Firewall allowing only 22, 80, 443 inbound (a second layer
  in front of ufw).

## First deploy

1. Provision the server (Docker, ufw, fail2ban, unattended upgrades, UTC):

   ```sh
   ssh root@<server-ip> 'bash -s' < deploy/setup-vps.sh
   ```

2. Ship the code (this first run stops after the rsync, because `.env.prod` is missing):

   ```sh
   deploy/deploy.sh <server-ip>
   ```

3. Create the production env on the server with real secrets:

   ```sh
   ssh root@<server-ip>
   cd /opt/krok-labs
   cp deploy/.env.prod.example .env.prod && chmod 600 .env.prod
   openssl rand -hex 32   # once per secret: POSTGRES_PASSWORD, POSTGRES_APP_PASSWORD, SESSION_SECRET
   nano .env.prod
   ```

   - `POSTGRES_APP_PASSWORD` (a different secret from `POSTGRES_PASSWORD`) must also be
     pasted into `KROK_DATABASE_URL`, whose user is `krok_app` ("Database roles" below).
   - `SITE_ADDRESS`: the IP with dashes plus `.sslip.io`, e.g. `203-0-113-7.sslip.io`.
   - `KROK_WEB_PASSWORD`: long; this page is on the public internet.
   - `KROK_ANTHROPIC_API_KEY`: the real key.
   - `KROK_TELEGRAM_BOT_TOKEN`, `KROK_TELEGRAM_CHAT_ID`, `KROK_PUBLIC_URL` (optional):
     signal and live-halt messages from the scanner; empty token or chat id disables them.
     Like every `KROK_` variable they reach the engine containers through `env_file`.

4. Deploy for real (build, migrate, start, install cron):

   ```sh
   deploy/deploy.sh <server-ip>
   ```

5. Once only, download the candle archive and seed the scanner (about an hour):

   ```sh
   ssh root@<server-ip> /opt/krok-labs/deploy/bootstrap-data.sh
   ```

6. Verify:

   ```sh
   ssh root@<server-ip>
   cd /opt/krok-labs && $COMPOSE ps          # all running, engine-api and web "healthy"
   $COMPOSE exec engine-api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8777/v1/health').read().decode())"
   ```

   The health answer names the deployed `release` (commit, dirty flag, time); the web's
   header strip shows the short commit too.

   Then open `https://<ip-with-dashes>.sslip.io` and sign in. The first request may take a
   few seconds while Caddy obtains the certificate.

## Update

Re-run `deploy/deploy.sh <server-ip>` from the repo root on your workstation. It rsyncs the working
tree (deploy is whatever is checked out, normally HEAD of `main`), rebuilds images, runs
migrations through the `migrate` service, recreates changed containers, re-asserts the
database role (`deploy/upgrade-db-role.sh`), copies the research artifacts and installs the
crontab. `.env.prod`, `backups/`, `logs/` and `shipped-artifacts/` on the server are never
deleted.

Release provenance: deploy.sh writes `RELEASE` at the repo root (`commit=` from
`git rev-parse HEAD`, `dirty=`, `deployed_at=` UTC; gitignored) before the rsync, so it
travels with the tree and is baked into the engine image; `/v1/health` reports it. A working
tree with uncommitted changes is refused with a prompt, since the commit would not describe
what runs; answer `y`, or set `ALLOW_DIRTY=1`, to ship it anyway, recorded as `dirty=true`.

## Research artifacts

The final-test exams (`artifacts/final-test/`) and validation reports
(`artifacts/validation/`) are small markdown files produced on your workstation. deploy.sh rsyncs
both directories to `/opt/krok-labs/shipped-artifacts/` (no `--delete`) and then copies them
into the `krok_artifacts` volume with a one-shot helper run of the engine image:

```sh
$COMPOSE run --rm --no-deps -T -v /opt/krok-labs/shipped-artifacts:/shipped:ro \
  engine-cli sh -c 'cp -R /shipped/. /artifacts/'
```

So every engine container sees them under `/artifacts/final-test` and `/artifacts/validation`,
next to whatever the server writes there itself (a same-named file from your workstation wins; nothing
is deleted). The copy runs as the image's `krok` user, which owns the volume.

## Database roles

The engine connects as `krok_app`, a role with data access only: SELECT/INSERT/UPDATE/DELETE
on the tables of schema `public` (and their sequences), no DDL, no CREATE DATABASE or ROLE,
and `audit_events` append-only (no UPDATE or DELETE). Migrations, backups and restores run as
the owner role `POSTGRES_USER`: the `migrate` service builds its own owner URL from the
`POSTGRES_` values, overriding `KROK_DATABASE_URL`. The role passwords are blanked in every
engine container's environment, so the app processes never see the owner password.

The role and its grants live in `deploy/postgres/app-role.sql` (idempotent). It runs when
the postgres container initializes an empty volume (`deploy/postgres/initdb/`), and
deploy.sh runs it again after every `up` through `deploy/upgrade-db-role.sh`, which also
resets `krok_app`'s password to `POSTGRES_APP_PASSWORD` and re-applies the revokes on tables
created since (the `audit_events` revoke needs the table to exist, so on a fresh install it
lands on that first deploy, right after the first migration).

Upgrading a deployment created before this role existed (once):

1. On the server, add `POSTGRES_APP_PASSWORD=<openssl rand -hex 32>` to `.env.prod`. Leave
   `KROK_DATABASE_URL` on the owner for now. (Without the variable every compose command
   refuses to run.)
2. From your workstation: `deploy/deploy.sh <server-ip>`. Postgres is recreated with the new mounts
   (data untouched; the init script does not run on an existing volume) and the deploy's
   `deploy/upgrade-db-role.sh` step creates `krok_app` with its grants.
3. On the server, switch the URL to the new role and recreate the engine containers:

   ```sh
   nano .env.prod   # KROK_DATABASE_URL=postgresql+psycopg://krok_app:<POSTGRES_APP_PASSWORD>@postgres:5432/krok
   $COMPOSE up -d --force-recreate engine-api scanner
   $COMPOSE logs --tail=50 scanner engine-api   # no "permission denied"
   ```

The local development compose (`docker-compose.yml`) keeps the single `krok` superuser.
## Logs

```sh
$COMPOSE logs -f --tail=200 scanner        # or engine-api, web, caddy, postgres
$COMPOSE logs --since 2h engine-api
tail -f /opt/krok-labs/logs/research.log   # cron jobs: backup.log, data-update.log, research.log
```

Container logs are rotated by Docker (10 MB x 3 per container, see above). The cron log
files grow by a few KB a day (`heartbeat.log` ~10 KB); truncate them by hand if they ever
matter.

## Scanner dead-man check

`engine scanner heartbeat-check --max-age-minutes 90`, every 30 minutes from host cron in a
one-shot `engine-cli` container started with `--no-deps`, so it neither waits on nor
restarts anything it checks. It reads the newest `scanner_runs` row and exits 1 with a
Telegram alert ("Scanner heartbeat failed") when that pass is older than 90 minutes, when it
failed, or when the database cannot be read at all. It repeats every 30 minutes until a good
pass lands. Without Telegram configured it only logs (`logs/heartbeat.log`). It cannot
report a stopped Docker daemon or a dead server: that needs a check from outside the box.

## Manual engine commands

```sh
$COMPOSE run --rm engine-cli engine research status
$COMPOSE run --rm engine-cli engine research approve --hypothesis <id-prefix>
$COMPOSE run --rm engine-cli engine scanner run-once
```

## Backups

`deploy/backup.sh` dumps Postgres daily to `/opt/krok-labs/backups/krok-<UTC timestamp>.sql.gz`
and keeps 14 days. Those dumps sit on the same disk as the database, so they do not survive
losing the server: your workstation pulls them off the box daily.

`deploy/pull-backups.sh <server-ip>` rsyncs the finished dumps to `~/krok-backups/`
(`KROK_BACKUP_DIR` overrides), keeps the newest 30 (`KEEP_COUNT`) and checks that the newest
one is a valid gzip. It needs key-based ssh to `root@<server-ip>` that never prompts.

To run it daily at 10:00 local time with launchd (once, on your workstation):

```sh
cp deploy/com.kroklabs.backup-pull.plist ~/Library/LaunchAgents/
nano ~/Library/LaunchAgents/com.kroklabs.backup-pull.plist   # replace /Users/YOU, the repo path, SERVER_HOST
launchctl load ~/Library/LaunchAgents/com.kroklabs.backup-pull.plist
launchctl start com.kroklabs.backup-pull     # one run now; output in ~/Library/Logs/krok-backup-pull.log
```

A run missed while the workstation sleeps happens at the next wake. If the repository is under
`~/Documents` or `~/Desktop`, macOS privacy may block launchd's bash from reading the
script: then grant `/bin/bash` Full Disk Access or copy the script to `~/bin`.

The parquet archive needs no backup; `engine data-update` re-downloads it.

### Restore

```sh
cd /opt/krok-labs
$COMPOSE stop scanner engine-api web
gunzip -c backups/krok-<timestamp>.sql.gz \
  | $COMPOSE exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$POSTGRES_DB"'
$COMPOSE up -d
```

Dumps are taken with `--clean --if-exists`, so they replace the existing objects in place.
`up -d` runs `migrate` again, which brings an older dump's schema to head. The dump carries
the tables' grants but not the role itself: after restoring onto a fresh server, run
`deploy/upgrade-db-role.sh` (or a deploy) before the engine containers start serving.

## Swap sslip.io for a real domain

1. Create an A record for the domain (e.g. `krok.example.com`) pointing at the server IP.
2. Set `SITE_ADDRESS=krok.example.com` in `/opt/krok-labs/.env.prod`.
3. `$COMPOSE up -d caddy` — Caddy gets a new certificate on the first request.

## Security checklist

- Exposed to the internet: 22 (SSH, key-only, fail2ban), 80 (redirects to HTTPS, ACME),
  443 (Caddy). Nothing else: ufw denies other inbound traffic and the compose file
  publishes only Caddy's ports. Docker writes its own iptables rules that bypass ufw for
  published ports, which is exactly why no other service may ever get a `ports:` entry.
- The engine API has no auth; it listens on 0.0.0.0 only inside its container
  (`KROK_ENGINE_API_HOST`, set for `engine-api` alone) and is reachable only from the
  compose network. Postgres likewise.
- The web container receives only `KROK_WEB_PASSWORD`, `SESSION_SECRET` and
  `ENGINE_API_BASE_URL`; it never sees the database URL or the Anthropic key.
- `.env.prod` is mode 600, lives only on the server, and is excluded from rsync and git.
- The engine talks to Postgres as `krok_app` (no DDL, append-only audit), never as the owner
  ("Database roles").
- The login is throttled per client address (Caddy's `X-Forwarded-For`): 5 wrong passwords
  within 15 minutes and that address gets 429 with `Retry-After` until the oldest failure
  ages out; a correct password clears it. The counter lives in the web process and resets
  when the web container restarts.
- Consider disabling SSH password login (`PasswordAuthentication no`) once key login is
  confirmed; Hetzner images created with a key usually already do.
- Phase 4 (real money): exchange API keys must be created WITHOUT withdrawal permission and,
  if Binance allows, restricted to the server's IP.
