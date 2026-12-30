# runlog-backup

The backup and restore program for runlog. It is separate from the web app on purpose: it shares no
code with it, talks to it only through files (`runlog-YYYYMMDD-HHMMSS.db`, `raw/` and `status.json`),
and keeps working when the app does not. The design, and why, is in
[docs/backup-service-plan.md](../docs/backup-service-plan.md).

```bash
cd backup
go test ./...                                   # the tests, about 20 seconds
go vet ./... && gofmt -l .                      # nothing should be printed
CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o dist/runlog-backup ./cmd/runlog-backup

# for the NAS (x86-64), from this Mac, with no emulation and no Docker:
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="-s -w" -o dist/runlog-backup-linux-amd64 ./cmd/runlog-backup
```

Some Python tests run the built binary, to check that the two sides agree and that a restore brings
everything back (they are skipped without it).
They run from the repository root, so this steps up one folder in a subshell and leaves you in
`backup/` for the commands below:

```bash
(cd .. && RUNLOG_BACKUP_BIN=backup/dist/runlog-backup uv run pytest)
```

Using the program, from `backup/` (so `../data` is the project's data folder):

```bash
dist/runlog-backup run --data ../data --to /somewhere/backups     # back up (settings can come from RUNLOG_* variables)
dist/runlog-backup schedule --data ../data --to /somewhere/backups   # back up every day at 06:30 until stopped
dist/runlog-backup status --to /somewhere/backups                 # are backups happening? exit 1 if not
dist/runlog-backup verify --from /somewhere/backups               # restore the newest into a temporary folder and check it
dist/runlog-backup restore --from /somewhere/backups --to ./data  # fill an empty data folder
dist/runlog-backup help
```

Exit codes: 0 fine, 1 failed, 2 wrong options or settings, 3 a backup was made but needs a look.

## The container

`Dockerfile` builds the program into an image with nothing else in it (about 11 MB), and
`compose.yaml` runs it as the `backup` service, with the data folder read-only and no network. From
the project folder:

```bash
docker compose up -d                 # builds it, and backs up straight away. Not `up -d backup`: the
                                     # app mounts the same folder, so it has to be made again too
docker compose logs backup
docker build --platform linux/amd64 backup    # an x86-64 image from an Apple silicon Mac: the Go
                                              # compile is native, so no emulation and about 10 s
```

The image's health check is `runlog-backup status`. `schedule` stops cleanly on the first SIGTERM or
Ctrl-C (it finishes a backup that is in progress first), and a second one ends it at once. Every
other command stops at once on either, like any program: a backup killed half way leaves only a
hidden `.part` file, never a half-written backup under a real name. A bad setting makes `schedule`
exit 2 at once with a message that names the setting. [docs/backups.md](../docs/backups.md) is the user's side of all this.

The code is in `internal/`: `schedule` (when a backup is due, and the loop that waits for it, on a
clock the tests control), `snapshot` (the verified copy, and the crash case), `retention`,
`shrink` (the alert), `rawcopy`, `restore` (and verify), `runner` (one run), `status`, `store` (what
a backup folder looks like), `sqldb` (the only code that talks to SQLite), `fsx` and `testutil`.
Nothing in it knows runlog's tables, so a migration in the app never needs a change here.
