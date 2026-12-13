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
3. Sends the committed files to the NAS. `src/`, `tests/` and `scripts/` are replaced whole, so a
   file you deleted is deleted there too. The NAS's `.env` and `data/` are never touched.
4. On the NAS (`scripts/nas-update.sh`, run with `sudo`): waits up to 2 minutes if a sync is
   running, backs up the database, builds the image, runs `init-db`, restarts the app and waits for
   it to say it is healthy. The commit it deployed is written to `.deployed-commit` on the NAS.

It asks for the NAS password twice, once to log in and once for `sudo`. A change that adds a
migration is handled by step 4: the backup comes first. Code can be rolled back by deploying an
older commit, but a migration can't: restore the backup instead (see [Backups](backups.md)).

## Reaching it from your devices

The app answers only on the NAS itself. To use it from your phone or another computer, see
[Tailscale](tailscale.md), which also covers installing it on a Synology.
