# Using it

[← runlog](../README.md)

What each page does. The menu is *Log*, *Plan*, *Runs*, *Totals*, *Export*, *Types* and
*Settings*, with the light or dark switch beside it.

## The log

The main page is a diary: each row is a week, each run a dot (its size is the distance, its colour
the heart rate zone of the run's average: blue for easy, green for zone 3, amber for zone 4 and up),
with the week's total and how its time split between Easy, zone 3 and zones 4 and up. A dashed ring
marks a run you haven't given a feel or effort yet, and a box marks today. Anything that isn't a
run (a walk, a ride, a gym session) is a small grey circle. On a day with a run it is a core inside
the run's dot, about half its size, so the zone colour still shows round it. When a day has more
than one, the smaller circle sits on top of the bigger one; a circle the same size as the one under
it (or too close to show) is not drawn, and a run is always drawn. The latest run is at the top, and
the years and the last four weeks are beside the weeks. Point at a dot to see its figures (a day
with more than one activity lists them all, drawn or not); *Earlier weeks* goes back as far as your
first run.

## A run

Click a dot (or *Open* on the latest entry) to see the run. It leads with the distance, then how
much of it was easy (Easy is everything below the top of heart rate zone 2, shown beside zone 3,
which is useful base work too), then time, pace, heart rate and climb, and the heart rate chart
with Easy bracketed (point at it to see the beat, the time and the zone). Then comes the form for
your title, notes and ratings, and under *More about this run* the pace chart, the zones table, the
laps, the other numbers and any structured workout from Garmin Connect, shown beside what you did,
step by step (the pack for Claude carries it too). A workout you scheduled and never started leaves
nothing in Garmin's data, so it can't be shown. Arrows at the top step to the run before and the
run after.

## Runs

Every run, newest first, with a switch to show all activities (rides and walks too). A run that
still needs notes says so.

## Plan

A training plan you keep beside what you ran, one week at a time, written by Claude (or any chat)
and pasted in. It has its own page: [The training plan](plan.md).

## Totals

The tiles and the weeks, months and Easy tables, with every figure behind them: the last weeks,
months and years, and how the time split between the zones.

## Light or dark

The switch at the right of the menu is *Auto*, *Light* or *Dark*. Auto follows your device's own
setting, as the app always did; Light and Dark override it, on every page and in the charts, and
are kept for a year in a cookie on this browser (so each browser or device has its own choice).
Choosing Auto forgets it.

## Types

Under *Types* you decide what you rate and note (feel, effort, back, Achilles and so on). Add one
without touching any code.

## Settings

Your heart rate numbers (Garmin fills them in; anything you type is kept), and *About you and your
training*: your goals, what base building and a training block look like for you, and which one you
are in. That goes into the pack, so Claude knows who it is planning for (see [Export](export.md)).
*Limits and fixed points* hold your own caps (a most you will run in a week, say) and what you have
to plan around: start a line with a date (`2026-12-03`, or `2026-12-03 to 2026-12-05`) and it drops
out of the pack once the date has passed, and a line with no date always goes in. All of it is
stored in the database, not in a file, so it never ends up in git.

## Shoes

Garmin keeps gear in its own app and doesn't share it (not in its API, not in the activity files),
so the shoes are kept here: *Settings*, then *Shoes*. Add a pair with the mileage it has now and the
date of the last run that mileage includes. From then on its mileage is that figure plus the runs
you do in it, so changing the shoe on a run later corrects both pairs. New runs are given your
default shoe when they sync, and a run's page lets you pick another when you wore something else.
Nothing is filled in backwards: runs from before the date have no shoe. Each pair has a distance
you replace it at (650 km unless you change it), and the main page says when a pair is within 10% of
it. A pair that has runs can be retired, not deleted. Each run in the pack for Claude, and in a
single run export, says which shoe it was in and how far that pair had gone by the end of the run
against the distance you replace it at (so a sore spot can be set beside the miles on the shoe at
the time), and the pack has a *Shoes* section with each pair's mileage today. The dashboard data
leaves shoes out, because it holds only totals and nothing you typed.

## Export

The *Export* page has three tabs: a single run, a training pack for Claude, and the dashboard
tables. They have their own page: [Export](export.md).
