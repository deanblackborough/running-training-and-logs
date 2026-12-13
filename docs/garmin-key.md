# When the Garmin key runs out

[← runlog](../README.md)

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

Making the first key is step 2 of [Getting started](getting-started.md#2-make-a-garmin-key).
