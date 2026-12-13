# Using it from your phone or another computer (Tailscale)

[← runlog](../README.md)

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

Never change the port mapping to `8000:8000` to reach the app another way: it would show your health
data to everything on the network. See also [Keeping your data private](security.md) and
[If something is wrong](troubleshooting.md).
