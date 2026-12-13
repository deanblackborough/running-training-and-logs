# If something is wrong

[← runlog](../README.md)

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
* **"The last sync failed."** The notice says why. A refused key means a new key (see
  [When the Garmin key runs out](garmin-key.md)). Anything else is tried again by itself half an
  hour later, up to four times.
* **A different port.** The app is only published on `127.0.0.1:8000`. Never change that to
  `8000:8000`: it would show your health data to everything on the network. To use it from other
  devices, see [Tailscale](tailscale.md).
* **Saving does nothing, or says "Refused: this request did not come from this app."** You are
  reaching the app through a proxy. List the address your browser shows in
  `RUNLOG_TRUSTED_ORIGINS` (see [Tailscale](tailscale.md)).
* **The first backfill is slow.** It is polite on purpose. Leave it running, or stop it and run it
  again later: what was saved is kept.
