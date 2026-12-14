#!/usr/bin/env bash
# Update the app on a Synology NAS from this computer, with one command:
#
#   scripts/deploy-nas.sh                check, test, send the latest commit, rebuild, restart
#   scripts/deploy-nas.sh --skip-tests   the same, without the ruff and pytest run
#
# It assumes you build the image on the NAS (see docs/synology-nas.md).
# Tell it where the NAS is in a file called .env.nas in the project folder (git ignores every
# .env.* file), or in your shell:
#
#   RUNLOG_NAS_HOST=your-nas-user@your-nas-address
#   RUNLOG_NAS_DIR=/volume1/runlog          (optional: this is the default)
#
# What it does, in order. It stops at the first thing that goes wrong.
#   1. Refuses to go on if tracked files have uncommitted changes: only what is committed is sent.
#   2. Runs ruff and the tests.
#   3. Sends the committed files to the NAS (git archive over ssh). The NAS's .env, data/ and
#      backup folder are never touched.
#   4. Runs scripts/nas-update.sh on the NAS, which backs up (with the backup service), builds,
#      migrates, restarts and waits for the app to say it is healthy.
# It asks for the NAS password twice: once to log in and once for sudo.

set -euo pipefail

# Prints the comment block at the top of this file.
usage() {
    awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"
}

SKIP_TESTS=0
for arg in "$@"; do
    case "$arg" in
        --skip-tests) SKIP_TESTS=1 ;;
        -h | --help) usage; exit 0 ;;
        *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

cd "$(dirname "$0")/.."

step() { printf '\n==> %s\n' "$*"; }
die() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }

# Where the NAS is. The environment wins over the file.
if [ -z "${RUNLOG_NAS_HOST:-}" ] && [ -f .env.nas ]; then
    set -a
    # shellcheck disable=SC1091
    . ./.env.nas
    set +a
fi
HOST="${RUNLOG_NAS_HOST:-}"
DIR="${RUNLOG_NAS_DIR:-/volume1/runlog}"
[ -n "$HOST" ] || die "RUNLOG_NAS_HOST is not set. Put a line like RUNLOG_NAS_HOST=user@nas-address in .env.nas"
case "$DIR" in
    /?*/?*) ;;
    *) die "RUNLOG_NAS_DIR must be a full path such as /volume1/runlog, not '$DIR'" ;;
esac

step "Checking that everything is committed"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    git status --short --untracked-files=no
    die "there are uncommitted changes. Only committed work is sent: commit (or stash) first."
fi
COMMIT=$(git rev-parse --short HEAD)
echo "Deploying $COMMIT: $(git log -1 --format=%s)"

if [ "$SKIP_TESTS" = 1 ]; then
    step "Skipping ruff and the tests (--skip-tests)"
else
    step "Running ruff and the tests"
    uv run ruff check src tests
    uv run pytest -q
fi

# One folder for the packed files and the ssh connection. Logging in once and reusing the
# connection is what makes the password ask only once for the ssh part.
WORK=$(mktemp -d /tmp/runlog-deploy.XXXXXX)
SSH=(ssh -o ControlMaster=auto -o "ControlPath=$WORK/ssh" -o ControlPersist=10m -o ServerAliveInterval=30)
cleanup() {
    "${SSH[@]}" -O exit "$HOST" > /dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT

step "Packing commit $COMMIT"
git archive --format=tar -o "$WORK/source.tar" HEAD

step "Sending it to $HOST:$DIR (the NAS asks for your password)"
# src, tests, scripts and backup (the backup program's source) are replaced whole, so a file deleted
# in git is deleted on the NAS too. The cd comes first, so nothing is removed unless the folder
# exists. Mind the name: `backup` is source code; `backups` (with an s) can be where the backups are,
# and must never be in this list. tests/test_nas_scripts.py checks that.
"${SSH[@]}" "$HOST" "cd '$DIR' && rm -rf src tests scripts backup && tar -xf - -C '$DIR'" < "$WORK/source.tar" \
    || die "could not send the files. Nothing has been rebuilt: the app on the NAS is as it was."

step "Updating on the NAS (the NAS asks for your password again, for sudo)"
"${SSH[@]}" -t "$HOST" "cd '$DIR' && sudo sh scripts/nas-update.sh '$COMMIT'" \
    || die "the update on the NAS did not finish. The new files are on the NAS but the app is only changed if the messages above got as far as 'Restarting'. Read them: they say how far it got. Running this again is safe."

step "Done"
echo "The NAS is running $COMMIT."
