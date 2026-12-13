# Getting started

[← runlog](../README.md)

From nothing to a running app with your Garmin history in it. About 10 minutes, plus the first
download.

## What you need

* A Garmin account whose runs you want to log, and a Personal API key for it (step 2 below).
* [Docker Desktop](https://www.docker.com/products/docker-desktop/), or Docker with Compose, running.
* `git`. To work on the code you also want [uv](https://docs.astral.sh/uv/) (see
  [Working on the code](development.md)).

## Set it up

### 1. Get the code and your settings file

```bash
git clone https://github.com/deanblackborough/running-training-and-logs.git
cd running-training-and-logs
cp .env.example .env
chmod 600 .env       # your Garmin key is in it: only you should read it
mkdir -m 700 data    # your health data goes here: only you should read it
mkdir -m 700 data/backup-copy   # Docker makes a missing one as root on Linux
```

### 2. Make a Garmin key

Sign in to Garmin Connect and open
<https://connect.garmin.com/app/settings/personalApiToken>. Garmin shows its terms for the key: read
them, they can change. Make the key, and note the date Garmin says it expires (a key lasts at most a
year). Put both in `.env`:

```
GARMIN_PERSONAL_API_KEY=the key you were shown
GARMIN_KEY_EXPIRES=2027-11-21
TZ=Europe/London
```

`TZ` is your own time zone: it makes "today" and the daily times match your local dates. With the
expiry date set, the app warns you on every page for the last 14 days before the key runs out. When
that day comes, see [When the Garmin key runs out](garmin-key.md).

### 3. Build it, make the database and set the password

```bash
docker compose build
docker compose run --rm app runlog init-db
docker compose run --rm app runlog set-password
```

`set-password` asks twice and shows nothing as you type. It needs at least 16 characters, and a few
unrelated words make a good one. Only a hash of it is kept, in the database, so your backups carry
it. There is no setting that turns the login off, and until a password is set the app shows one
page that says how to set it and nothing else. Run `set-password` again to change it, or if you
forget it: that logs every browser out.

### 4. Start it

```bash
docker compose up -d
```

Open <http://127.0.0.1:8000>. The app syncs by itself when it starts and every day at 06:00, so new
runs appear without you doing anything, as long as Docker is running.

### 5. Bring in your history (optional, and the app works without it)

Ask what it would do first, then do it. It takes about 40 minutes for about 900 activities, because
the app pauses a second between requests to be polite to Garmin, and you can use the app meanwhile.
It is safe to stop (press Ctrl-C) and run again: it carries on where it stopped.

```bash
docker compose run --rm app runlog backfill --dry-run
docker compose run --rm app runlog backfill
docker compose run --rm app runlog reconcile
```

The last command compares the year-by-year counts with what Garmin lists. Every year should say
`ok`. Your oldest activities are reached as far back as Garmin's list goes.

That's it. The main page is your training log, a week to a row with a dot for each run; open a run
to add your notes.

## Where next

* [Using it](using-it.md): what each page does.
* [Backups](backups.md): the app backs up by itself, and a second folder keeps a copy off this disk.
* [Tailscale](tailscale.md): use it from your phone or another computer.
* [Synology NAS](synology-nas.md): run it on a NAS instead of your computer.
* [Updating](updating.md): what to run after you pull new code.
