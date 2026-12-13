# Export

[← runlog](../README.md)

The *Export* page has three tabs, for three different jobs:

| Tab | What you get | Size | Use it when |
| --- | --- | --- | --- |
| **Single run** | One run and nothing around it: the watch's numbers, your ratings and notes, laps. | A few hundred characters | Claude already knows you and your training, and you only need to hand it a run. |
| **Training pack for Claude** | The runs you choose (the last few runs, some weeks, or everything since a date) plus what a reader with no context needs: your profile and limits, a guide to the figures, rolling totals and the last 14 days. | Around 10,000 characters even for one run | A new conversation, or when you want it to look at trends. |
| **Dashboard data** | The weekly, monthly and yearly tables as numbers. | Depends on the tables | A spreadsheet, or the long view without individual runs. |

Claude is not part of the app: you copy what you export and paste it into a chat yourself.

## The training pack

Every option on the pack tab says what it adds, and a list under the pack shows how much space each
part takes (the guide to the figures is more than half of a short pack). The options are:

| Option | What it does |
| --- | --- |
| *Which runs* | The last N runs, the last N weeks, or everything since a date. Runs in the newest 12 weeks are shown in full, older ones as one line each. Other activities in the range are included so the load is complete. |
| *Earlier history* | One line of totals per month before the runs, for the long view. No individual runs. |
| *Request for Claude* | A ready-written request put in front of the data. `analysis` reviews your recent training and outlines the next two weeks. `plan` writes a training plan and asks for it back as a table you can paste into *Plan* (see [The training plan](plan.md)): fill in its `[brackets]`. |
| *Format* | Markdown reads best pasted into Claude. JSON is the same facts as structured data, for a script. |

What goes into the pack about you comes from *Settings*: see [Using it](using-it.md#settings).

## Dashboard data

*Dashboard data* on the same page takes the weekly, monthly and yearly tables out as CSV, JSON or
Markdown.

## Read what you export before you share it

Your titles, notes and shoe names appear exactly as you typed them. Garmin's own names for your
runs, GPS data and ids are never included.

## From the command line

The same things from the command line (`runlog export --help` explains every option):

```bash
docker compose run --rm app runlog export --run
docker compose run --rm app runlog export --run 2026-11-22
docker compose run --rm app runlog export --last 2 --prompt analysis
docker compose run --rm app runlog export --weeks 12 --history 12 --prompt plan
docker compose run --rm app runlog export --weeks 12 --history all --max-chars 40000
```

`--run` takes `latest` (the default), a date, or a run's id (the number in its page address); a
run's page also has an *Export this run* link. It can't be combined with the options that only a
pack has (`--history`, `--detail-weeks`, `--max-chars`, `--prompt`).

All the commands are listed in [Settings and commands](reference.md#all-the-commands).
