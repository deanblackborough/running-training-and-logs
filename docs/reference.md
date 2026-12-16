# Settings and commands

[← runlog](../README.md)

## All the settings

Set these in `.env`. All are optional except the key. A change only reaches the app when the
container is made again: `docker compose up -d`.

| Name | What it does | Default |
|---|---|---|
| `GARMIN_PERSONAL_API_KEY` | Your Garmin key. Without it nothing is fetched | none |
| `GARMIN_KEY_EXPIRES` | The day the key expires, for the warning | none |
| `TZ` | Your time zone, so the times and dates are yours | UTC |
| `RUNLOG_SYNC_TIME` | When the app syncs by itself each day. `off` for never | `06:00` |
| `RUNLOG_BACKUP_HOST_DIR` | The backup service: where the backups go (see [Backups](backups.md)) | `./backups` |
| `RUNLOG_BACKUP_SERVICE_TIME` | The backup service: when it backs up each day. `off` for never | `06:30` |
| `RUNLOG_BACKUP_KEEP` | The service: daily backups to keep, 1 to 365. The app's own backup keeps this many in each folder | `14` |
| `RUNLOG_BACKUP_KEEP_WEEKLY` | The service: weekly backups to keep, 0 to 520 | `8` |
| `RUNLOG_BACKUP_KEEP_MONTHLY` | The service: monthly backups to keep, 0 to 240 | `12` |
| `RUNLOG_BACKUPS_DIR` | Without Docker: the folder the backup service writes to, so the app can show its backups and warn when they stop. Docker sets it for you, read-only | none |
| `RUNLOG_BACKUP_TIME` | The app's own backup (going away): when it backs up each day. `off` for never | `06:30` |
| `RUNLOG_BACKUP_COPY_HOST_DIR` | The app's own backup: Docker, the second backup folder | none |
| `RUNLOG_BACKUP_COPY_DIR` | The app's own backup: without Docker, the same, as a path on this machine | none |
| `RUNLOG_GARMIN_THROTTLE_SECONDS` | The pause between requests to Garmin, 0 to 60 | `1` |
| `RUNLOG_ALLOWED_HOSTS` | The host names the app answers to | `localhost,127.0.0.1` |
| `RUNLOG_TRUSTED_ORIGINS` | Addresses a proxy such as `tailscale serve` shows the app under, like `https://nas.your-tailnet.ts.net`. Their host names are allowed too (see [Tailscale](tailscale.md)) | none |
| `RUNLOG_UID`, `RUNLOG_GID` | Docker on Linux or a NAS: the user and group that own `data/` (`id -u`, `id -g`) | `1000` |
| `RUNLOG_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING` or `ERROR` | `INFO` |

[`.env.example`](../.env.example) has every one of these, with a comment for each.

## All the commands

Run them as `docker compose run --rm app runlog <command>`.

| Command | What it does |
|---|---|
| `init-db` | Create the database, or apply new changes to it. Safe to repeat |
| `sync` | Bring in recent runs: what the daily sync and the Sync now button do |
| `backfill` | Bring in all your history. `--dry-run` only says what it would do |
| `reconcile` | Compare the saved history with Garmin's, year by year |
| `fetch`, `parse` | The two halves of a sync, on their own |
| `backup` | Back up now, with the app's own backup (going away): to `data/backups/` and the second folder |
| `restore --from PLACE` | Fill an empty data folder from a backup. The service's `restore` does the same |
| `set-password` | Set or change the password that guards the app. Logs every browser out. `--stdin` reads it from a line of input, for scripts |
| `export` | Text for Claude: `--run` is one run on its own, otherwise a pack (`--last N`, `--weeks N`, `--since DATE`, `--history`, `--prompt`, `--max-chars`). `--format json` for either |
| `export-data` | The dashboard tables as CSV, JSON or Markdown |
| `serve` | Run the app (what the container does) |

The backup service has its own program, `runlog-backup`, run as
`docker compose run --rm backup <command>`:

| Command | What it does |
|---|---|
| `run` | Back up now, into the backup folder, then delete the ones the keep settings no longer want |
| `status` | Say whether backups are happening. Exits 1 if the last backup or restore check failed, or the newest is over 36 hours old |
| `verify` | Restore the newest backup into a temporary folder and check it |
| `schedule` | Back up every day at a set time, until stopped. This is what the service runs |

To restore: `docker compose run --rm restore --from /backups --to /data`. The program's own
`runlog-backup help` lists its options, and [Backups](backups.md) says what it all does.

`runlog <command> --help` lists the options. The `export` options are explained in
[Export](export.md#from-the-command-line).
