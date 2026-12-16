# Putting it on a Synology NAS

[← runlog](../README.md)

A DS423+ has an Intel (x86-64) processor, and a Mac with Apple silicon builds arm64 images by
default. An arm64 image does not run on the NAS (the container stops at once with "exec format
error"), so the image has to be made for x86-64. There are two ways, and the app is the same either
way. On DSM, Docker commands need `sudo`, and its Compose is v2.20, which is why `compose.yaml`
uses the plain form of `env_file` (so `.env` has to exist before any `docker compose` command).

## Build it on the NAS

The simplest. Put the project folder on the NAS (outside any shared folder, see
[Keeping your data private](security.md)) and follow [Getting started](getting-started.md#set-it-up)
from step 1 over SSH. `docker compose build` builds for the machine it runs on, so the image comes
out right.

## Build it on the Mac and copy it over

The NAS then needs only `compose.yaml` and `.env`, not the source. On the Mac:

```bash
docker buildx build --platform linux/amd64 --provenance=false -t runlog --output type=docker,dest=runlog-nas.tar .
```

That writes the image to `runlog-nas.tar` and leaves the Mac's own `runlog` image alone. Docker
Desktop builds the x86-64 image by emulation, so it is slower than your usual build. Copy the file
to the NAS, next to `compose.yaml`, and there:

```bash
docker load -i runlog-nas.tar
docker image inspect runlog --format '{{.Architecture}}'   # must say amd64
docker compose run --rm app runlog init-db
docker compose run --rm app runlog set-password
docker compose up -d
```

Without `--build`, Compose uses the image you loaded. To update, build and copy a new file and run
`docker load` and `docker compose up -d` again. Don't run `docker compose build` there: it needs
the source.

## Updating a NAS you build on

If you build on the NAS (the first way above), `scripts/deploy-nas.sh` updates it from your computer
with one command. Tell it where the NAS is in a file called `.env.nas` in the project folder (git
ignores every `.env.*` file):

```
RUNLOG_NAS_HOST=your-nas-user@your-nas-address
RUNLOG_NAS_DIR=/volume1/runlog
```

`RUNLOG_NAS_DIR` is optional: that is the default. Then commit your change and run:

```bash
scripts/deploy-nas.sh
```

It does this, in order, and stops at the first thing that goes wrong:

1. Refuses to go on if tracked files have uncommitted changes. Only what is committed is sent, so
   what runs on the NAS is always a commit you can name.
2. Runs `ruff` and the tests (`--skip-tests` leaves this out).
3. Sends the committed files to the NAS. `src/`, `tests/`, `scripts/` and `backup/` (the backup
   program's source) are replaced whole, so a file you deleted is deleted there too. The NAS's
   `.env`, `data/` and backup folder are never touched.
4. On the NAS (`scripts/nas-update.sh`, run with `sudo`): waits up to 2 minutes if a sync is
   running, backs up the database with the backup service (`docker compose run --rm backup run`,
   the same program and folder as the daily backup), builds the image, runs `init-db`, restarts the
   app and waits for it to say it is healthy. The commit it deployed is written to
   `.deployed-commit` on the NAS.

It asks for the NAS password twice, once to log in and once for `sudo`. A change that adds a
migration is handled by step 4: the backup comes first, and **if the backup fails the update stops
before anything has changed** (a backup the service made with a warning, such as the data having
shrunk, does not stop it: the warning is printed and repeated at the end). Code can be rolled back
by deploying an older commit, but a migration can't: restore the backup instead (see
[Backups](backups.md)).

## Backups on a NAS

The backup service writes to a folder, and on a NAS that folder should be a **DSM shared folder**,
because that is what Hyper Backup can copy somewhere else. The project folder `/volume1/runlog` is
not a shared folder, so Hyper Backup can't see it, and backups left in it disappear with the volume
they were made to protect against. Do this **once, on the NAS, before the first update that has the
backup service**, because that update's backup goes in the folder `RUNLOG_BACKUP_HOST_DIR` names:
if it is not set, Docker makes `backups/` in the project folder as root, the service can't write to
it, and the update stops at its backup step (nothing has changed, and the message says why).

1. **Make the shared folder.** In DSM, Control Panel, Shared Folder, Create. Call it
   `runlog-backups`, and untick Enable Recycle Bin (or the backups it prunes pile up in `#recycle`,
   which is health data kept longer than you asked for). Give access to your own user only. Don't
   tick Encrypt this shared folder unless you will mount it after every restart: DSM leaves an
   encrypted folder unmounted until you do, and the service can't write to it meanwhile.
2. **Give it to the owner of `data/`**, the same `RUNLOG_UID` and `RUNLOG_GID` as in `.env`:

   ```bash
   sudo chown 1026:100 /volume1/runlog-backups     # your RUNLOG_UID:RUNLOG_GID
   sudo chmod 700 /volume1/runlog-backups
   ```

   DSM puts its own access list on a shared folder as well. If step 5 says `permission denied`
   although the owner is right, add that user with Read/Write on the folder under Control Panel,
   Shared Folder, Edit, Permissions.
3. **Tell the app where it is.** In the NAS's `.env`:

   ```
   RUNLOG_BACKUP_HOST_DIR=/volume1/runlog-backups
   ```

   While the app still makes backups of its own, also give the service a time that is not the
   app's, so the two are easy to tell apart in the logs and don't both read the database at
   once: `RUNLOG_BACKUP_SERVICE_TIME=07:00`.
4. **Seed it with the history you have**, so the days and weeks already backed up carry over (the
   service's retention and shrink alert then start from your newest backup, not from nothing). Its
   `raw/` copy it makes itself, the first time, which takes longer than the days after:

   ```bash
   sudo cp -p /volume1/runlog/data/backups/runlog-*.db /volume1/runlog-backups/
   sudo chown 1026:100 /volume1/runlog-backups/runlog-*.db
   ```
5. **Update** with `scripts/deploy-nas.sh` as usual. The first one builds the backup image on the
   NAS and its backup step makes the service's first backup. Then check:

   ```bash
   sudo docker compose ps                  # backup should say healthy within a minute or two
   sudo docker compose logs backup
   ```

   and look at Settings in the app, which now shows the service's backups.
6. **Point Hyper Backup at it.** Create a Data backup task (an external disk, another NAS or a cloud
   service), choose the `runlog-backups` shared folder, and schedule it after the service's time,
   such as 08:00. The backups are plain files that appear complete (each is written under a
   temporary name and renamed), so the copy never sees half of one. Hyper Backup can encrypt what it
   writes: worth ticking for health data, and keep the key somewhere that isn't the NAS.

The DSM steps above were written without a DSM to try them on. If one does not look like this on
yours, trust DSM and the messages from the service.

### The week both run

While the app still makes its own backup too (`data/backups/`), compare the two. Each day, on the
NAS, from the project folder:

```bash
sudo docker compose exec -T app python - < scripts/compare-backups.py
```

It reads the live database, the app's newest backup and the service's newest backup, and prints the
rows in every table side by side, with an integrity check on each. A table marked `*` differs
between the two backups, which is expected if a sync ran between their times; the live column shows
how far the database has moved on since. A table that is much smaller in one is not expected.

Done when all of these are true, and then the app's own backup can go (step 6 of
[the plan](backup-service-plan.md)):

* **The weekly restore check has passed twice.** The service does one with its first backup and then
  one every 7 days; Settings shows the last, and `sudo docker compose run --rm backup verify` does
  another now.
* **A restore from the shared folder matches what the app shows.** Into a throwaway folder (it also
  copies `raw/`, so it takes as much room as that does):

  ```bash
  sudo docker compose run --rm restore --from /backups --to /data/restore-test
  sudo docker compose exec -T app python - --restored /data/restore-test/runlog.db < scripts/compare-backups.py
  sudo rm -rf data/restore-test
  ```

  The `restored` column should match the service's. Check a few things you know in the app itself too:
  the number of runs this year, the notes on a run.
* **Hyper Backup has copied the folder at least once**, and its own log or a look in the
  destination shows the `runlog-*.db` files.
* **The update has used it**: the output of a `scripts/deploy-nas.sh` shows `Backed up the database
  to /backups/runlog-...db`.

## Reaching it from your devices

The app answers only on the NAS itself. To use it from your phone or another computer, see
[Tailscale](tailscale.md), which also covers installing it on a Synology.
