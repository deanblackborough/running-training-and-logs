# A separate backup service (plan)

[← runlog](../README.md)

**Status: written 2026-12-14. Steps 1 to 6 are done: the service is built, it ran beside the app's
own backup on the NAS, and the app's backup and restore have been removed (the spike's findings are
[below](#what-the-spike-found), and what each later step changed from this plan is
[below that](#what-step-2-changed)). Step 7 is not started.** It moves the backup and restore out
of the web app into a small Go program that runs in its own container, so that nothing the app does
can stop a backup, damage one, or be needed to get one back. The sections from here to "What the
spike found" are the plan as it was written, so they describe the app as it was then.

## Why

The backup works and is well tested, but it lives inside the thing it protects:

* **The warning that backups stopped is in the app.** The banner (`notices.py`) only shows if the
  app is up. If it is crash-looping, the one day you need the warning is the day you can't see it.
* **The app can change its own backups.** The container has the backup folder mounted read-write,
  and the pruning runs in the app's process.
* **Same code, same config, same image.** The daily backup is a thread in the app's scheduler
  (`sync/schedule.py`). A bad value in `.env` that stops `Settings` loading, or a bad build, takes
  the app and its backups down together.
* **"Verified" means "matches the database it was copied from".** A bug that deletes rows produces a
  backup that passes every check, and with only the newest 14 kept, the last good one is gone two
  weeks later.
* **Getting a backup back needs the Python image to build.** A backup is a plain SQLite file, so
  restoring should need nothing but a program that copies it carefully. After a disk failure you
  want the fewest moving parts.
* **Where the copy goes is a separate decision.** On the NAS, `/volume1/runlog` is not a DSM shared
  folder, so Hyper Backup can't see the backups in it. A service with its own destination folder is
  the natural place to fix that: make the destination a shared folder.

## What it is, and is not

It is:

* One static Go program, `runlog-backup`, in its own container, with its own small codebase and no
  code shared with the app.
* The only thing that writes backups. The app reads them, read-only, to show their state.
* A better backup: several generations kept, an alert when the data suddenly shrinks, and a restore
  you can try by itself.

It is not:

* A web page, an HTTP API, or anything the app calls. The two meet only in files.
* A cloud uploader. Hyper Backup, Backblaze and friends already copy a folder. Point them at the
  destination.
* Encryption. The destination is yours to protect (see [security](security.md)).
* A change to the database schema, or anything that has to be updated when a migration is added.

## The two sides meet in files

```
data/runlog.db          the live database (default journal mode, never WAL: see connection.py)
data/raw/               what Garmin sent
        │  read-only
        ▼
   runlog-backup  ──writes──►  <destination>/runlog-YYYYMMDD-HHMMSS.db   (UTC, as today)
                               <destination>/raw/...
                               <destination>/status.json
                                      │  read-only
                                      ▼
                                   the app: Settings and the notices
```

* **File names stay as they are.** `runlog-YYYYMMDD-HHMMSS.db` in UTC. Old backups keep working, the
  app's `latest_backup_time` still works, and while both implementations exist each can restore the
  other's backups.
* **A destination is self-contained**: the databases and a `raw/` folder, which is what the second
  folder is today. `restore --from <destination>` needs nothing else.
* **`status.json`** is written last, by rename, after every run (and every verify):

```json
{
  "schema": 1,
  "finished": "2026-12-15T06:30:07Z",
  "ok": true,
  "backup": "runlog-20261215-063000.db",
  "rows": {"activities": 879, "laps": 11204, "enrichments": 41},
  "raw": {"copied": 3, "unchanged": 3012, "failed": 0},
  "warnings": [],
  "problems": [],
  "verify": {"finished": "2026-12-13T06:35:00Z", "ok": true, "backup": "runlog-20261213-063000.db", "problem": ""}
}
```

`verify` is left out until a `verify` has run, and each `run` carries the last one forward.

The app reads only this and the file names. If a field is missing it says so and carries on.

## The program

A Go module in `backup/`, with the pure-Go SQLite driver `modernc.org/sqlite` (no cgo, so it
cross-compiles from the Mac to the NAS's x86-64 with `GOOS` and `GOARCH`, and no emulated image
build). It will be roughly this:

```
backup/
  go.mod  go.sum  README.md  Dockerfile (step 3)
  cmd/runlog-backup/      main.go: flags, environment, subcommands, exit codes
  internal/runner/        one run: every destination, in order, as below
  internal/snapshot/      the verified copy of the database, and the crash case
  internal/retention/     which backups to keep
  internal/shrink/        the shrink alert
  internal/rawcopy/       the incremental copy of raw/
  internal/restore/       restore and verify
  internal/status/        status.json
  internal/store/         what a backup folder looks like: names, listing, newest
  internal/sqldb/         the only code that talks to SQLite
  internal/fsx/           atomic writes, copies and fsync
  internal/testutil/      test helpers, including a database with a hot journal
```

### Commands

| Command | What it does |
| --- | --- |
| `run` | One backup into every destination, then prune. Exits when done. |
| `schedule` (step 3) | Sleeps until `--at` (default 06:30, local time), runs `run`, repeats. Catches up after downtime. |
| `restore --from PLACE --to DIR` | Fills an empty data folder from a destination or a single file. |
| `verify --from PLACE` | Restores the newest backup into a temporary folder and checks it. |
| `status` | Prints `status.json`. Exits 1 if the last run failed or the newest backup is older than `--max-age` (default 36 h). Used as the container's health check. |

Exit codes: 0 fine, 1 failed, 2 wrong arguments or settings, 3 a backup was made but something needs
a look (the data shrank, or some raw files could not be copied).

### What `run` does, in order

1. Opens the database read-only, with a busy timeout, and counts the rows of **every table in
   `sqlite_master`**. There is no list of tables to keep up to date, so `COUNTED_TABLES` and
   `ADDED_LATER` disappear and a migration can never break the backup.
2. Copies it with `VACUUM INTO` on that read-only connection (one SQL statement, one consistent
   snapshot, no driver-specific calls: the spike chose it) into `.runlog-….db.part` in the
   destination folder. If SQLite refuses with error 776, because a crash left an unfinished write (a
   hot journal) that a read-only reader can't repair, it copies `runlog.db` and its `-journal` to a
   temporary folder and takes the copy from there, opening that copy read-write, which repairs the
   copy and leaves the original exactly as it was. That is the case a crash-looping app produces, so
   it is the one backups must survive. The counts it is checked against are those of the repaired
   temporary copy (the live database cannot be counted), which is also checked for having changed
   while it was copied, and the backup is reported in `warnings` (exit 3).
3. Counts the source again. A write can land between the first count and the end of the copy, so the
   copy is accepted if **every table's count lies between the count before and the count after**. A
   copy outside that range is tried again (up to three times, 200 ms apart) when the source changed
   meanwhile, and is an error ("the backup does not hold the same rows as the database") when the
   source was quiet. The first draft of this plan said "tries again if the source changed", which
   would fail a backup every time the app was writing.
4. Checks the copy: `PRAGMA integrity_check` is `ok` and every table is in range. A copy that fails
   is deleted, not kept.
5. Flushes it to disk and renames it to `runlog-YYYYMMDD-HHMMSS.db`. Never overwrites a name that
   exists. A half-written backup can never have a real name.
6. **Compares it with the previous backup** (the shrink alert, below).
7. Prunes by the retention rule. Only files named like our backups are ever touched.
8. Copies `raw/` across: only what is new or changed (same size, time within 2 s), each file written
   under a temporary name, flushed to disk and renamed, nothing ever deleted from the copy, links not followed, and
   it stops after 20 failures. All as today.
9. Writes `status.json` and exits.

With several destinations (`--to` more than once, for use without Docker) each is independent: one
that is not connected is reported and does not stop the others.

A folder it has to make is `0700`, and one that already exists is left as it is, as now. Files it
writes are `0600`, which the Python version leaves to the umask and the private folder. `VACUUM INTO`
creates its file itself (the spike saw `0644`), so the program sets its umask to `077` as it starts.

### Retention

The newest backup of each of the last **14 UTC days**, **8 ISO weeks** and **12 months** *that have
one*, so a gap (the NAS was off for a week) never shortens the history. At most 34 files, about 35 MB at today's database size. A fault
noticed after a month still has a backup from before it. These are settings (below).

### The shrink alert

After step 4 the new backup is compared with the previous one. If any table lost more than 20% of its
rows and at least 5 rows, the backup is **still made**, but nothing is pruned that run, `status.json`
lists the tables in `warnings`, and the exit code is 3 (so a scheduled job that emails on failure
will email). The next day's backup compares against the shrunken one and prunes normally, which is
fine: the 14 dailies and the weekly and monthly generations still hold the days before.

It will sometimes cry wolf: pasting a plan over a week replaces its sessions. That is the right
direction to be wrong in, and the thresholds are constants to tune.

### Restore

As strict as today: it only fills a data folder with no `runlog.db`, checks the backup is a sound
SQLite database before writing anything and the result after (it does not check that the database is
runlog's: the Python "not ours" check is dropped, and `init-db` is the check that matters), leaves no half database behind, restores `raw/` with it, and
says what it counted. It needs the program and the files, not the app or Python. So after a disk
failure on a bare machine:

```bash
./runlog-backup restore --from /path/to/backups --to ./data
```

### Verify

The line in [backups](backups.md) says a backup you have never restored is a hope. `verify` does it
for you: restore the newest backup into a temporary folder, run the checks, compare the counts with
`status.json`, delete the folder, and record the outcome in `status.json`'s `verify`. `schedule` will
run it weekly.

## Running it

A second service in `compose.yaml`, built from `backup/Dockerfile` (a Go build stage, then an image
with nothing in it but the binary and the time zone data compiled in, so `TZ` works):

```yaml
  backup:
    build: ./backup
    image: runlog-backup
    command: ["schedule"]
    user: "${RUNLOG_UID:-1000}:${RUNLOG_GID:-1000}"
    read_only: true
    tmpfs: ["/tmp:rw,noexec,nosuid,size=64m"]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    network_mode: none            # it needs no network, and a leak has nowhere to go
    init: true
    restart: unless-stopped
    environment:
      TZ: ${TZ:-UTC}
    volumes:
      - ./data:/data:ro           # it can never change the database
      - ${RUNLOG_BACKUP_HOST_DIR:-./backups}:/backups

  restore:                        # one-off: docker compose run --rm restore --from /backups --to /data
    profiles: ["tools"]
    build: ./backup
    image: runlog-backup
    user: "${RUNLOG_UID:-1000}:${RUNLOG_GID:-1000}"
    read_only: true
    cap_drop: [ALL]
    network_mode: none
    volumes:
      - ./data:/data              # the only place the data folder is writable
      - ${RUNLOG_BACKUP_HOST_DIR:-./backups}:/backups:ro
```

And in the `app` service the backup folder becomes `${RUNLOG_BACKUP_HOST_DIR:-./backups}:/backups:ro`,
so the app can read the backups and no longer change them.

Notes on the read-only mount of `data/`: the database uses the default rollback journal (WAL
misbehaves on bind mounts), so a second process can read it. The one catch is a journal left behind by a crash, which a
read-only reader can't roll back: the service then recovers a temporary copy instead (step 2 of
`run`). The temporary folder must hold the database, so its `tmpfs` has to be at least that big: 64 MB
is plenty today, and a run that runs out of room fails (exit 1) and says so. The data folder must be
on a local disk; the destination may be a share.

### Settings

| Now | After |
| --- | --- |
| `RUNLOG_BACKUP_TIME` (step 3) | Same name and meaning, now read by the service. `off` means it never backs up by itself; `docker compose run --rm backup run` still does. |
| `RUNLOG_BACKUP_KEEP` | Same name; now means the number of **daily** backups kept (14). |
| not there | `RUNLOG_BACKUP_KEEP_WEEKLY` (8, from 0 to 520) and `RUNLOG_BACKUP_KEEP_MONTHLY` (12, from 0 to 240). `RUNLOG_BACKUP_KEEP` is from 1 to 365. A bad value exits 2 and names the variable. |
| not there | `RUNLOG_DATA_DIR` (the database and `raw/`, default `data`) and `RUNLOG_BACKUPS_DIR` (the destination). Options override them: `--data`, `--to` (more than once for several destinations), `--keep-daily`, `--keep-weekly`, `--keep-monthly`. |
| `RUNLOG_BACKUP_COPY_HOST_DIR` | Replaced by `RUNLOG_BACKUP_HOST_DIR` (default `./backups`). One folder, which is also what the app reads. |
| `RUNLOG_BACKUP_COPY_DIR` | Gone. The app gets `RUNLOG_BACKUPS_DIR=/backups` to read from; unset means no backup notices, as for a backup-less install today. |

The service has its own tiny settings reader. It does not share `config.py`, so a bad app setting
can't stop it, and a bad backup setting is reported by the service (exit 2) and does not stop the app.

## What changes in the app

* `backup.py` shrinks to reading: `BACKUP_PATTERN`, `list_backups`, `backup_moment`,
  `latest_backup_time`, and a `read_status()` for `status.json`. About 60 lines instead of 390.
* `sync/schedule.py` loses `backup_tick`, `backup_due` and the backup half of the loop. The
  scheduler starts only when there is a sync to schedule.
* `notices.py`: the stale check stays (newest file older than 48 h), and now also shows the
  service's own words when `status.json` says it failed or warned, e.g. "the data shrank:
  `activities` 879 → 12". It stays silent when `RUNLOG_BACKUPS_DIR` is unset.
* The Settings page says "made by the backup service", shows the last verify, and no longer says
  "the app backs up by itself".
* `cli.py` loses `backup` and `restore`, and `config.py` loses the three backup settings, in the last
  step only (see below).

## Tests

* **Go unit tests**, porting what `tests/test_backup.py` (896 lines) proves, by behaviour:
  a bad copy is deleted not kept; a database that changes mid-copy is caught; a name is never
  overwritten; other files in the folder are never touched; keep-at-least-one; a missing database is
  reported; the raw copy is incremental, tolerates a 2 s time difference, never deletes, leaves no
  half files, skips links, and gives up after 20 failures; one destination failing doesn't stop the
  other; restore only fills an empty folder, refuses a file that isn't a database or fails its
  integrity check, and leaves nothing behind when it fails; a folder it makes is `0700` and an
  existing one is never changed (`tests/test_private_folders.py`), and the files it writes are `0600`.
* **New in Go**: a table the tool has never heard of is counted and restored (the replacement for the
  `ADDED_LATER` cases); a database with a hot journal (a writer killed mid-transaction) is backed up
  from a temporary copy and the original and its journal are left byte for byte as they were; a
  backup made while another process writes is never torn; retention picks the right dailies, weeks and months; the shrink alert fires
  on a wiped table and not on a small change; the `schedule` catch-up rule.
* **A contract test in pytest**, run in CI against the built binary (`RUNLOG_BACKUP_BIN`, skipped
  when unset): make a database with `runlog init-db`, back it up with the binary, restore with the
  binary, then open it with the app's `connect`, run `init-db` over it and compare the rows; and read
  a `status.json` the binary wrote through the app's `read_status()` and the notices. During the
  overlap, the same with Python's restore on Go's backup and Go's restore on Python's.
* **CI**: a second job in `.github/workflows/tests.yml` (actions pinned to a commit, as now) runs
  `go vet`, `go test`, `govulncheck` and the build, and the pytest job waits for it. Dependabot
  gets a `gomod` entry.

## Moving over

Each step leaves the app working, and the Python backup stays in place until the last one, so there is
always a way back.

1. **Spike. Done 2026-12-14**, results below. It made verified copies of the real dev database from
   a read-only mount while another container wrote to it, settled the driver's backup API against
   `VACUUM INTO`, and recorded the sizes and that the cross-build works.
2. **The program. Done 2026-12-14**: `run`, `restore`, `verify`, `status`, retention,
   the shrink alert, raw copy, permissions, `status.json` and the Go tests. The contract test passes
   both ways. [What it changed](#what-step-2-changed) is below.
3. **The container. Done 2026-12-14**: `schedule`, the Dockerfile, the compose
   services, the health check, the Go job in CI, and `docs/backups.md` and the settings rewritten. It
   ran on the Mac in Docker against the dev data. What it changed is [below](#what-step-3-changed).
4. **The app reads. Done 2026-12-15**: `read_status()`, the notices and the Settings
   page, with the old behaviour still there when `RUNLOG_BACKUPS_DIR` is not set. What it changed is
   [below](#what-step-4-changed).
5. **Run both on the NAS for a week. Prepared and deployed 2026-12-15.**
   Python keeps writing to `data/backups/`; the service writes to a new DSM shared folder, seeded by
   copying the existing backups into it so the history carries over. Point Hyper Backup at that
   folder. Compare the two each day. Done when `verify` has passed twice, a restore into a throwaway
   folder from the **shared folder** has been compared by hand with what the app shows, and
   `scripts/nas-update.sh` takes its pre-update backup with `docker compose run --rm backup run`.
   What was written is [below](#what-step-5-changed); the steps for the NAS are in
   [Backups on a NAS](synology-nas.md#backups-on-a-nas).
6. **Cut over. Done 2026-12-30**: delete the Python `run_backup`, `restore_database`, the two
   commands, the scheduler's backup half and the three settings, and their tests. The old
   `data/backups/` stays on disk until you delete it. What it changed is
   [below](#what-step-6-changed).
7. **Later, only if wanted.** A ping URL (`RUNLOG_BACKUP_PING_URL`, off by default and the only reason
   the container would need a network) that is called after every success, to a service such as
   healthchecks.io, so that a NAS that is off or a service that has stopped is noticed by something
   outside it. DSM Task Scheduler running the same binary directly on the host, which also takes
   Container Manager out of the failure path and gets DSM's failure emails. Released binaries.

## What the spike found

Run 2026-12-14 with a throwaway program (about 330 lines, not kept in the repo: it grew past the
planned 50 once it had a writer and a crash test), `modernc.org/sqlite` v1.64.0 (SQLite 3.54.1) and
Go 1.27.5. It ran in a `scratch` image as uid 1000 with a read-only root, `--network none`, no
capabilities, `no-new-privileges` and the data folder mounted `:ro`, which is how the compose service
above is set up. The data was the Mac's dev copy: 16 tables, 8,543 rows, 1.0 MB. Nothing was written
to it.

| Question | Result |
| --- | --- |
| Backup API or `VACUUM INTO`? | Both made verified copies: `integrity_check` ok, identical rows in every table, `user_version` kept. The API took 6 to 7 ms and gave a page-identical file (1,028,096 bytes); `VACUUM INTO` took 11 to 13 ms and gave a compact one (978,944 bytes). **`VACUUM INTO` is chosen**: a single SQL statement, no cast to a driver-specific interface, and a compact copy. |
| Does a read-only mount work? | Yes, with the read-only root, no network and no capabilities. `VACUUM INTO` even worked with no `/tmp` at all at this size; the compose service keeps its `tmpfs` anyway, for a bigger database and for the crash case below. |
| Copying while another process writes | A second container with the folder read-write made 5,038 transactions in 40 s, each adding a row to two tables. The backup container copied 56 times with the API and 55 with `VACUUM INTO`, every copy verified, **none torn** (the two tables always matched), none failed. No commit of the writer failed; the slowest took 36 ms (6 ms with no backup running). |
| A writer killed mid-transaction | SIGKILL left a hot journal. A plain read-only copy then fails with `attempt to write a readonly database (776)`, even just to read. **The fallback works**: database and journal copied to a temporary folder, recovered there, `integrity_check` ok, the same 8,543 committed rows, the killed transaction's rows absent, and the original and its journal untouched. Once the app side opened the database read-write the journal was gone and an ordinary read-only backup worked again. |
| Cross-build | `CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build` on this arm64 Mac takes seconds, with no emulation and no Docker. Static binaries of 6.8 MB (arm64) and 6.9 MB (amd64); a `scratch` image is about 3 MB to pull. The amd64 build ran here under emulation and made an identical copy. |
| Time zones | With `import _ "time/tzdata"`, `TZ=Europe/London` gives BST in July and GMT in December inside an image with nothing else in it. |
| Does the app accept what Go wrote? | Python's `sqlite3` (3.51.0 on the Mac) and the app image's (3.46.1) both read the copies: integrity ok, the same rows, `schema_migrations` intact, file format bytes unchanged. `runlog init-db` said "already up to date" on both. |

What it changed in this plan: `VACUUM INTO` as the copy; the hot-journal fallback (it replaces "that
run fails until the app opens the database again"); the `077` umask, because the copies came out
`0644`; and the note on the size of the `tmpfs`.

What it did not cover:

* **The NAS itself.** It ran in Docker Desktop's Linux VM on a named volume. DSM and its Btrfs
  volume are untested until step 5. Two containers sharing a host folder through a Mac's file
  sharing wasn't tried either (the NAS doesn't use that); the read-only host mount was tried with a
  single reader.
* **A big database.** 1 MB copies in milliseconds. `VACUUM INTO` may want temporary space on a large
  one, and a long copy holds back the app's commits for as long as it takes.
* **Everything after the copy** was step 2, now done (below), except the schedule, which is step 3.

## What step 2 changed

Built 2026-12-14 in `backup/`: about 1,440 lines of program and 2,400 of tests (131 Go test cases at that point, counting subtests, run three times shuffled, and the snapshot and runner packages under the race
detector), and `tests/test_backup_contract.py` (8 tests,
skipped without `RUNLOG_BACKUP_BIN`). The program knows nothing about runlog's tables. Where it
differs from the plan as first written, all of which is now in the sections above:

| Plan said | Now |
| --- | --- |
| Count again after the copy, retry if the source changed | Count before and after; accept a copy inside each table's range; retry only if the copy is outside it and the source changed. The first version would have failed under any write. |
| A recovered copy is checked by integrity and the shrink alert only | It is also counted, against the repaired temporary copy, and checked for the files changing underneath. |
| 14 daily backups | The newest backup of each of the last 14 distinct days that have one (and likewise weeks and months). |
| `last_verified` string in `status.json` | A `verify` object: `finished`, `ok`, `backup`, `problem`. |
| Restore checks the database is ours | Restore checks it is a sound SQLite database. `init-db` finds a foreign one. |
| Raw copy failures | Warnings (exit 3), not a failed run; the raw copy is attempted even when the database copy failed; a destination inside or holding `data/raw` is refused. |
| (not said) | `status` exits 1 for no `status.json`, a failed run, a failed verify, or a newest backup older than `--max-age` (36 h); a run with only warnings is healthy. |

Checked by running the built binary against the real dev data into a scratch folder: 16 tables,
8,543 rows and 3,051 raw files copied in 1.4 s, a second run copied none, `verify` and `status`
passed, and `data/runlog.db` was byte for byte unchanged. The snapshot tests were also run against
deliberately broken code (a copy check that accepts anything, no `chmod`, the read-only error not
recognised), and each broke the tests that should catch it. The other packages were not mutation
checked.

## What step 3 changed

Built 2026-12-14: `internal/schedule` (about 145 lines of code, 19 test cases on a fake clock, and 7 more in the command's tests), the `schedule`
command, `backup/Dockerfile`, the `backup` and `restore` services in `compose.yaml`, the Go job in
`.github/workflows/tests.yml`, and the docs. It ran in Docker on the Mac with the real dev data
mounted read-only and the backups in a scratch folder (torn down afterwards): the first backup and
restore check passed in seconds, the container went `healthy`, a manual `run` worked beside the
running service, `restore` refused to touch the real database and restored correctly into an empty
folder, `docker compose stop` took under a second with exit code 0 (so SIGTERM is handled), and an
`--platform linux/amd64` image built in 9 s without emulation. `govulncheck` v1.11.0 found nothing.

| Plan said | Now |
| --- | --- |
| `RUNLOG_BACKUP_TIME` is read by the service, with the same name and meaning | While the app still has its own backup the two cannot share it: turning the app's off (as step 3 wants on the Mac) would turn the service off. The compose file maps `RUNLOG_BACKUP_SERVICE_TIME` to the service's `RUNLOG_BACKUP_TIME`. **When the app's backup is removed (step 6) the compose line goes back to `RUNLOG_BACKUP_TIME`.** `RUNLOG_BACKUP_KEEP` is shared: it means "daily backups" to the service and "backups in each folder" to the app, and the default is the same. |
| The app's backup folder becomes `:ro` in step 3 | Left alone until step 4, when the app learns to read `status.json`. Step 3 changes nothing about how the app behaves. |
| The health check is `status`, with a long interval | Every minute, and unhealthy after two failed checks in a row (`retries=2`). Docker's first check comes one interval after the start, so a long interval left a new install `starting` for that long. |
| (not said) | **A run that fails is tried again an hour later** (never later than the next slot), a run with only warnings is not, and a destination that cannot record a run is not retried more than once an hour. |
| (not said) | The loop wakes every minute and looks at the clock, so a Mac that slept or a corrected clock costs a minute and not a day. It decides from each destination's `status.json`, so a restart, or a `run` by hand, is seen the same way as a scheduled one. |
| `off` makes `schedule` stop | It waits and does nothing, because `restart: unless-stopped` would otherwise restart it in a loop. `status` does not check the age of the newest backup then (`--max-age 0` is the same), but still fails on a failed run or restore check. |
| `verify` weekly | On the first run, then weekly, and a failed one at every run until it passes. |
| The image has a `tmpfs` for `/tmp` | The image also needs a real `/tmp` with mode `1777`: Docker gives a tmpfs the permissions of the folder it covers, and a `0755` one made the weekly restore check fail with "permission denied" for anyone but root. The first container run found this. |
| Dependabot gets a `gomod` entry | **Not done.** There is no `.github/dependabot.yml` in the repo, so there is nothing to add an entry to. The Go and `govulncheck` versions are pinned instead, and CI fails on a known vulnerability. |
| Go version in CI | `actions/setup-go` reads `backup/go.mod`, so CI and the Dockerfile (`golang:1.27.5-alpine`) cannot drift apart. |

## What step 4 changed

Built 2026-12-15: `backup.read_status()` and its dataclasses, `notices.service_notices()`, the
Settings page, the new `RUNLOG_BACKUPS_DIR` setting, and the app's read-only `/backups` mount in
`compose.yaml`. About 210 lines of Python (a good part of it comments and docstrings) and 32 of
template, and 49 new tests: 23 in `test_notices.py`, 20 in the new `test_backup_status.py`, 4 in the
contract test against the real binary and 2 for the setting. Five deliberate breakages of the new code
(service mode never used, a failed run not reported, a failed restore check not reported, a wrong-typed
`ok` trusted, the Settings page hiding a failed run) were each caught by a test.
The Python backup, its scheduler and its commands are untouched: they go in step 6.

* **One switch.** With `RUNLOG_BACKUPS_DIR` set (compose does) the app reads only the service's
  folder, for the notices and for Settings, and says nothing about its own backups or second folder.
  Unset, it behaves exactly as before. At step 6 the "unset" behaviour goes, and unset then means no
  backup notices, as the plan first said.
* **What it reads**: the newest file name (stale after 48 h, as before), and `status.json`: a failed
  run (an error), each warning in the service's words (at most 3, then "N more"), a failed restore
  check (an error), and a `status.json` that cannot be read (a warning). A fresh folder with nothing
  in it says nothing.
* **Tolerant, because the two programs can be different versions.** A missing field, or one of the
  wrong kind, is left blank and nothing raises. The text from the file is escaped on the page, which a
  test checks, because the file is written by another program.
* **A service that has been turned off looks stopped.** The app cannot see `schedule`'s `off`, so
  after two days it warns, which is true. The alternative, a new field in `status.json` to say the
  schedule is off, was left out as not worth a schema change for one person.
* **Checked against the real program, not only hand-made files**: the contract test runs the binary
  and reads its `status.json`, its failed run (no database) and its shrink alert (30 runs, 25
  deleted) through the app's notices and the Settings page.

## What step 5 changed

Written 2026-12-15 without touching the NAS: `scripts/nas-update.sh`, `scripts/deploy-nas.sh`, a new
`scripts/compare-backups.py`, `docs/synology-nas.md`, `docs/updating.md` and `docs/backups.md`, with 22
new tests in `tests/test_nas_scripts.py` and one more in the contract test. What is left is the part
only the NAS can do: the shared folder, the first deploy, a week, Hyper Backup.

* **`nas-update.sh` backs up with `docker compose run --rm backup run`**, still before it builds or
  migrates anything, and stops there if it fails. The old line was the app's `runlog backup`. It uses
  the service's image as it is, not a rebuilt one, for the reason the old line used the app as it was:
  the safety step shouldn't depend on the code being deployed. On the first deploy there is no image,
  and compose builds one (checked with the real `compose.yaml`).
* **Exit 3 (made, with a warning) does not stop the update.** My choice, not the plan's. The backup is
  whole and has passed its checks, and what it warns of (the data shrank, a raw file did not copy)
  isn't made worse by an update. Stopping would also lose the warning: a second `run` compares with
  the backup the first made, finds nothing shrunk, and writes a clean `status.json`. So the script
  carries on, and the warning is printed where the backup runs and again at the end. Exit 1, 2 or
  anything else stops it, before anything has changed, with a message that names the usual cause (the
  backup folder isn't writable by `RUNLOG_UID`).
* **`deploy-nas.sh` now replaces `backup/` as well** as `src tests scripts`, so a Go file deleted in
  git is deleted on the NAS, where it would otherwise still be built. One test pins the exact list
  and checks that `backups` (with an s, which is where the backups can be) and `data` are never in it.
  Another checks that every folder in git is either in the list or named as left alone on purpose, so
  a new top-level folder can't be forgotten.
* **`compare-backups.py` is for the week and is deleted at step 6.** The NAS has no `sqlite3`, and
  comparing three databases by hand each day is what would make the week not happen. It runs inside
  the app container (`docker compose exec -T app python - < scripts/compare-backups.py`, because the
  image holds no `scripts/`), only reads, and prints every table's rows for the live database, the
  app's newest backup and the service's newest, plus the restored copy when given one. It was
  checked in the real app image against the dev data and a real service backup, and a test runs it
  against a backup made by each real program. A table that differs is marked `*` but is not a
  failure: the two were made at different times. It exits 1 for a missing backup or one that fails
  the integrity check.
* **Review fix, 2026-12-15: only `schedule` handles stop signals.** `main()` had installed the
  handler for every command, but only `schedule` ever looked at it, so Ctrl-C and `docker stop` were
  swallowed by a `run` that was busy (checked: held the database locked and sent a real `run`
  Ctrl-C twice and SIGTERM; it ignored all three and only ended when its 5 s lock wait ran out). The
  handler is now set up inside `schedule` (`stopOnSignal`) and hands the signals back to the system
  after the first, so a second one ends a stuck `schedule` at once. Four tests start the real program
  as its own process and send it real signals; three failed on the old code (the fourth, that the
  first signal lets a backup in progress finish, is the behaviour that had to stay) and each was
  checked by breaking the fix. The real container still stops in under a second with exit 0.
  **A side effect**: a `run` stopped half way leaves a hidden `.runlog-….db.part` file. Nothing sweeps
  them (retention ignores them), and Docker's forced kill already did the same; a sweep of old ones
  at the start of a run is a possible small follow-up, not done.
* **Review fix, 2026-12-15: a guard that cannot tell no longer says "no".** `fsx.Exists` answered
  false for any `Lstat` error, so a file that was there but could not be looked at (permission
  denied, a disk or share fault) counted as absent, and the two guards built on it (do not overwrite
  a backup name; do not restore over a live `runlog.db`) would walk on to a rename that replaces
  silently. `Exists` now returns `(bool, error)`: false only for "not found", and for anything else
  the error, worded `could not check whether <path> exists: permission denied`. Both guards refuse
  with that reason (`..., so no backup was made` / `..., so nothing was restored and nothing was
  replaced`). The reviewer's literal fix (any error means "yes") would have refused too, but with
  "there is already a database", which is the wrong reason. Realistic risk was always very low (local
  disks, and `restore` is a manual command for an empty folder), and the cost if it happened is the
  one thing `restore` promises never to do, so it was worth the 30 lines. Three tests fail on the old
  code and each of four breakages of the fix is caught.
* **Review fix, 2026-12-15: raw files are flushed to disk before they get their name.** The raw copy
  wrote each file under a temporary name, set its time, and renamed it, but never flushed the data
  (the database backup and `restore` always did). A copy with the original's size and time counts as
  "unchanged" for good, so after a power cut a file that kept its name, size and time but lost some
  data would never be copied again. `rawcopy.write` now flushes the file before it is closed, so
  before it gets its time and its real name; a failed flush is a failure for that file like any other
  (reason shown, no real name, an older copy untouched). Left out on purpose: syncing the folder
  after each rename, since a lost rename only means the file is copied again next run. The cost is
  one flush per file that is actually copied: a full first copy of 3,051 made-up files (114 MB) took
  12.4 s instead of 0.4 s on a Mac SSD (about 4 ms a file; a NAS disk will be slower), and a run with
  nothing new to copy takes no longer. A test hook (`rawcopy.flush`, as in `restore` and `snapshot`)
  lets two tests check that it happens while the file still has its temporary name, with all the
  data written, and that a failure is reported. Four breakages of the fix are each caught. What a
  test cannot show is the power cut itself.
* **Review fix, 2026-12-15: `restore` can no longer replace a database that appears mid-restore.**
  `Restore` checked "is there already a `runlog.db`?" first, then spent seconds copying, checking and
  flushing, then used `os.Rename`, which replaces what is at the target without a word. A database
  created in that gap (the app starting, `init-db`) would have been replaced and `restore` would
  have said "Restored" (reproduced with two real processes: exit 0, the other file gone). The last
  step is now `fsx.RenameNoReplace`: it makes a hard link, which fails if the name is taken and is
  decided by the file system in one step, then removes the temporary name. (A first version fell
  back to "look once more, then rename" on a disk that cannot make links; that was removed, see the
  next note.) Refusing says "a database appeared at ... so nothing was
  replaced and nothing was restored" and exits 1. The first check stays, to refuse early with the
  plainer message. `snapshot.Take` has the same check-then-rename shape and was left alone: its names
  are to the second, and two runs in the same second already collide on the temporary file and fail
  before the rename. Tests: one in `restore` (a hook creates the file mid-restore), five in `fsx`
  (free, taken by a file/folder/broken link/empty file, no-link disk free and taken, unsearchable
  folder, missing temporary file). Five breakages of the fix are each caught. Checked in the real
  container on a bind mount: links work there, the restore leaves only `runlog.db` (link count 1),
  and a second restore is refused.
* **Review fix, 2026-12-15: the retention policy is checked where the deleting happens.**
  `retention.Policy.Validate` ("refuse a policy that could delete every backup") was called by
  nothing; the only guard was the range check in `main.go`. A `runner.Config` whose `Policy` was
  never filled in is all zeros, which keeps nothing: checked on the old code, `Run` made the new
  backup, **reported success** (exit 0, no warning), and left zero backups, the new one included.
  The CLI could not reach that (settings are checked first), but any other caller of `runner.Run`,
  or a later edit to `main.go`, could. Now `Run` validates once, before anything is made or touched,
  and a bad policy fails every destination with "Nothing was done: the retention policy is not safe
  to use (...)", writes that to each `status.json`, makes no backup, copies no raw files and deletes
  nothing; and `prune` checks again itself, since it is the one place a backup is removed. `main.go`
  keeps its checks on purpose: they refuse at startup with exit 2 and the name of the flag (so
  `schedule` never starts on a bad setting), and they hold the upper limits (365, 520, 240), which
  only guard against typing 3650 and are not a safety rule (keeping more deletes nothing). A test
  walks 90 combinations around every limit and checks that anything `main.go` accepts passes
  `Validate`, so the two cannot drift. Tests: a table of six dangerous policies run against two
  destinations each, and `prune` called directly. Six breakages of the fix are each caught.
* **Review fix, 2026-12-15: the docs said `docker compose up -d backup` where the app had to be made
  again too.** The app and the service both mount `RUNLOG_BACKUP_HOST_DIR` (the app read-only, to
  show the backups), and a running container keeps the mounts and environment it started with.
  Checked in a scratch Compose project with two services sharing a folder variable: after the
  variable changed, `up -d backup` recreated only the backup service and the app kept reading the
  old folder (Settings would show old backups, then warn they are stale after 48 hours); `up -d app
  backup` and plain `up -d` both fixed it, and plain `up -d` on an unchanged project restarted
  nothing. `docs/backups.md` (the first start, and changing the folder) and `backup/README.md` now
  say plain `docker compose up -d` and why. The first-start line had the same fault: on an existing
  install the app's own config changed too (the `/backups` mount and `RUNLOG_BACKUPS_DIR`). The
  deploy scripts and every other doc already used plain `up -d`.
* **Review fix, 2026-12-15: the README's contract-test command assumed the wrong folder.** The page's
  first block ends with the shell inside `backup/`, but the pytest command after it uses paths from
  the repository root, so a reader going down the page got `file or directory not found:
  tests/test_backup_contract.py` (exit 4); the examples after it need `backup/` again. The command
  is now `(cd .. && RUNLOG_BACKUP_BIN=backup/dist/runlog-backup uv run pytest ...)`, a subshell that
  leaves the shell in `backup/`, and the next block says which folder it is for. Checked by running
  the page's own commands in order, in one shell, against scratch data. CI is unaffected (it runs
  from the root).
* **Review fix, 2026-12-15: a test's writer goroutine is stopped on every way out of the test.**
  `TestEveryCopyIsWholeWhileAnotherProcessKeepsWriting` only stopped its writer at the end. A
  `t.Fatal` before that (a torn snapshot, or one inside `testutil.Counts`) ran `defer writer.Close()`
  first, after which every `Begin` fails, and the loop's answer to a failed `Begin` is `continue`
  without looking at `stop`: reproduced by forcing the check to fail, after which the process burned
  1.00 of a core until the test binary exited (0.00 on the passing path). One idempotent
  `stopWriter` (`sync.Once`: close `stop`, wait) is now deferred after `writer.Close()`, so it runs
  before it, and the test calls it too before it reads `commits`. On the forced failure the process is
  idle again (0.00 of a core), and taking the defer out brings the spin back. The other three
  goroutines in the module (`signals_test.go`, `schedule_test.go`, `main.go`) were read and are
  already stopped on every path. Test-only change. The reviewer's other claim, a race with
  `t.TempDir()` cleanup, did not apply: a goroutine on a closed database touches no files.
* **Review fix, 2026-12-15: `schedule` compares the recorded time with its own at whole-second
  precision.** The loop remembers when it started a run (`lastRun`, the clock's reading, with
  fractions of a second) and treats a destination whose `status.json` is older than that as "that
  run left no record", which then waits `RetryAfterFailure` (an hour) before a repeat. But
  `status.Write` truncates `Finished` to whole seconds, so a run that did record itself looked
  unrecorded in all but the one case in a thousand where it started exactly on a second. For a daily
  slot the harm is small: the hour's wait only matters when the next slot is less than an hour away,
  as after a catch-up at start-up or a failure shortly before the slot, where it pushed a 06:30 run
  to 06:45 and broke the rule that a failure is retried "not later than the next slot". The comparison
  now uses `lastRun.Truncate(time.Second)`. Tests (the old ones all start on a whole second, where
  truncating changes nothing): the first run fails or works, started 0, 1, 300 and 999 ms into a
  second, expecting the second run at 06:30 on the dot (six of those eight failed before the fix), and
  the "cannot record itself" guard at three fractions, with no status and with an old one, to show the
  narrowing did not weaken it. Three breakages (truncation undone, either half of the guard
  disabled) are each caught. Checked with the real clock too, the old and new binaries side by side
  on scratch data with the daily slot a minute and a half away: both backed up at once at start-up
  (22:10:3x); the old one then logged "Next backup: 23:10" and skipped the 22:12 slot, the new one
  logged "Next backup: 22:12" and made that backup on the dot.
* **Review fix, 2026-12-16: `restore` has no rename fallback on a disk that cannot make hard links.**
  The fallback (look at the target once more, then `os.Rename`) was the one path on which a database
  that appeared in those microseconds would still be replaced without a word, with `restore` saying
  "Restored". Asked whether it mattered on a Linux-only set-up, the answer was no: ext4, btrfs and xfs
  (and APFS, and tmpfs, which the container's `/tmp` and so `verify` use) all make links, and a disk
  that cannot (FAT or exFAT, some network shares) cannot hold the live SQLite database safely either.
  So it was removed rather than patched. `fsx.RenameNoReplace` now only links; a link refused with
  EPERM, ENOTSUP, EOPNOTSUPP, ENOSYS or EMLINK returns `fsx.ErrNoLinks` with the system's reason,
  other failures (a permission problem, say) are passed on as they are, and `restore` says "could not
  write ...: this disk cannot make hard links: ... Restore into a folder on a disk that can make them,
  then move runlog.db into place". Nothing is changed and no temporary file is left. Checked on a real
  exFAT disk image (plain `ln` says "Operation not supported"): exit 1, the message above, the data
  folder empty; and the same restore onto APFS works. Tests: every refusing errno with the name free
  and taken, another failure passed on, and `restore` with a stand-in for the publish step (new hook
  `restore.publish`); five breakages of this are each caught. `docs/backups.md` says it too. Backups
  are not affected: they use a plain rename into the backup folder, which can be a share. The reviewer's
  premise that the plan lists link-less disks as supported was not in the plan, and in the race it
  described `restore` returns success, so the "nothing was replaced" message is not printed.
* **Known and left alone: two backups at once.** Two runs into one folder share one temporary name
  for `status.json` (and, if started in the same second, for the backup itself). The status race
  needs both to finish within milliseconds and only costs a warning that clears on the next run. Two
  runs started in the same second both fail with exit 1 (nothing already backed up is touched, and a
  re-run works). 120 forced collisions never produced a broken `status.json`. The schedule runs once
  a day and a second run only comes from a deploy, so this was judged not worth a lock; unique
  temporary names would leave stray files after a crash, which is worse. A lock per destination is
  the fix if it ever matters.
* **The backup `Dockerfile` now builds on Docker's old builder too** (found 2026-12-15, just before
  the first NAS deploy). It began `FROM --platform=$BUILDPLATFORM`, which only BuildKit sets: the old
  builder stopped at that line with "failed to parse platform". The line is now
  `${BUILDPLATFORM:-linux/amd64}`, and an empty `GOOS` and `GOARCH` (also unset by the old builder)
  mean "this machine". Checked four ways on the Mac: the old builder, BuildKit native, BuildKit
  `--platform linux/amd64`, and running the old-builder image. Not checked: that the NAS's Docker
  uses either one, which is why both work.
* **A test that failed on Mondays and Tuesdays is fixed.** `test_the_pack_page_lists_how_much_space_each_part_takes`
  seeded a run two days ago and asked for the newest week, which on those two days is last week. It
  was the failure listed since step 2, and it matters here because `deploy-nas.sh` runs the whole
  suite before it sends anything.
* **The overlap week sets the service's time apart from the app's** (`RUNLOG_BACKUP_SERVICE_TIME=07:00`
  in the NAS's `.env`), which the temporary variable from step 3 exists for.
* **During the week Settings and the warning follow the service only**, as step 4 decided. The app's
  own backups are not shown, so the daily comparison is how you see both.

**Not done, and why:** the NAS steps, because they need your DSM and your password; Hyper Backup,
which can't be tried from here; and anything about how long the first service run takes on the NAS
(3,051 raw files took seconds on the Mac, and a NAS disk is slower). The DSM wording in the docs was
written from memory of DSM and says so.

**Before a deploy to the NAS:** `scripts/nas-update.sh` runs `docker compose build` and `docker
compose up -d`, so deploying this starts the backup service there, and the app now mounts the same
folder read-only. Without `RUNLOG_BACKUP_HOST_DIR` that is `/volume1/runlog/backups` on the same disk,
made by Docker as root, which the service can't write to: the update then stops at its backup step,
having changed nothing. Step 5's preparation (a DSM shared folder, `RUNLOG_BACKUP_HOST_DIR` in the
NAS's `.env`, the folder made, owned by `RUNLOG_UID` and seeded) comes first:
[Backups on a NAS](synology-nas.md#backups-on-a-nas). (`deploy-nas.sh` used to leave `backup/` alone
on the NAS, so a Go file deleted later would have stayed there. Step 5 fixed that.)

## What step 6 changed

Done 2026-12-30, after the service had been running on the NAS since 2026-12-15.

| Plan said | Now |
| --- | --- |
| Set `RUNLOG_BACKUP_TIME=off` for the app first, as its own change | Skipped. Git can bring the code back, and with the compose line going back to `RUNLOG_BACKUP_TIME`, a leftover `off` in `.env` would have turned the service off. |
| `backup.py` shrinks to reading | It is now `backup_status.py`, so the name says what it does. |
| `RUNLOG_BACKUP_SERVICE_TIME` is temporary | Gone. Compose maps `RUNLOG_BACKUP_TIME` to the service again. |
| The contract test runs both ways | One way: what the program writes and restores, the app reads. The tests that a restore brings back notes, ratings, shoes, the plan and the login now restore with the program, so they are skipped without `RUNLOG_BACKUP_BIN`. |
| (not said) | With `RUNLOG_BACKUPS_DIR` unset, Settings says the app has not been told where the backups are. Without Docker nothing backs up unless the program is run by hand. |
| (not said) | `scripts/compare-backups.py`, the `/backup-copy` mount and its `RUNLOG_BACKUP_COPY_HOST_DIR` setting are gone. |

**Before the deploy that carries this**, the NAS's `.env` needs the changes in
[Coming from the app's own backups](backups.md#coming-from-the-apps-own-backups).

## Risks

* **A second language.** The surface is small and the contract is a folder of files, but it is a
  second toolchain (Go 1.27.5 is at `/usr/local/go/bin` on this Mac, and not on the shell's `PATH`), a second CI job and a second place for
  Dependabot. Mitigated by keeping the program to the list above.
* **A port can lose a check.** The test list above is the mitigation, and step 5 runs both side by
  side before anything is deleted.
* **Counts and integrity are not the same as correct.** Both implementations check only that the
  file is a sound SQLite database with the rows it came from. The shrink alert and the weekly
  generations are what protect against the app writing bad data.
* **A shared SQLite file between containers** is fine on one host with the default journal (the same
  kernel, no WAL), and not on a network filesystem. The data folder stays local.
* **A long backup stalls writers.** The rollback journal lets a reader block a commit. At 1 MB that is
  milliseconds; the same is true of the Python backup today. Revisit if the database grows a hundred
  times.
* **The backup no longer waits for a sync.** The Python version skips its turn while a sync runs. The
  new one doesn't look at `sync_runs` (that would couple it to the schema) and takes a consistent
  snapshot even mid-sync. The slot is half an hour after the sync, so it is rare, and a snapshot
  during a sync is only missing the rest of that sync, which tomorrow's has.
* **Host loss.** One more container on the same NAS doesn't protect against the NAS. That is the
  destination's job: a shared folder that Hyper Backup copies off the machine.

## Decisions, with the defaults I would take

1. **Same repository**, in `backup/`, rather than a second repo: one clone, one `compose.yaml`, and
   the contract test can run in the same CI.
2. **A compose service with `schedule`** is the way it runs for everyone. DSM Task Scheduler on the
   host is the optional extra for the NAS (step 7).
3. **One destination setting** replaces `data/backups/` and the second folder. The default,
   `./backups` beside `data/`, is on the same disk, as today; the docs say to point it elsewhere.
4. **Retention 14 daily, 8 weekly, 12 monthly.**
5. **The shrink alert warns and holds the pruning**, and does not refuse the backup: 20% and 5 rows.
6. **No ping URL, no network, no encryption** in the first version.
7. **The Python code goes only after a clean week of both running**, as its own change.
8. **`modernc.org/sqlite`** (v1.64.0 in the spike, which bundles SQLite 3.54.1) and the Go that is
   installed (1.27.5). The spike confirmed both.

## Docs and files this touches

`docs/backups.md` (rewritten: the service, the destination, restore without the app, verify),
`docs/reference.md` (settings and commands), `docs/updating.md` and `docs/synology-nas.md` (the
pre-update backup command, the shared folder, Hyper Backup), `docs/security.md` and
`docs/troubleshooting.md` (the "second folder" wording and its owner), `docs/getting-started.md` (the
`mkdir data/backup-copy` line), `docs/development.md` (Go tests, the CI job), `README.md` (the
Backups bullet), `.env.example`, `compose.yaml`, `scripts/nas-update.sh`, `.dockerignore` and
`.gitignore` (built binaries), and `.github/workflows/tests.yml`.
