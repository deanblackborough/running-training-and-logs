# runlog

A personal running log. It pulls your runs from Garmin, lets you add your own notes and ratings to
each one, keeps all of it in a database that is yours, and gives you a pack to paste into Claude to
get an analysis or a training plan. Claude is not part of the app: you paste the pack in yourself.

Everything runs on hardware you own, in Docker (your computer, or a NAS), and nothing leaves it
unless you copy it out. One password guards every page, and the app answers only on `127.0.0.1` of
the machine that runs Docker. To reach it from your other devices, put that machine on a
[Tailscale](https://tailscale.com) network ([how](docs/tailscale.md)). Your health data and notes are
in `data/`, and your Garmin key is in `.env`. Git ignores both. Never commit either.

This is an independent personal project. It is not affiliated with, endorsed by or supported by
Garmin, and Garmin is a trademark of Garmin Ltd. or its subsidiaries. Each person uses their own
Garmin Personal API key, for their own data, under the terms Garmin shows when the key is made.

## What it looks like

<table>
  <tr>
    <td align="center" valign="top" width="50%">
      <img src="docs/images/dashboard.png" alt="The training log on a phone: the latest run at the top, then one row per week with a coloured dot for each run" width="360"><br>
      <sub><b>Training log</b></sub>
    </td>
    <td align="center" valign="top" width="50%">
      <img src="docs/images/planning.png" alt="The Plan page in dark mode: one week of planned sessions, each with its type, distance and heart rate limit" width="360"><br>
      <sub><b>Plan</b></sub>
    </td>
  </tr>
</table>

## What it does

* **A training log.** A diary with a week to a row and a dot for each run: its size is the
  distance, its colour the heart rate zone. [More](docs/using-it.md#the-log).
* **A page for each run.** The figures, heart rate and pace charts, laps, and your own title, notes
  and ratings. [More](docs/using-it.md#a-run).
* **A training plan** kept beside what you ran, written by Claude (or any chat) and pasted in, with
  your runs linked to its sessions. [More](docs/plan.md).
* **Totals** by week, month and year, and how your time split between easy and hard.
  [More](docs/using-it.md#totals).
* **Shoes**, with the mileage of each pair and a warning as one nears its replacement distance.
  [More](docs/using-it.md#shoes).
* **Export for Claude.** One run, a training pack for a new conversation, or the dashboard tables.
  [More](docs/export.md).
* **Backups** every day, checked, and made by a separate small program so they carry on while the
  app is down. [More](docs/backups.md).

## Documentation

**Set up and run it**

* [Getting started](docs/getting-started.md): install, make a Garmin key, set a password, bring in
  your history.
* [Updating](docs/updating.md): what to run after you pull new code.
* [When the Garmin key runs out](docs/garmin-key.md): a key lasts at most a year.
* [Backups](docs/backups.md): the daily backup, where it goes, and getting it back.
* [Putting it on a Synology NAS](docs/synology-nas.md): building for x86-64 and the one-command
  deploy.
* [Tailscale](docs/tailscale.md): use it from your phone or another computer.
* [Keeping your data private](docs/security.md): file permissions and what is locked down.

**Using it**

* [Using it](docs/using-it.md): what each page does.
* [The training plan](docs/plan.md): importing, linking runs and moving sessions.
* [Export](docs/export.md): the training pack, a single run and the dashboard data.

**Reference**

* [Settings and commands](docs/reference.md): every `.env` setting and every `runlog` command.
* [If something is wrong](docs/troubleshooting.md)
* [Working on the code](docs/development.md): tests, layout and CI.

## Licence

See [LICENSE](LICENSE).
