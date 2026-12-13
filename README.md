# runlog

A personal running log. It pulls your runs from Garmin, lets you add your own notes and ratings to
each one, keeps all of it in a database that is yours, and gives you a pack to paste into Claude to
get an analysis or a training plan. Claude is not part of the app: you paste the pack in yourself.

Everything runs on hardware you own, in Docker (your computer, or a NAS), and nothing leaves it
unless you copy it out. One password guards every page, and the app answers only on `127.0.0.1` of
the machine that runs Docker. To reach it from your other devices, put that machine on a
[Tailscale](https://tailscale.com) network (see below). Your health data and notes are in `data/`,
and your Garmin key is in `.env`. Git ignores both. Never commit either.

This is an independent personal project. It is not affiliated with, endorsed by or supported by
Garmin, and Garmin is a trademark of Garmin Ltd. or its subsidiaries. Each person uses their own
Garmin Personal API key, for their own data, under the terms Garmin shows when the key is made.

### Training log overview

![dashboard.png](dashboard.png)

### Plan overview

![planning.png](planning.png)

## What you need

* A Garmin account whose runs you want to log, and a Personal API key for it (step 2 below).
* [Docker Desktop](https://www.docker.com/products/docker-desktop/), or Docker with Compose, running.
* `git`. To work on the code you also want [uv](https://docs.astral.sh/uv/) (see the end).

## Set it up (about 10 minutes, plus the first download)

**1. Get the code and your settings file.**

```bash
git clone https://github.com/deanblackborough/running-training-and-logs.git
cd running-training-and-logs
cp .env.example .env
chmod 600 .env       # your Garmin key is in it: only you should read it
mkdir -m 700 data    # your health data goes here: only you should read it
mkdir -m 700 data/backup-copy   # Docker makes a missing one as root on Linux
```

**2. Make a Garmin key.** Sign in to Garmin Connect and open
<https://connect.garmin.com/app/settings/personalApiToken>. Garmin shows its terms for the key: read
them, they can change. Make the key, and note the date Garmin says it expires (a key lasts at most a
year). Put both in `.env`:

```
GARMIN_PERSONAL_API_KEY=the key you were shown
GARMIN_KEY_EXPIRES=2027-11-21
TZ=Europe/London
```

`TZ` is your own time zone: it makes "today" and the daily times match your local dates. With the
expiry date set, the app warns you on every page for the last 14 days before the key runs out.

**3. Build it, make the database and set the password.**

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

**4. Start it.**

```bash
docker compose up -d
```

Open <http://127.0.0.1:8000>. The app syncs by itself when it starts and every day at 06:00, so new
runs appear without you doing anything, as long as Docker is running.

**5. Bring in your history (optional, and the app works without it).** Ask what it would do first,
then do it. It takes about 40 minutes for about 900 activities, because the app pauses a second
between requests to be polite to Garmin, and you can use the app meanwhile. It is safe to stop (press
Ctrl-C) and run again: it carries on where it stopped.

```bash
docker compose run --rm app runlog backfill --dry-run
docker compose run --rm app runlog backfill
docker compose run --rm app runlog reconcile
```

The last command compares the year-by-year counts with what Garmin lists. Every year should say
`ok`. Your oldest activities are reached as far back as Garmin's list goes.

That's it. The main page is your training log, a week to a row with a dot for each run; open a run
to add your notes.

## Using it

* **The log.** The main page is a diary: each row is a week, each run a dot (its size is the
  distance, its colour the heart rate zone of the run's average: blue for easy, green for zone 3,
  amber for zone 4 and up), with the week's total and how its time split between Easy, zone 3 and
  zones 4 and up. A dashed ring marks a run you haven't given a feel or effort yet, and a box
  marks today. Anything that isn't a run (a walk, a ride, a gym session) is a small grey circle.
  On a day with a run it is a core inside the run's dot, about half its size, so the zone colour
  still shows round it. When a day has more than one, the smaller circle sits on top of the bigger
  one; a circle the same size as the one under it (or too close to show) is not drawn, and a run is
  always drawn. The latest run is at the top, and the years and the last four weeks are beside the
  weeks. Point at a dot to see its figures (a day with more than one activity lists them all, drawn
  or not); *Earlier weeks* goes back as far as your first run.
* **A run.** Click a dot (or *Open* on the latest entry) to see the run. It leads with the
  distance, then how much of it was easy (Easy is everything below the top of heart rate zone 2,
  shown beside zone 3, which is useful base work too), then time, pace, heart rate and climb, and
  the heart rate chart with Easy bracketed (point at it to see the beat, the time and the zone).
  Then comes the form for your title, notes and ratings, and under *More about this run* the pace
  chart, the zones table, the laps, the other numbers and any structured workout from Garmin
  Connect, shown beside what you did, step by step (the pack for Claude carries it too). A workout
  you scheduled and never started leaves nothing in Garmin's data, so it can't be shown. Arrows at
  the top step to the run before and the run after.
* **Runs.** Every run, newest first, with a switch to show all activities (rides and walks too).
  A run that still needs notes says so.
* **Plan.** A training plan you keep beside what you ran, one week at a time. The plan is written
  by Claude (or any chat) and pasted in: *Import a plan* gives you the exact table to ask for, with
  a Copy button, and the *plan* request on the Export page ends with the same words. Paste what
  comes back, press *Preview*, and every row is shown with what would happen to it (new, changed,
  unchanged, or what is wrong with it). The table is strict, so nothing is guessed: a row with a
  problem is shown with the reason, and while any row has one nothing is saved. A paste replaces
  the weeks it covers (a session that has a run linked to it is never removed), or you can choose
  to only add and update. A week doesn't need a plan, and you can add, edit or delete one session
  by hand. The Plan page shows a week from Monday: each session with its type, distance and effort,
  with the runs you linked to it beside it as the log's dots, and the runs that were not in the
  plan on their own days. The sessions' edges use the heart rate zone colours (blue for easy and
  long, amber for structured, raspberry for a test or a race), and the dot is how the run went.
  **Nothing is linked for you**: a run's page offers the session planned for that day with a
  *Link it* button, and a list of the sessions within three days to choose another, and *Unlink*
  takes it off again. A run's page shows the planned session only when one is linked, and a run
  that is linked has its pace chart and laps up the page, with a goal for each lap (the watch
  workout's step, or the session's heart rate max). Weeks are flexible: each session has a *Move*
  control to put it on another day of the week (or another date), or to swap the two days. A rest
  day trades places with whatever is moved onto it, and a linked run stays linked. Nothing
  about the plan appears on the charts (a structured workout is already in Garmin's data). Types
  are easy, long, structured, test, race, bike and rest; strength is not in the log. The plan is
  yours like the notes and the shoes: a sync never touches it, and it is in the backups.
* **Totals.** The tiles and the weeks, months and Easy tables, with every figure behind them: the
  last weeks, months and years, and how the time split between the zones.
* **Light or dark.** The switch at the right of the menu is *Auto*, *Light* or *Dark*. Auto follows
  your device's own setting, as the app always did; Light and Dark override it, on every page and
  in the charts, and are kept for a year in a cookie on this browser (so each browser or device has
  its own choice). Choosing Auto forgets it.
* **Types.** Under *Types* you decide what you rate and note (feel, effort, back, Achilles and so
  on). Add one without touching any code.
* **Settings.** Your heart rate numbers (Garmin fills them in; anything you type is kept), and
  *About you and your training*: your goals, what base building and a training block look like for
  you, and which one you are in. That goes into the pack, so Claude knows who it is planning for.
  *Limits and fixed points* hold your own caps (a most you will run in a week, say) and what you
  have to plan around: start a line with a date (`2026-12-03`, or `2026-12-03 to 2026-12-05`) and
  it drops out of the pack once the date has passed, and a line with no date always goes in.
  All of it is stored in the database, not in a file, so it never ends up in git.
* **Shoes.** Garmin keeps gear in its own app and doesn't share it (not in its API, not in the
  activity files), so the shoes are kept here: *Settings*, then *Shoes*. Add a pair with the
  mileage it has now and the date of the last run that mileage includes. From then on its mileage
  is that figure plus the runs you do in it, so changing the shoe on a run later corrects both
  pairs. New runs are given your default shoe when they sync, and a run's page lets you pick
  another when you wore something else. Nothing is filled in backwards: runs from before the date
  have no shoe. Each pair has a distance you replace it at (650 km unless you change it), and the
  main page says when a pair is within 10% of it. A pair that has runs can be retired, not
  deleted. Each run in the pack for Claude, and in a single run export, says which shoe it was in
  and how far that pair had gone by the end of the run against the distance you replace it at (so
  a sore spot can be set beside the miles on the shoe at the time), and the pack has a *Shoes*
  section with each pair's mileage today. The dashboard data leaves shoes out, because it holds
  only totals and nothing you typed.
* **Export.** The *Export* page has three tabs, for three different jobs:

  | Tab | What you get | Size | Use it when |
  | --- | --- | --- | --- |
  | **Single run** | One run and nothing around it: the watch's numbers, your ratings and notes, laps. | A few hundred characters | Claude already knows you and your training, and you only need to hand it a run. |
  | **Training pack for Claude** | The runs you choose (the last few runs, some weeks, or everything since a date) plus what a reader with no context needs: your profile and limits, a guide to the figures, rolling totals and the last 14 days. | Around 10,000 characters even for one run | A new conversation, or when you want it to look at trends. |
  | **Dashboard data** | The weekly, monthly and yearly tables as numbers. | Depends on the tables | A spreadsheet, or the long view without individual runs. |

  Every option on the pack tab says what it adds, and a list under the pack shows how much space
  each part takes (the guide to the figures is more than half of a short pack). The options are:

  | Option | What it does |
  | --- | --- |
  | *Which runs* | The last N runs, the last N weeks, or everything since a date. Runs in the newest 12 weeks are shown in full, older ones as one line each. Other activities in the range are included so the load is complete. |
  | *Earlier history* | One line of totals per month before the runs, for the long view. No individual runs. |
  | *Request for Claude* | A ready-written request put in front of the data. `analysis` reviews your recent training and outlines the next two weeks. `plan` writes a training plan and asks for it back as a table you can paste into *Plan*: fill in its `[brackets]`. |
  | *Format* | Markdown reads best pasted into Claude. JSON is the same facts as structured data, for a script. |

  Read what you export before you share it: your titles, notes and shoe names appear exactly as
  you typed them. Garmin's own names for your runs, GPS data and ids are never included. The same
  things from the command line (`runlog export --help` explains every option):

  ```bash
  docker compose run --rm app runlog export --run
  docker compose run --rm app runlog export --run 2026-11-22
  docker compose run --rm app runlog export --last 2 --prompt analysis
  docker compose run --rm app runlog export --weeks 12 --history 12 --prompt plan
  docker compose run --rm app runlog export --weeks 12 --history all --max-chars 40000
  ```

  `--run` takes `latest` (the default), a date, or a run's id (the number in its page address); a
  run's page also has an *Export this run* link. It can't be combined with the options that only
  a pack has (`--history`, `--detail-weeks`, `--max-chars`, `--prompt`).

  *Dashboard data* on the same page takes the weekly, monthly and yearly tables out as CSV, JSON or
  Markdown.

## After you update the code

```bash
git pull
docker compose run --rm app runlog backup
docker compose build
docker compose run --rm app runlog init-db
docker compose up -d --build
```

If you are updating from a version that had no login, also run
`docker compose run --rm app runlog set-password` once, after `init-db`. Until you do, the app shows
a "Set a password first" page.

`init-db` applies any new database changes, and is safe to run when there are none. Build first:
`docker compose run` uses the image that exists, so a stale image would run the old code. Until
`init-db` has run after a database change, the app shows a "database needs updating" page. Each
`up` restarts the app, and a restart makes it sync once (unless it synced in the last half hour).

A change to `.env` only reaches the app when the container is made again: `docker compose up -d`.

## Backups

Your notes, ratings, shoes and plan are the things that can't be fetched from Garmin again, so the
app backs up the database by itself:

* **Every day at 06:30**, half an hour after the sync, while the app is running. If the computer was
  off then, it backs up as soon as the app is running again. It keeps the newest 14 in `data/backups/`
  (`RUNLOG_BACKUP_TIME` and `RUNLOG_BACKUP_KEEP` change this).
* **Whenever you like**: `docker compose run --rm app runlog backup`.
* **It checks each backup**: it must pass SQLite's integrity check and hold exactly the rows the
  database does, or it is deleted and the problem is reported.
* **Settings** says when the newest backup was made. If the newest is more than two days old, every
  page says so.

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
only you can read.

### Getting it back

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

## When the Garmin key runs out

A key lasts at most a year. The app warns you on every page for the last 14 days, from the date in
`GARMIN_KEY_EXPIRES`. When the date comes:

1. Sign in to Garmin Connect, open <https://connect.garmin.com/app/settings/personalApiToken> and
   make a new key. Read the terms Garmin shows again: they can change between keys.
2. Put the new key in `.env` as `GARMIN_PERSONAL_API_KEY`, and its expiry date in
   `GARMIN_KEY_EXPIRES`.
3. Make the container again so it sees `.env`: `docker compose up -d`.
4. Press **Sync now** on the main page (or run `docker compose run --rm app runlog sync`). It should
   say it worked. The sync reaches back to fourteen days before the last good one, so the days with
   no key are caught up.
5. Delete the old key at Garmin if Garmin still lists it. Never put a key in chat, in git, or in a
   file other than `.env`.

If a sync fails with "Garmin refused the key", the key has expired or been removed: do the same.
The wrapper keeps a 24-hour token in `data/bearer-token.json`. It is a credential too, and it is
in `data/`, which git ignores.

## Putting it on a Synology NAS

A DS423+ has an Intel (x86-64) processor, and a Mac with Apple silicon builds arm64 images by
default. An arm64 image does not run on the NAS (the container stops at once with "exec format
error"), so the image has to be made for x86-64. There are two ways, and the app is the same either
way. On DSM, Docker commands need `sudo`, and its Compose is v2.20, which is why `compose.yaml`
uses the plain form of `env_file` (so `.env` has to exist before any `docker compose` command).

**Build it on the NAS.** The simplest. Put the project folder on the NAS (outside any shared
folder, see below) and follow "Set it up" from step 1 over SSH. `docker compose build` builds for
the machine it runs on, so the image comes out right.

**Build it on the Mac and copy it over.** The NAS then needs only `compose.yaml` and `.env`, not
the source. On the Mac:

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

### Updating a NAS you build on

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
older commit, but a migration can't: restore the backup instead (see Backups).

## Keeping your data private

The password stops other people at the web page, not at the files, so who can read the files
matters. `.env` holds your Garmin key, and `data/` holds your runs, notes, health background, GPS
tracks and the password's hash (and so does the second backup folder, if you set one).

* Make both readable by you alone: `chmod 600 .env` and `chmod -R go-rwx data` (the setup steps
  above do it for a new install). A folder the app makes itself is already private. One that
  exists is never changed by the app.
* On a NAS, keep the project folder out of any shared folder that other accounts, SMB, a sync
  service (Drive, Photos) or a cloud backup can see, unless that backup is encrypted. Put the
  second backup folder under the same rule.
* The container is locked down too: an ordinary user, no Linux capabilities, no way to gain
  privileges, and every file read-only except `data/`, the second backup folder and a small
  `/tmp` (see `compose.yaml`). Code that writes anywhere else fails with "Read-only file
  system".
* Anyone who can run Docker commands on the machine can read the key from the container's
  environment (`docker inspect`). Keep that to yourself too.

## Using it from your phone or another computer (Tailscale)

The app asks for its password on every page, and it answers only to the machine that runs Docker
(`127.0.0.1:8000`): the port mapping must stay that way. To use it from other devices, put the
machine on a [Tailscale](https://tailscale.com) network and let Tailscale publish the app to your
own devices. Traffic is encrypted, only devices signed in to your tailnet (and allowed by its access
rules) can connect, and nothing is opened on your local network or the internet. Tailscale is the
first layer and the password the second: a device that is on your tailnet still sees only a login
form.

1. Install Tailscale on the machine that runs Docker. On a Synology NAS, install the package from
   [pkgs.tailscale.com](https://pkgs.tailscale.com), not the older one in Package Center.
2. In the Tailscale admin console, turn on MagicDNS and HTTPS certificates.
3. On that machine, publish the app to the tailnet. `tailscale serve status` then shows its address,
   like `https://nas.your-tailnet.ts.net`:

   ```bash
   tailscale serve --bg --https=443 http://127.0.0.1:8000
   ```

4. Tell the app that address, in `.env`, then make the container again:

   ```bash
   RUNLOG_TRUSTED_ORIGINS=https://nas.your-tailnet.ts.net
   ```

   ```bash
   docker compose up -d
   ```

Two things need this. The **Copy to clipboard** button on the Export page only works over https (or
on localhost), so plain `http://nas:8000` would leave you copying by hand. And a proxy that adds
https means the address in your browser is not the one the app sees, so without
`RUNLOG_TRUSTED_ORIGINS` it refuses every save as coming from another site. That setting trusts
exactly the addresses you list, and nothing else.

To stop publishing it, run `tailscale serve reset`.

## All the settings

Set these in `.env`. All are optional except the key.

| Name | What it does | Default |
|---|---|---|
| `GARMIN_PERSONAL_API_KEY` | Your Garmin key. Without it nothing is fetched | none |
| `GARMIN_KEY_EXPIRES` | The day the key expires, for the warning | none |
| `TZ` | Your time zone, so the times and dates are yours | UTC |
| `RUNLOG_SYNC_TIME` | When the app syncs by itself each day. `off` for never | `06:00` |
| `RUNLOG_BACKUP_TIME` | When the app backs up each day. `off` for never | `06:30` |
| `RUNLOG_BACKUP_KEEP` | How many backups to keep in each folder, 1 to 365 | `14` |
| `RUNLOG_BACKUP_COPY_HOST_DIR` | Docker: the second backup folder (see Backups) | none |
| `RUNLOG_BACKUP_COPY_DIR` | Without Docker: the same, as a path on this machine | none |
| `RUNLOG_GARMIN_THROTTLE_SECONDS` | The pause between requests to Garmin, 0 to 60 | `1` |
| `RUNLOG_ALLOWED_HOSTS` | The host names the app answers to | `localhost,127.0.0.1` |
| `RUNLOG_TRUSTED_ORIGINS` | Addresses a proxy such as `tailscale serve` shows the app under, like `https://nas.your-tailnet.ts.net`. Their host names are allowed too | none |
| `RUNLOG_UID`, `RUNLOG_GID` | Docker on Linux or a NAS: the user and group that own `data/` (`id -u`, `id -g`) | `1000` |
| `RUNLOG_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING` or `ERROR` | `INFO` |

## All the commands

Run them as `docker compose run --rm app runlog <command>`.

| Command | What it does |
|---|---|
| `init-db` | Create the database, or apply new changes to it. Safe to repeat |
| `sync` | Bring in recent runs: what the daily sync and the Sync now button do |
| `backfill` | Bring in all your history. `--dry-run` only says what it would do |
| `reconcile` | Compare the saved history with Garmin's, year by year |
| `fetch`, `parse` | The two halves of a sync, on their own |
| `backup` | Back up now, to `data/backups/` and the second folder |
| `restore --from PLACE` | Fill an empty data folder from a backup |
| `set-password` | Set or change the password that guards the app. Logs every browser out. `--stdin` reads it from a line of input, for scripts |
| `export` | Text for Claude: `--run` is one run on its own, otherwise a pack (`--last N`, `--weeks N`, `--since DATE`, `--history`, `--prompt`, `--max-chars`). `--format json` for either |
| `export-data` | The dashboard tables as CSV, JSON or Markdown |
| `serve` | Run the app (what the container does) |

`runlog <command> --help` lists the options.

## If something is wrong

* **Nothing loads at 127.0.0.1:8000.** Is Docker running? `docker compose ps` should say healthy.
  The app only syncs and backs up while it is running, and catches up when it starts again.
* **"The data folder is not writable."** The app runs as user 1000 unless you say otherwise, and
  on Linux or a NAS `data/` is usually owned by someone else. Put that owner's ids in `.env`
  (`RUNLOG_UID=` from `id -u`, `RUNLOG_GID=` from `id -g`, run as the owner), then
  `docker compose up -d`. If you use a second backup folder, it needs the same owner. Don't
  `chmod 777` the folder: your health data would then be readable by everyone on the machine.
* **"The database needs updating."** Run `docker compose run --rm app runlog init-db`. Back up first
  if you are not sure.
* **"Set a password first."** No password has been set yet. Run
  `docker compose run --rm app runlog set-password`, then reload the page. The page can't set it
  for you: a form that works before there is a password would let whoever got there first claim the
  app.
* **I forgot the password.** Run `docker compose run --rm app runlog set-password` again. It needs
  shell access to the machine, which is the same access that already reaches your data.
* **"Too many wrong passwords."** Five wrong passwords in a minute pause logins for a minute, for
  everyone, because behind Tailscale every request seems to come from the same address. Wait a
  minute. Pressing Log out only forgets the login in that browser: a copied login cookie works
  until it runs out (30 days) or you set a new password.
* **"The last sync failed."** The notice says why. A refused key means a new key (above). Anything
  else is tried again by itself half an hour later, up to four times.
* **A different port.** The app is only published on `127.0.0.1:8000`. Never change that to
  `8000:8000`: it would show your health data to everything on the network. To use it from other
  devices, see Tailscale above.
* **Saving does nothing, or says "Refused: this request did not come from this app."** You are
  reaching the app through a proxy. List the address your browser shows in
  `RUNLOG_TRUSTED_ORIGINS` (see Tailscale above).
* **The first backfill is slow.** It is polite on purpose. Leave it running, or stop it and run it
  again later: what was saved is kept.

## Working on the code

```bash
uv sync                      # installs Python 3.12 and everything, in .venv
uv run pytest                # the tests, which take about 20 seconds
uv run ruff check . && uv run ruff format --check .
uv run --env-file .env runlog export --last 2      # any command, outside Docker
```

Tests use made-up data and a temporary folder, never your real `data/`. The code is in `src/runlog/`:
`sync/` talks to Garmin and fills the database, `export/` builds the pack, `web/` is the app, and
`db/migrations/` holds the database changes in order. Golden files for the pack are in
`tests/golden/`: if you change its wording on purpose, `UPDATE_GOLDEN=1 uv run pytest
tests/test_golden.py` rewrites them, and `git diff` shows what changed.

GitHub Actions runs those same checks from a clean checkout on every push to `main` and every pull
request ([`.github/workflows/tests.yml`](.github/workflows/tests.yml)). It needs no secrets, and
you can start it by hand from the Actions tab to test any branch. `uv sync --locked` makes it fail
if `uv.lock` is out of date, so run `uv lock` after changing the dependencies in `pyproject.toml`.

Garmin's own libraries are used as dependencies and never copied: the official Personal API wrapper
and Garmin's FIT SDK (which has its own licence). This repository's licence is in [LICENSE](LICENSE).
