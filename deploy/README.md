# VM CI: staging and prod deploys on the VPS

`scripts/vm-ci.sh` runs on the VPS (no GitHub Actions). A systemd timer polls
origin every 2 minutes. For each environment it checks the branch, and if the
commit changed it builds, tests, swaps and health-checks only the services the
diff touches.

| env     | branch    | checkout                     | compose project        |
|---------|-----------|------------------------------|------------------------|
| staging | `staging` | `~/webapp-gold-staging`      | `webapp-gold-staging`  |
| prod    | `main`    | `~/webapp-gold-notification` | `webapp-gold-notification` |

## Setup (once)

1. The `ubuntu` user is in the `docker` group. `util-linux` (`flock`) and `curl` are installed.
2. Both checkouts exist and each has its own `.env` (never committed):
   `~/webapp-gold-notification` on `main`, `~/webapp-gold-staging` on `staging`.
3. The script is executable in git and on disk:
   `git update-index --chmod=+x scripts/vm-ci.sh`, then commit, then
   `chmod +x ~/webapp-gold-notification/scripts/vm-ci.sh`.
4. Install and start the timer:
   ```bash
   sudo cp ~/webapp-gold-notification/deploy/vm-ci.service ~/webapp-gold-notification/deploy/vm-ci.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now vm-ci.timer
   ```

## First-time bootstrap

The timer runs the script from the prod checkout, which does not have it until prod
has deployed once. So the very first runs use a copy outside both checkouts:

```bash
git -C ~/webapp-gold-notification fetch origin
git -C ~/webapp-gold-notification show origin/main:scripts/vm-ci.sh > /tmp/vm-ci-boot.sh
git clone --branch staging https://github.com/Battlehooks/webapp-gold-notification.git ~/webapp-gold-staging
# create ~/webapp-gold-staging/.env (same keys as prod, never copied into git)
bash /tmp/vm-ci-boot.sh run staging --dry-run     # check the plan
bash /tmp/vm-ci-boot.sh run staging               # first staging bring-up (all four services)
bash /tmp/vm-ci-boot.sh run prod                  # prod catches up to main; the gate passes
                                                  # because main's tree equals staging's
```

After that the prod checkout contains `scripts/vm-ci.sh`; do step 4 of Setup.
The `/tmp` copy is the one that runs while prod's checkout is fast-forwarded, so the
file is never rewritten under a running script.

## Operation

```bash
S=~/webapp-gold-notification/scripts/vm-ci.sh
$S status                          # tried / deployed sha per env + tail of newest log
$S run staging --dry-run           # guards + plan only, changes nothing
$S run prod --dry-run
$S run staging                     # run now (refused if another run holds the lock)
systemctl list-timers vm-ci.timer  # next poll
journalctl -u vm-ci.service -n 100 --no-pager
```

Logs: `~/.vm-ci/logs/<utc>-<env>-<pid>.log` (newest 30 kept). State:
`~/.vm-ci/<env>.tried`, `~/.vm-ci/<env>.deployed`, `~/.vm-ci/staging.passed-trees`.

## What a run does

1. Preconditions: directory, `.env`, branch, no modified tracked files.
2. Isolation guards, before anything is built: the project name is the expected
   one; the compose `name:` agrees; every `DB_SCHEMA` in the rendered config ends in
   `_staging` for staging and contains no `staging` for prod; staging's directory is
   not prod's.
3. Fetch. The sha is recorded in `<env>.tried`, so a failing sha is not retried by
   later polls. Only a new commit, or `run <env>`, tries again.
4. Prod only: fast-forward only, and the tree of `main` must appear in
   `staging.passed-trees` (written by successful staging deploys). Override once with
   `PROD_SKIP_STAGING_GATE=1 vm-ci.sh run prod`.
5. Changed services from the diff (plus any service with no container yet). Docs,
   `tests/`, `services/agent/`, `scripts/`, `deploy/` and `.github/` are ignored.
6. Build first (niced), then test the new images in throwaway containers
   (`--cpus 1 -m 1g`). Any failure resets the checkout and leaves containers alone.
7. Swap: tag the running images as `<project>-<svc>:rollback-<utc>`, `up --no-build`,
   wait for loopback `/health`, check the public URL. Any failure after the swap
   restores the old images and the old checkout and exits 1.
8. Success: `<env>.deployed` is written. Staging also records its tree for the prod
   gate. Only the newest 3 `rollback-*` tags per service are kept.

## Promoting staging to prod

Staging deploys first. Once it has passed, merge `staging` into `main` (fast-forward
or a merge commit with the same tree). Prod deploys when the tree matches one that
passed staging. If the gate refuses, `run prod` retries after the tree has passed, or
push a new commit.

## Things to know

- Caddy is never restarted by `vm-ci` for prod. If `deploy/Caddyfile` changes,
  restart it by hand (`docker compose -p webapp-gold-notification -f docker-compose.yml -f docker-compose.vps.yml up -d caddy`).
  Staging's caddy is restarted with each staging swap.
- Rollback by hand: `docker tag webapp-gold-notification-<svc>:rollback-<utc> webapp-gold-notification-<svc>:latest`, then
  `docker compose -p <project> -f ... up -d --no-deps --no-build --force-recreate <svc>`, and `git reset --hard <old sha>`.
- Schema isolation comes from `docker-compose.staging.yml`, which pins each service's
  `DB_SCHEMA` to `*_staging` (compose `environment:` beats `.env`), and `vm-ci.sh`
  refuses to run if the rendered config says otherwise. Staging's `.env` therefore
  carries the same `DATABASE_URL` as prod; the VAPID keys and `NARRATION_ENABLED` are
  forced off by the overlay whatever the `.env` contains.
- Test overrides (not needed on the VPS): `VM_CI_STAGING_DIR`, `VM_CI_PROD_DIR`,
  `VM_CI_STAGING_BRANCH`, `VM_CI_PROD_BRANCH`, `VM_CI_LOCK`, `STATE_DIR`, `HEALTH_TIMEOUT`.

# Database backup

`scripts/backup-db.sh` dumps the production schemas (`market_data`, `insight`,
`notification`, and `agent` if it exists) from the managed Postgres to
`~/backups/webapp-gold/<utc>.dump` once a day. `*_staging` schemas are not included.

**These files sit on the same VPS as the app. If the VPS or its disk is lost, so are
the backups. An off-site copy is still needed, and nothing here makes one.** The dumps
contain account and session data, so encrypt any copy that leaves the server.

## Install (once)

Prove one real backup and one real restore by hand before enabling the timer:

```bash
B=~/webapp-gold-notification/scripts/backup-db.sh
$B run        # the first run also pulls the postgres:<major>-alpine image
$B verify     # restores the newest dump into a throwaway container, prints row counts
sudo cp ~/webapp-gold-notification/deploy/db-backup.service ~/webapp-gold-notification/deploy/db-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now db-backup.timer
```

## Check

```bash
B=~/webapp-gold-notification/scripts/backup-db.sh
$B status                                # exits 1 if the newest dump is missing or over 36 h old
$B verify 20270101T193000Z.dump          # test one particular dump
systemctl list-timers db-backup.timer
systemctl status db-backup.service       # "failed" if the last run failed
journalctl -u db-backup.service -n 50 --no-pager
```

Nothing sends an alert when a backup fails, so look at `status` now and then, and run
`verify` about once a month.

A dump gets its final name only after `pg_restore` has read it to the end and every
expected schema is in it. Old dumps are pruned only after a new one succeeds: the
newest dump of each of the last 14 days that have one is kept, plus every dump from the
current UTC day. A run refuses to start with under 3 GB of free disk.

## Restore by hand

`verify` never connects to the real database. The steps below do, so practise them
against an empty scratch database first (skip steps 1, 3 and 5).

1. Stop everything that writes. A running service recreates its empty schema.
   ```bash
   sudo systemctl stop vm-ci.timer db-backup.timer    # skip a timer that is not installed
   docker compose -p webapp-gold-notification stop market-data insight notification
   ```
   Stop the agent too if it uses this database.
2. Enter the connection details from `DATABASE_URL`, with the password URL-decoded.
   They stay in this shell and are passed to the container by name only:
   ```bash
   read -rp 'host: ' PGHOST; read -rp 'port: ' PGPORT; read -rp 'user: ' PGUSER
   read -rp 'database: ' PGDATABASE; read -rsp 'password: ' PGPASSWORD; echo
   export PGHOST PGPORT PGUSER PGDATABASE PGPASSWORD PGSSLMODE=require
   IMG=postgres:$(cat ~/backups/webapp-gold/.pg-major)-alpine
   pg() { docker run --rm -i -e PGHOST -e PGPORT -e PGUSER -e PGDATABASE -e PGPASSWORD -e PGSSLMODE "$IMG" "$@"; }
   ```
3. Move the current schemas aside instead of dropping them (add `agent` if the dump has it):
   ```bash
   pg psql -v ON_ERROR_STOP=1 --single-transaction <<'SQL'
   ALTER SCHEMA market_data RENAME TO market_data_old;
   ALTER SCHEMA insight RENAME TO insight_old;
   ALTER SCHEMA notification RENAME TO notification_old;
   SQL
   ```
4. Restore. It is one transaction, so it lands whole or not at all:
   ```bash
   pg pg_restore -d "$PGDATABASE" --no-owner --no-privileges --exit-on-error --single-transaction \
     < ~/backups/webapp-gold/<utc>.dump
   ```
5. Start the services and check the site. Drop the `*_old` schemas once it looks right:
   ```bash
   docker compose -p webapp-gold-notification start market-data insight notification
   sudo systemctl start vm-ci.timer db-backup.timer
   ```
6. Clear the credentials: `unset PGHOST PGPORT PGUSER PGDATABASE PGPASSWORD PGSSLMODE`.
