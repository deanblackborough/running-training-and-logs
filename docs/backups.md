# Backups

[← runlog](../README.md)

Your notes, ratings, shoes and plan are the things that can't be fetched from Garmin again, so the
app backs up the database by itself:

* **Every day at 06:30**, half an hour after the sync, while the app is running. If the computer was
  off then, it backs up as soon as the app is running again. It keeps the newest 14 in `data/backups/`
  (`RUNLOG_BACKUP_TIME` and `RUNLOG_BACKUP_KEEP` change this: see
  [the settings](reference.md#all-the-settings)).
* **Whenever you like**: `docker compose run --rm app runlog backup`.
* **It checks each backup**: it must pass SQLite's integrity check and hold exactly the rows the
  database does, or it is deleted and the problem is reported.
* **Settings** says when the newest backup was made. If the newest is more than two days old, every
  page says so.

## A second folder

A backup on the same disk as the database does not survive that disk failing. Give the app a
**second folder**: a folder on another disk, a network share, or a folder a cloud service keeps in
sync. Every backup then goes there too, with a copy of `data/raw/` (what Garmin sent, which the
database can be rebuilt from). Only new and changed files are copied after the first time, and
nothing is ever deleted from the copy. In `.env`:

```
RUNLOG_BACKUP_COPY_HOST_DIR=/Volumes/NAS/runlog-backups
```

then `docker compose up -d`. The folder has to exist, and Docker has to be allowed to use it (if it
can't see it, add it in Docker Desktop under Settings, Resources, File sharing). The app makes the
first copy within a minute of starting. If the disk or share isn't connected, every page says your
backups are not reaching the second folder.

Everything in a backup is personal. The database holds your health data and notes, and the raw files
hold what Garmin sent: your name, coordinates and device serials. Put the second folder somewhere
only you can read (see [Keeping your data private](security.md)).

## Getting it back

`restore` only fills a data folder that has no database yet. It never replaces a working one, so it
can't make things worse. To restore after a disk failure, or on a new computer:

```bash
git clone https://github.com/deanblackborough/running-training-and-logs.git     # if it is a new computer
cd running-training-and-logs
cp .env.example .env     # and put your key and RUNLOG_BACKUP_COPY_HOST_DIR back in
chmod 600 .env
mkdir -m 700 data data/backup-copy
docker compose build
docker compose run --rm app runlog restore --from /backup-copy
docker compose run --rm app runlog init-db
docker compose up -d
```

`--from` takes a folder of backups (the newest is used, with its `raw/` folder if it has one) or a
single `runlog-YYYYMMDD-HHMMSS.db` file, which must be somewhere the container can see: in `data/`,
or in the second folder, which the container sees as `/backup-copy`. To replace a database that is
there but broken, stop the app (`docker compose down`) and move `data/runlog.db` aside first.

A backup you have never restored is a hope, not a backup. Try it now and then, in a throwaway
folder, and check the counts it prints against what the app shows:

```bash
RUNLOG_DATA_DIR=/tmp/restore-test uv run runlog restore --from <the second folder>
```

If only `data/raw/` is lost, `runlog backfill` fetches it from Garmin again.
