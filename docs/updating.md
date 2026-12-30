# After you update the code

[← runlog](../README.md)

```bash
git pull
docker compose run --rm backup run
docker compose build
docker compose run --rm app runlog init-db
docker compose up -d --build
```

If your app used to make backups itself,
[change `.env` first](backups.md#coming-from-the-apps-own-backups): a setting changed its name.

If you are updating from a version that had no login, also run
`docker compose run --rm app runlog set-password` once, after `init-db`. Until you do, the app shows
a "Set a password first" page.

`init-db` applies any new database changes, and is safe to run when there are none. Build first:
`docker compose run` uses the image that exists, so a stale image would run the old code. Until
`init-db` has run after a database change, the app shows a "database needs updating" page. Each
`up` restarts the app, and a restart makes it sync once (unless it synced in the last half hour).

A change to `.env` only reaches the app when the container is made again: `docker compose up -d`.

On a Synology NAS that you build on, one command does all of this from your computer: see
[Updating a NAS you build on](synology-nas.md#updating-a-nas-you-build-on). The backup in the list
above (the backup service's `run`, the same as its daily one) is what lets you go back if a database
change goes wrong: see [Backups](backups.md). If it fails, stop there and fix it: `build` and
`init-db` are the steps that change things.
