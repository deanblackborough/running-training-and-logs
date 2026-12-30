# Keeping your data private

[← runlog](../README.md)

The password stops other people at the web page, not at the files, so who can read the files
matters. `.env` holds your Garmin key, and `data/` holds your runs, notes, health background, GPS
tracks and the password's hash (and so does the backup folder).

* Make both readable by you alone: `chmod 600 .env` and `chmod -R go-rwx data` (the
  [setup steps](getting-started.md#set-it-up) do it for a new install). A folder the app makes
  itself is already private. One that exists is never changed by the app.
* On a NAS, keep the project folder out of any shared folder that other accounts, SMB, a sync
  service (Drive, Photos) or a cloud backup can see, unless that backup is encrypted. Put the
  backup folder under the same rule.
* The containers are locked down too: an ordinary user, no Linux capabilities, no way to gain
  privileges, and a read-only file system. The app can write only to `data/` and a small `/tmp`
  (see [`compose.yaml`](../compose.yaml)). Code that writes anywhere else fails with "Read-only
  file system".
* Anyone who can run Docker commands on the machine can read the key from the container's
  environment (`docker inspect`). Keep that to yourself too.

To use the app from other devices without opening anything on your network, see
[Tailscale](tailscale.md).
