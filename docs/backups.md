# Backups

[← runlog](../README.md)

Your notes, ratings, shoes and plan are the things that can't be fetched from Garmin again, so a
small program backs them up for you. It is a **separate container** from the app, built from its own
code in [`backup/`](../backup/README.md) and sharing nothing with it, so a bug or a bad setting in
the app can't stop a backup, damage one, or be needed to get one back. The app can be down and the
backups carry on. [The plan](backup-service-plan.md) says why it is built this way.

* **Every day at 06:30**, half an hour after the sync. If the computer was off then, it backs up as
  soon as it is running again, and if a backup fails it tries again an hour later.
* **It keeps a history, not just the latest**: the newest backup of each of the last 14 days, 8
  weeks and 12 months. That is at most 34 files, about 35 MB. A mistake you only notice after a
  month still has a backup from before it.
* **It checks each backup.** It must pass SQLite's integrity check and hold exactly the rows the
  database did when it was copied, or it is deleted and the problem is reported. It looks at every
  table the database has, so a change to the app never needs a change to the backup.
* **It warns when your data shrinks.** If a table loses at least 5 rows and more than a fifth of
  them since the last backup, the backup is still made, but nothing old is deleted that day, and it
  says so. A bug that wipes data would otherwise pass every check and, two weeks later, replace the
  last good backup with bad ones. Pasting a new plan over a week replaces its sessions, so this
  sometimes warns for no reason, which is the right way to be wrong.
* **Once a week it restores the newest backup** into a temporary folder and checks it, because a
  backup you have never restored is a hope, not a backup.
* **It copies `data/raw/`** (what Garmin sent, which the database can be rebuilt from) next to the
  backups. Only new and changed files are copied after the first time, and nothing is ever deleted
  from the copy.
* **It can't hurt the database.** It has the data folder read-only, no network, no Linux
  capabilities, and writes nowhere but the backup folder and a small temporary one.
* **It says when something is wrong.** `docker compose ps` shows the service as `unhealthy` if the
  last backup failed, the last restore check failed, or the newest backup is over 36 hours old.
* **The app shows it too, read-only.** The app has the backup folder mounted so that it can't change
  it. **Settings** shows the newest backup, how many there are, the last run and the last restore
  check, and a warning on every page appears if the newest backup is over two days old, the last run
  failed, the data shrank, or a restore check failed, in the service's own words. The warning is
  there for the day the service has stopped and nothing else would tell you.

## Starting it

```bash
docker compose up -d
docker compose logs backup
```

That is `up -d` for the whole project and not `up -d backup`, on purpose: the app has the backup
folder too (read-only, to show you the backups) and is told where it is, and a container that is
already running keeps the setup it started with. `up -d` makes again only the containers whose
settings changed, and leaves the rest running. The service makes its first backup straight away, and
the log says what it did. By default the backups go in **`backups/`**, beside `data/`. That is the
same disk as the database, which does not survive that disk failing, so put them somewhere else: a
folder on another disk, a network share, or a folder a cloud service keeps in sync. In `.env`:

```
RUNLOG_BACKUP_HOST_DIR=/Volumes/NAS/runlog-backups
```

then `docker compose up -d`, which makes the backup service **and the app** again. Both have that
folder mounted, so `up -d backup` alone would leave the app reading the old one: Settings would show
old backups and, after two days, warn that they are stale. The folder has to exist, and Docker has
to be allowed to use it (if it can't see it, add it in Docker Desktop under Settings, Resources,
File sharing). On Linux or a NAS, make it first and give it to the same owner as `data/`
(`RUNLOG_UID`), because Docker makes a missing one as root and the backup can't write to that:

```bash
mkdir -m 700 backups
```

Everything in a backup is personal. The database holds your health data and notes, and the raw files
hold what Garmin sent: your name, coordinates and device serials. Put the folder somewhere only you
can read (see [Keeping your data private](security.md)).

## Whenever you like

```bash
docker compose run --rm backup run       # back up now
docker compose run --rm backup status    # is it backing up? Exits 1 if not
docker compose run --rm backup verify    # restore the newest into a temporary folder and check it
```

`status` is also what the health check runs. `docker compose logs backup` has the history.

## Getting it back

`restore` only fills a data folder that has **no database yet**. It never replaces a working one, so
it can't make things worse. It needs the program and the backup files, and neither the app nor
Python. To restore after a disk failure, or on a new computer:

```bash
git clone https://github.com/deanblackborough/running-training-and-logs.git     # if it is a new computer
cd running-training-and-logs
cp .env.example .env     # and put your key and RUNLOG_BACKUP_HOST_DIR back in
chmod 600 .env
mkdir -m 700 data
docker compose build
docker compose run --rm restore --from /backups --to /data
docker compose run --rm app runlog init-db
docker compose up -d
```

`--from` takes a folder of backups (the newest is used, with its `raw/` folder if it has one) or a
single `runlog-YYYYMMDD-HHMMSS.db` file, which must be somewhere the container can see: inside the
backup folder, which the container sees as `/backups`. To replace a database that is there but
broken, stop the app (`docker compose down`) and move `data/runlog.db` aside first.

With no Docker at all, build the program (`backup/README.md` has the commands, and it needs only
Go) and run `./runlog-backup restore --from /path/to/backups --to ./data`.

`restore` finishes by making a hard link, which is how it makes sure it can never replace a database
that appears while it is running (the app starting, say). Every normal Linux or Mac disk can make
one. A FAT or exFAT USB stick or a network share can't, and `restore` then stops, says so and changes
nothing: restore into a folder on a disk that can, and move `runlog.db` into place. A database
shouldn't live on those disks anyway.

If only `data/raw/` is lost, `runlog backfill` fetches it from Garmin again.

## Settings

| Name | What it does | Default |
|---|---|---|
| `RUNLOG_BACKUP_HOST_DIR` | Where the backups go: a folder on this machine | `./backups` |
| `RUNLOG_BACKUP_TIME` | When the backup service backs up each day, your local time (`TZ`). `off` for never; `run` still works | `06:30` |
| `RUNLOG_BACKUP_KEEP` | Daily backups to keep, 1 to 365 | `14` |
| `RUNLOG_BACKUP_KEEP_WEEKLY` | Weekly backups to keep, 0 to 520 | `8` |
| `RUNLOG_BACKUP_KEEP_MONTHLY` | Monthly backups to keep, 0 to 240 | `12` |

A value that is not allowed stops the service with a message that names it, and nothing is backed up
until it is fixed. The app is not affected. [All the settings](reference.md#all-the-settings).

If you turn the service off (`RUNLOG_BACKUP_TIME=off`), the app says your backups are old
after two days. It can't tell that you meant it, and a backup that has stopped is what it is there
to say.

## Without Docker

The app makes no backups itself, so if you run it without Docker (`uv run runlog serve`) nothing is
backed up until you run the program yourself. [`backup/README.md`](../backup/README.md) has how to
build it; `runlog-backup schedule` then does what the container does. Set `RUNLOG_BACKUPS_DIR` to
the folder it writes to, and the app shows the backups and warns when they stop.

## Coming from the app's own backups

Older versions of the app made backups too, into `data/backups/` and an optional second folder. It
no longer does, and nothing deletes those files: keep them or remove them as you like. Before you
update, change `.env`:

* Delete any `RUNLOG_BACKUP_TIME` line. It used to set the app's backup, and now sets the service's,
  so one saying `off` would turn your backups off.
* If you set `RUNLOG_BACKUP_SERVICE_TIME`, rename it to `RUNLOG_BACKUP_TIME`.
* `RUNLOG_BACKUP_COPY_HOST_DIR` is no longer read. Delete it, and point `RUNLOG_BACKUP_HOST_DIR` at
  the disk or share you want the backups on.

To carry the old history over, copy the `runlog-*.db` files into the backup folder. The service then
keeps or removes them by the same rules as its own.
