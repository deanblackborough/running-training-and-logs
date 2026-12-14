#!/bin/sh
# Runs ON the NAS, as root, in the project folder: sudo sh scripts/nas-update.sh <commit>
#
# scripts/deploy-nas.sh (on your computer) sends the new files and then runs this. You can also
# run it yourself after copying files across by hand. It is plain sh on purpose: DSM has no bash
# you can count on.
#
# In order. It stops at the first thing that goes wrong (set -e), and says where:
#   1. Waits (up to 2 minutes) for a running sync or backfill to finish, so it is not cut off.
#   2. Backs up the database with the backup service (`backup run`: the same program, checks and
#      folder as the daily backup, and it makes the new status.json the app shows). If that fails,
#      it stops here and nothing has changed.
#   3. Builds the new image.
#   4. Brings the database up to date (init-db, which does nothing if it already is).
#   5. Restarts the app on the new image.
#   6. Waits (up to 90 seconds) for the app to say it is healthy.

set -eu

cd "$(dirname "$0")/.."
COMMIT="${1:-unknown}"

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }

[ -f compose.yaml ] || fail "there is no compose.yaml in $(pwd)"
[ -f .env ] || fail "there is no .env in $(pwd)"

# A command run over ssh gets a short PATH, without the folder DSM keeps docker in, so docker
# works when you log in yourself and is "not found" here. Look in the places DSM puts it.
DOCKER_DIRS="/usr/local/bin /var/packages/ContainerManager/target/usr/bin /var/packages/Docker/target/usr/bin"
if ! command -v docker > /dev/null 2>&1; then
    for dir in $DOCKER_DIRS; do
        if [ -x "$dir/docker" ]; then
            PATH="$PATH:$dir"
            export PATH
            break
        fi
    done
fi
command -v docker > /dev/null 2>&1 \
    || fail "docker was not found on this PATH or in: $DOCKER_DIRS. Nothing was changed. Log in to the NAS yourself, run 'which docker', and add that folder to DOCKER_DIRS at the top of scripts/nas-update.sh."
docker compose version > /dev/null 2>&1 \
    || fail "'docker compose' does not work here (needs Docker Compose v2). Nothing was changed."

# How many syncs are running right now: a number, or "unknown" if the app is stopped or can't say.
running_syncs() {
    if [ -z "$(docker compose ps -q app)" ]; then
        echo unknown
        return
    fi
    docker compose exec -T app python - <<'PY' 2> /dev/null || echo unknown
import sqlite3

db = sqlite3.connect("file:/data/runlog.db?mode=ro", uri=True)
print(db.execute("SELECT count(*) FROM sync_runs WHERE status = 'running'").fetchone()[0])
PY
}

say "Checking that no sync is running"
waited=0
while :; do
    count=$(running_syncs)
    if [ "$count" = 0 ]; then
        break
    fi
    if [ "$count" = unknown ]; then
        echo "Could not tell whether a sync is running (the app may be stopped). Carrying on."
        break
    fi
    if [ "$waited" -ge 120 ]; then
        fail "a sync or backfill is still running after 2 minutes. Nothing was changed. Run this again later."
    fi
    if [ $((waited % 30)) -eq 0 ]; then
        echo "A sync is running. Waiting for it to finish (${waited}s so far)..."
    fi
    sleep 5
    waited=$((waited + 5))
done

# The backup service's own image is used as it is now (made first if there is none), for the same
# reason the app used to be: the safety step should not depend on the code about to be deployed. It
# backs up whatever tables the database has, so it does not matter that the app is about to change.
# Its exit code says how it went: 0 made, 3 made but it has something to say (the data shrank, a raw
# file could not be copied: it has already printed what), anything else nothing was made.
say "Backing up the database (the backup service, the same as the daily backup)"
backup_note=
if [ -f data/runlog.db ]; then
    if docker compose run --rm backup run; then
        :
    else
        code=$?
        if [ "$code" = 3 ]; then
            backup_note="The backup was made, but the backup service had something to say about it (above, and in Settings). Read it: the update went ahead."
        else
            fail "the backup failed (exit $code), so nothing was changed. The reason is above. If it says permission denied, the backup folder (RUNLOG_BACKUP_HOST_DIR in .env, or backups/ if that is not set) must exist and belong to RUNLOG_UID: see docs/synology-nas.md. Fix it and run this again."
        fi
    fi
else
    echo "There is no database yet, so there is nothing to back up."
fi

say "Building the new image"
docker compose build

say "Bringing the database up to date"
docker compose run --rm app runlog init-db

say "Restarting the app on the new image"
docker compose up -d

say "Waiting for the app to be healthy"
tries=0
while :; do
    cid=$(docker compose ps -q app)
    state=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2> /dev/null || echo unknown)
    if [ "$state" = healthy ]; then
        break
    fi
    tries=$((tries + 1))
    if [ "$tries" -ge 45 ]; then
        docker compose logs --tail 30 app || true
        fail "the app is '$state' after 90 seconds. Its last log lines are above. The new version is running; the backup made before the update is the newest one in the backups folder."
    fi
    sleep 2
done

printf '%s\n' "$COMMIT" > .deployed-commit
say "The app is healthy"
docker compose ps
echo "The NAS is running commit $COMMIT."
if [ -n "$backup_note" ]; then
    printf '\nNote: %s\n' "$backup_note"
fi
echo "A restart syncs once by itself if the last sync was over half an hour ago."
