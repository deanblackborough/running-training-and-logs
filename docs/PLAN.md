# Running Training & Logs: Project Plan

Status: draft v5, 2026-11-22 (M5b added). Living document: tick boxes as work completes, update the decisions in section 3 when they change, and add a line to the decision log (section 9).

## 1. Goal

A personal system that pulls running data from Garmin, lets each run be enriched with things Garmin doesn't know (for example how the back or Achilles felt, how the run felt overall, a custom name, and any other type added later), and keeps everything in its own database. A data pack exported from that database is pasted into Claude, so Claude has much richer data for analysing training and building plans around races.

Success looks like:
- One command produces a Claude-ready pack of recent training, including all the enrichment data.
- New runs appear in the database within a day without any manual step.
- Enrichment is never lost or overwritten by a sync.

Context: the watch is a Garmin Forerunner 965, and there are about 3 to 4 years of history at no more than 3 to 4 runs a week (roughly 300 to 700 runs). Enrichment is for new runs only; older runs are history.

## 2. Scope

| Phase | What | Importance |
|---|---|---|
| 0 | Spikes: confirm the Garmin route works for this account | Required first (gate) |
| 1A | Walking skeleton: recent runs, enrich, export | Core |
| 1B | Full history, automation, polish | Core |
| 2 | Weekly quality workout onto the Garmin calendar and watch | Optional, can live without |
| Later | Charts, plan-vs-actual and similar | Ideas only |

Out of scope:
- Claude running inside the app. Exports are pasted into Claude by hand.
- Multiple users or hosting. Garmin's Personal API is single-user by design, and the app runs locally in Docker for now.
- Planning easy runs or long runs. Those are done by feel; only about one structured workout a week needs planning.
- Tracking shoes or gear. Garmin's gear UI already does that.
- Storing races or goals in the database. They are given to Claude in the prompt for now.
- Writing anything back to Garmin in Phase 1.

## 3. Decisions so far

| # | Decision | Why |
|---|---|---|
| D1 | The owner's own database is the system of record. Garmin is a source and, in Phase 2, optionally a destination. | Full ownership of history and enrichment; no dependence on Garmin's changing rules. |
| D2 | Read from Garmin's Personal API (self-serve key, pull-only). | Official, no approval, no public webhook needed, built for own-data projects. |
| D3 | Backfill history from the Personal API first. If it doesn't reach the first run, seed the gap from Garmin's account export. Use the Personal API for incremental syncs either way. | Personal API history depth is unpublished (Phase 0 tests it), and the business tier has no history. |
| D4 | Keep the raw FIT zips byte for byte and the JSON as decoded from the API (the wrapper returns parsed JSON, so it is re-saved rather than byte-identical); derive tables from them. | Garmin's access rules are shifting, and API-delivered FIT files reportedly drop some fields. |
| D5 | Enrichment lives in separate tables that sync never touches. | A re-sync must never overwrite notes. |
| D6 | intervals.icu stays out of the data path. | Garmin's October 2026 terms reportedly restrict third parties from passing Garmin data on. |
| D7 | Phase 2 is optional and low-volume: intervals.icu or Garmin's own workout editor. | Only about one structured workout a week is needed. |
| D8 | Enrichment is type-driven: many rows per activity, one per enrichment type, and the types are user-defined data. | New kinds of notes (back, Achilles, anything else) can be added without schema changes. |
| D9 | Shoes and gear stay in Garmin and are not modelled. | Garmin's gear UI is enough, and shoe history isn't needed years later. |
| D10 | Races and goals are not stored for now. | They are given to Claude in the prompt; revisit if that becomes tedious. |
| D11 | Python, run locally in Docker Compose with `./data` bind-mounted. | Python suits Garmin's own tooling and is wanted for learning; Docker keeps setup repeatable. No hosting is needed initially. |
| D12 | Enrichment is for new runs only; backfilled history is read-only context. | Avoids hundreds of retrospective entries. The "needs enrichment" badge only applies from `enrichment_start_date`, and the export tells Claude that older runs have no enrichment. |
| D13 | Exports are Markdown by default with a JSON option, both rendered from one structured object. | Markdown reads well when pasted into Claude; JSON is there for structured use. |
| D14 | The repo is private for now but built as if it could go public. | Visibility will be revisited in about a year, depending on how Garmin's API changes. Nothing sensitive may ever be committed, because git history is permanent. |
| D15 | All Garmin activity types are stored, each with an `is_run` flag. Only runs get the "needs enrichment" badge; other types appear in the export as cross-training. | Cross-training affects load and Claude should see it, but it doesn't need enriching. |
| D16 | Sync never deletes. An activity Garmin stops returning is flagged `missing_from_garmin_at` and kept, with its enrichment. | D1: the database is the system of record, so a deletion or merge in Garmin must not destroy enrichment. |
| D17 | Use Garmin's official Python wrapper (`garmin-connect-personal-api-python`, Apache-2.0, Python 3.12+) for all Personal API access, from Phase 0 onwards, behind a small adapter of our own. | Garmin maintains it against its own API. It does the token exchange and caching and has a method for every endpoint in the plan, so there is less to write and test. The adapter keeps it swappable (fallbacks: the wrapper's `get()` for endpoints it lacks, raw HTTP, or the unofficial library). |
| D18 | An export is chosen one of three ways: the last N runs (`--last N`, so `--last 1` is just the latest run), the last N weeks (`--weeks N`, as now), or everything from a date (`--since YYYY-MM-DD`). The Export page offers the same three. | Day to day the runner exports a couple of runs, not eight weeks. For the last N runs, cross-training between the oldest of those runs and today is still listed, so the load is complete. |
| D19 | Weeks run Monday to Sunday and months are calendar months, both by local date. One shared function produces weekly and monthly totals for the pack and for the main page, so the two can never disagree. A week cut short by the window's start, or still in progress, is labelled as such, never padded or pro-rated. | Training is planned in Monday to Sunday weeks; one function means one answer. |
| D20 | Time in heart rate zones and the run, walk and stand split are stored as columns, read from files `fetch` already saves (the list entry's `hrTimeInZone_1` to `_5`, and the detail JSON's `splitSummaries`). No new Garmin calls. A value Garmin did not give is NULL, never 0. Zone times are as Garmin recorded them on the day, so changing the zones later does not rewrite old runs. | Both are already downloaded; `parse` fills existing runs. Zones that move with the runner's fitness would make old and new runs incomparable if they were recalculated. |
| D21 | The main page (`/`) is the dashboard: weekly and monthly totals above the run list, and the list shows runs only unless "all activities" is chosen. Totals count runs; cross-training time appears beside them as a separate figure. | The app's job is running; other activities are context. |

## 4. Architecture

```
Garmin Personal API (pull) ──┐
Garmin export (if needed) ───┴─► raw store: FIT zips + JSON, never edited
                                    └─► SQLite database
                                          activities · laps · daily wellness
                                          enrichments by type (never overwritten by sync)
                                          profile · (Phase 2) planned sessions

database ─► export pack (Markdown / JSON) ─► pasted into Claude ─► analysis and plans
(Phase 2) weekly workout text ─► intervals.icu ─► Garmin Connect ─► watch
```

### Stack (confirmed: Python, run locally in Docker)

- Python 3.12+ managed with uv. Garmin's official Personal API wrapper (D17) and its FIT SDK (`garmin-fit-sdk`) are both Python. The code is deliberately plain and readable, since Python is new territory: plain functions, type hints, the standard `sqlite3` module with hand-written SQL (no ORM), and numbered `.sql` migration files.
- SQLite: one file at `data/runlog.db`, raw files under `data/raw/`. At roughly 300 to 700 runs (an estimate) the whole archive, FIT files included, should stay well under a gigabyte, so no performance work is needed.
- CLI: `runlog init-db | fetch | parse | import-export | backfill | sync | serve | export`.
- Web UI: FastAPI + Jinja2 + HTMX. Server-rendered, no JavaScript build step, with a mobile-friendly layout for later phone use. It has state-changing endpoints and no login, so it checks the Host header (localhost only) and the Origin header on every POST, which stops a web page open in another browser tab from driving it (CSRF and DNS rebinding).
- Docker: one image run with Docker Compose. `./data` is bind-mounted so the database and raw files live on the host and survive rebuilds. The app listens on `0.0.0.0` inside the container, but Compose publishes it as `127.0.0.1:8000:8000` so only this Mac can reach it.
- Tests: pytest, with synthetic fixtures only: hand-written or scrubbed API JSON, and a small FIT file generated with the FIT SDK's encoder (or one stripped of GPS and device serials). Real FIT files and raw API payloads are never committed (D14). Run with uv locally or inside the container.
- Scheduling: a scheduler inside the container (APScheduler or a small loop) plus a "Sync now" button. Each sync catches up from the last successful sync, so a sleeping Mac or a stopped container self-heals.
- Secrets: the Personal API key goes in a gitignored `.env` that Compose loads with `env_file`. It is never baked into the image or committed, and `.dockerignore` excludes `.env` and `data/`. The wrapper reads the key from the `GARMIN_PERSONAL_API_KEY` environment variable, so that is the variable name in `.env`. Its bearer-token cache is a plain-text credential too: point it at `data/` (not its default `~/.config/garmin/`) so it lives with the other gitignored files.
- SQLite caveat: avoid WAL mode on a bind mount, since it can misbehave on Docker for Mac. Use the default journal mode and test early; fall back to a named volume if problems appear.

### Proposed repo layout

```
running-training-and-logs/
├── docs/PLAN.md
├── pyproject.toml
├── Dockerfile
├── compose.yaml
├── .env.example           # variable names only; the real .env is gitignored
├── .dockerignore
├── src/runlog/
│   ├── cli.py
│   ├── config.py          # settings from environment variables
│   ├── db/                # connection helper and migrations/*.sql
│   ├── garmin/            # personal_api.py (our adapter over the wrapper), export_import.py, fit.py
│   ├── sync/              # backfill.py, incremental.py
│   ├── web/               # FastAPI app, templates, static
│   └── export/            # pack builder and templates
├── prompts/               # prompt templates for Claude
├── tests/
└── data/                  # gitignored and bind-mounted: runlog.db, raw/
```

### Data model (sketch; trim as needed)

- `activities`: garmin_activity_id (PK), start_time_utc, local_date, type, is_run, garmin_name, distance_m, duration_s, elapsed_s, avg_hr, max_hr, avg_cadence, elev_gain_m, aerobic and anaerobic training effect and training load, watch_feel and watch_rpe (the watch's self evaluation answers, kept only as suggestions), zone1_s to zone5_s (seconds in each heart rate zone, M5b), run_s, walk_s and stand_s plus run_distance_m and walk_distance_m (Garmin's run, walk and stand split, M5b; NULL when Garmin gave none, never 0), source (api or export), first_seen_at, last_synced_at, missing_from_garmin_at. There are no `raw_json` or `fit_path` columns: the raw files live under `data/raw/` and are found from the activity id (D4), which also keeps the owner's name and coordinates out of the database.
- `laps`: id, activity_id, lap_index, distance_m, duration_s, avg_hr, max_hr, avg_cadence, elev_gain_m, is_partial (a tiny trailing lap).
- `wellness_daily`: date (PK), resting_hr, hrv_last_night, hrv_weekly_avg, hrv_status, sleep_duration_s, sleep_score, body_battery_high, body_battery_low, stress_avg, vo2max, steps, last_synced_at. No `raw_json`: raw files live under `data/raw/wellness/`.
- `enrichment_types` (user-defined data; add as many as wanted): id (PK), key (unique, for example `feel`, `back`, `achilles`), label, value_kind (`scale`, `number`, `text` or `bool`), scale_min, scale_max, scale_hint (for example "0 = no pain, 10 = unable to run"), show_by_default (appears in every run's form), sort_order, active, created_at. Retire a type by setting `active` to false rather than deleting it, and don't change a scale once it has data (add a new type instead).
- `enrichments` (many rows per activity, one per type, never written by sync): id (PK), activity_id, type_id, value_num, value_text, note, created_at, updated_at, with UNIQUE (activity_id, type_id). A scale value goes in `value_num` with an optional free-text `note` (for example "from km 5"); a text type such as `title` or `notes` uses `value_text`. The app validates each value against its type.
- Seed types: `title` (text; shown in place of the Garmin name in the app), `notes` (text), `feel` (scale 1-5, 5 = great), `rpe` (scale 1-10), `back` (scale 0-10, 0 = no pain), `achilles` (scale 0-10, 0 = no pain). New types are added from a "manage types" page with no schema change.
- `profile`: key/value for max HR, LTHR, zones, goal paces, with source and updated_at.
- `sync_runs`: id, kind, started_at, finished_at, status, activities_seen, activities_new, wellness_days, error.
- Phase 2: `planned_sessions`: id, date, title, workout_text, status, external_id (intervals.icu event), matched_activity_id.

## 5. Phases and milestones

Task owners: `[human]` needs the owner's Garmin login or a personal decision; `[claude]` can be done in a Claude Code session. Sizes are rough guesses: S is about half a day, M is 1 to 2 days of focused work. Each milestone is sized to fit one working session, for example "work on M2 from docs/PLAN.md".

### Phase 0: Spikes (gate, about 1 to 2 evenings)

Goal: prove the Garmin route works for this account before building anything.

- [ ] `[claude]` Before any real data is fetched: add and commit `.gitignore` (`data/`, `.env`, `*.db`) and `.dockerignore`. Spike output goes in `data/spike/` only. M1 builds on these files.
- [ ] `[human]` Request Garmin's account data export (Garmin account, data management, Export Your Data). It runs in the background and can take days. Optional now: Phase 0 (2026-11-21) showed the API reaches the account's first activity, so the export isn't needed for seeding history and M6's importer is skipped. It remains an independent backup of the originals and may hold things the API doesn't expose (devices, training plans, older wellness). Per a third-party guide, the request page is https://www.garmin.com/en-US/account/datamanagement/ (Export Your Data, then Request Data Export); delivery is usually 24 to 48 hours and can take up to 30 days, and the emailed download link expires. Skipped for now: on 2026-11-21 the owner decided to ignore the export. Revisit it if the API's FIT files turn out to be missing fields compared with an original, or if Garmin's rules change.
- [x] `[human]` Create a Personal API key at https://connect.garmin.com/app/settings/personalApiToken (1-year expiry). Read the Terms and Conditions shown during creation (Garmin shows them only once, so save a copy outside the repo) and note anything about retention, deletion, sharing, or use with AI tools. Store the key in the gitignored `.env` as `GARMIN_PERSONAL_API_KEY=<key>` (the name the wrapper reads) and never paste it into chat.
- [ ] `[claude]` Write a throwaway single-file script built on the official wrapper (D17; run with `uv run --env-file .env`, with its dependencies declared inside the file so no project is needed yet): exchange the key for a token, list 5 recent activities, fetch one activity's detail, download its file ZIP. Record the API host, response shapes, available fields (name, distance, duration, HR, cadence, elevation, training effect, laps), paging, date-filter behaviour and rate-limit behaviour. Also list the activity type keys returned and which of them are runs (D15). Raw responses go in `data/spike/` only; anything copied into `docs/` must be scrubbed of coordinates, user IDs, device serials and names. The script exists as `spikes/garmin_probe.py` (usage in its header). It was tested offline against synthetic data on 2026-11-21, then run against the real API for `check`, `types` and `history`, which all worked (the types response is a list of `{"key": ...}` objects, 155 of them, which the script now handles). The other commands (`recent`, `detail`, `download`, `fit`, `wellness` and `wellness-limits`) have since run too; their results are in the items below. The self-evaluation check is the one still open.
- [x] `[claude]` Test history depth: request the earliest activities by date window and note where it stops. If it reaches the first run (3 to 4 years back), the export importer in M6 can be skipped. Result (2026-11-21): paging with `start` and `limit=100` returned the whole list back to the account's first activity (870 activities of all types in 10 requests of 0.2 to 0.7 seconds each, no page cap, no rate-limit headers, no errors at a one-second pause), so the M6 export importer is skipped. About 600 of the 870 are runs. Date-window queries weren't needed.
- [x] `[claude]` Unzip the activity file, confirm a FIT file is inside, parse it with Garmin's FIT SDK, and compare with the JSON detail (are laps present, are fields missing?). Result (2026-11-21, tested on one 18 km, two-hour run): the ZIP holds a single FIT file (about 300 KB zipped, 620 KB unzipped) and the SDK decodes it with no errors. Laps are only in the FIT file: 19 `lap_mesgs` (18 one-kilometre auto-laps plus a 9 m, 4-second final lap) against 4 `splitSummaries` in the JSON detail, which are run, walk and stand time breakdowns. The FIT also holds per-second records, time-in-zone, split and split-summary messages, device info and a user profile message, so real FIT files must never be committed. The JSON detail also has training effect and load, running dynamics, power and stamina fields, and the FIT session carries the same training effect and load values. Whether the API's FIT files drop fields compared with an original (the Runalyze report) can only be checked against a file from an account export.
- [x] `[claude]` Pull a week of wellness (sleep, HRV, body battery, resting HR, VO2 max) and note the shapes. Result (2026-11-21): all ten endpoints tried returned HTTP 200 in 0.15 to 0.4 seconds each, apart from one empty list (the wellness-activity summaries, which can be ignored). Fields found for the `wellness_daily` table: sleep (`sleepTimeSeconds`, deep, light, REM and awake seconds, `sleepScores.overall.value`, `avgSleepStress`, `avgHeartRate`); HRV (`lastNightAvg`, `weeklyAvg`, `status`, `baseline`); from the daily summaries `heartRate.restingValue`, `stress.avgLevel`, `bodyBattery.minValue` and `maxValue`, and `movement.steps.value`; and VO2 max as `generic.vo2MaxValue`, reported only on days it changes, so carry the last value forward. Range limits: sleep summaries and body battery accept at most 30 days per request (60 days gives HTTP 400), so fetch them in chunks. HRV and daily summaries accepted 365 days in one call (HRV returned 355 entries, presumably nights with no reading). A day with no sleep recorded comes back as a placeholder entry whose values are all null, the date included.
- [x] `[human]` On the Forerunner 965, check that post-activity self evaluation (perceived effort, then how it felt) is turned on. Garmin's manuals say it must be enabled in the device settings, and it only records from then on, so do this early. (Done: the owner turned it on on 2026-11-21, after every run checked up to then, which is why those runs had no values.)
- [x] `[claude]` Check whether those self-evaluation values appear in the activity JSON. If so, they can prefill `feel` and `rpe`. The Swagger schema has `directWorkoutFeel`, `directWorkoutRpe` and `perceivedWorkoutEffort`, so they probably do; confirm with a real run recorded after the setting is turned on. Result so far (2026-11-21): inconclusive. The three fields are absent (not null) from the detail JSON of five recent runs, and the FIT session has no `workout_feel` or `workout_rpe`, which is what to expect if the setting was off or the prompt went unanswered. To settle it, answer the prompt after a run with the setting on, then run `detail <id>` on that run and look for the fields. **Result (2026-11-22): confirmed.** The first run recorded after the setting was on has `directWorkoutFeel: 50` and `directWorkoutRpe: 40` in its detail JSON (the list entry doesn't have them), and the FIT session has the same numbers as `workout_feel` and `workout_rpe`. `perceivedWorkoutEffort` is not used. Garmin turns self evaluation on per activity profile: five indoor cycling sessions already had values (feel 25 or 50, effort 10), which is why running had none before. The scales are feel 0, 25, 50, 75, 100 (very weak to very strong) and effort 10 to 100 (perceived exertion 1 to 10, times ten). The owner also turned on 3D distance and speed on 2026-11-22.
- [ ] `[human]` Check that Docker (with Compose) is installed and running, and that uv is installed if developing outside the container.

Gate to proceed:
- The activity list, detail and file download all work for this account. (Met on 2026-11-21.)
- History reaches back to the first run, or the gap is covered by the account export. (Met on 2026-11-21: the API reaches the first activity.)
- The Terms do not forbid keeping a local copy of own data or using it as input to an AI assistant for own analysis. If unclear, make a conscious decision whether to proceed for personal use. (Cleared on 2026-11-21 on the owner's reading of the Terms: personal use of their own data is allowed as long as it stays private. The Terms text isn't in the repo, since Garmin shows it only at key creation.)
- If the Personal API falls short, fall back to export-only seeding plus the unofficial `python-garminconnect` library for incremental pulls. Its login is fragile, so keep it behind the same client interface.

### Phase 1A: Walking skeleton (recent runs, end to end)

Goal: the thinnest slice that delivers value. Last 8 weeks, enrich, paste into Claude. Phase 1A is useful on its own.

**M1: Project skeleton, Docker and storage (S)**
- [x] `[claude]` uv project with ruff and pytest; `.gitignore` and `.dockerignore` covering `data/`, `.env` and `*.db`; `.env.example` listing the variable names. (Python 3.12 pinned in `.python-version`, hatchling as the build backend, dependencies locked in `uv.lock`. Tests use `httpx2`, which Starlette's test client now prefers over `httpx`. Ruff skips `spikes/`, which is throwaway code.)
- [x] `[claude]` Dockerfile and `compose.yaml`: one image, `./data` bind-mounted, `env_file: .env`, UI published on `127.0.0.1:8000`. (The container runs as a normal user, `.env` is optional so a fresh clone works, and nothing secret is copied into the image; checked by listing the image's files.)
- [ ] `[claude]` Optional: a pre-commit hook with a secret scanner (for example gitleaks), since the repo may go public later.
- [x] `[claude]` Settings loader (environment variables) and logging.
- [x] `[claude]` SQLite connection helper, numbered SQL migrations (including the enrichment tables and seed types), and `runlog init-db`. (`0001_initial_schema.sql` and `0002_seed_enrichment_types.sql`; each migration runs in one transaction and a failed one rolls back completely. The web app also has a `runlog serve` command and a placeholder page with a `/healthz` check.)

Done when `docker compose run --rm app runlog init-db` creates `data/runlog.db` on the host, `docker compose up` serves a placeholder page, and the tests pass. **Met on 2026-11-21:** `init-db` created the database on the host with both migrations applied, and running it again changed nothing. The placeholder page, the health check and the Host check worked, `/docs` is off, and the port was refused on the Mac's network address, so it is reachable from this machine only. 37 tests pass, and ruff is clean. SQLite's default journal mode was tested on the bind mount: the container wrote 2,000 rows and 200 separately committed updates, the Mac read and wrote the same file, and the container read it back, with integrity checks passing and no stray journal files, so the named-volume fallback isn't needed.

**M2: Garmin client and raw store (M)**
- [x] `[claude]` Adapter module `garmin/personal_api.py` over the official wrapper (D17), exposing a small interface of our own so nothing else imports the wrapper. The wrapper does the token exchange and caching (cache file under `data/`). The adapter adds what it lacks: a configurable throttle, retries with backoff on network errors and 429 or 5xx responses, one forced token refresh on a 401, and date-window paging. (Retry delays are 2, 4, 8 and 16 seconds, then it gives up. The wrapper's errors carry no headers, so `Retry-After` isn't used. The throttle defaults to one second and is set with `RUNLOG_GARMIN_THROTTLE_SECONDS`; the log of the real run showed 1.00 seconds between each of 65 requests.)
- [x] `[claude]` Pin the wrapper version in `pyproject.toml` (1.1.0 when this was written; it is young and may change), and add a contract test on synthetic JSON that fails loudly if a field we rely on goes missing. (Pinned at exactly 1.1.0. One test checks the wrapper still has every method and argument we call. Others check the adapter raises a clear error when a field is missing. The check paid off on the first real run: for a day with no sleep recorded Garmin sends a placeholder entry with every value null, the date included. The adapter now skips that placeholder, while a sleep entry that has data but no date is still an error.)
- [x] `[claude]` Adapter methods for the activity list (offset and date window), activity detail, activity file ZIP, activity types and the wellness endpoints, each a thin call to the matching wrapper method (`search_activities`, `get_activity`, `download_activity`, `get_activity_types`, `get_daily_sleep_summaries` and so on). (`wellness_days(start, end)` fetches sleep, HRV, body battery, VO2 max and the daily summaries in 30-day chunks and groups them by date. A file that Garmin doesn't have, such as for a manual activity, is reported as "no file", not as a failure.)
- [x] `[claude]` Raw store writer: `data/raw/activities/<id>/{summary.json,detail.json,original.zip}` and `data/raw/wellness/<date>.json`. (Writes go to a temporary file and are renamed into place, so a crash can't leave half a file. Each wellness file holds the kinds `sleep`, `hrv`, `body_battery`, `vo2max` and `daily_summary` for that day. The `runlog fetch` command is built on top: it always rewrites an activity's summary, since that comes free with the list, and only downloads the detail and file when they are missing, unless `--refresh` is given. One activity failing doesn't stop the others, and an authentication failure stops everything.)
- [ ] `[claude]` Test fixtures that are synthetic or scrubbed (no GPS coordinates, device serials, user IDs or names; the real activity JSON carries the owner's full name and id, profile image URLs, start and end coordinates and a place name, and the FIT file carries device serials and a user profile message), since the repo may go public later. Never commit real FIT files or raw API payloads. (Done: every fixture is made up in `tests/fakes.py`.)

Done when `runlog fetch --days 56` saves raw files for the last 8 weeks. **Met on 2026-11-21**, run in Docker against the real account: 31 activities in the window, each with a summary, detail and `original.zip` (4.1 MB in total; every zip opens and holds a FIT file), plus 56 days of wellness files (the two days with no sleep recorded have no sleep entry). The saved activity ids match the independent Phase 0 history list exactly, so the inclusive date window is right. A second run listed the same 31, downloaded nothing and took 14 seconds, the cached token was reused, and `--refresh` re-downloads. The token cache file is owner-only and no secret appears in the logs. 129 tests pass and ruff is clean. Set `TZ` (for example `TZ=Europe/London`) in `.env`: `fetch` takes "today" from the container's timezone, which is UTC by default.

**M3: Parse and normalise (M)**
- [x] `[claude]` JSON summary into `activities`; laps from the FIT file, because the JSON detail only has four run, walk and stand `splitSummaries` (Phase 0). Keep a tiny trailing lap (for example 9 m) but flag it as partial. Per-second data stays in the FIT file and is parsed on demand. (Garmin's list entry is used first and the detail JSON fills any gaps. Laps are read only for runs; other types keep their summary numbers. Cadence is steps per minute for both feet, `2 x (strides + fraction)`, which reproduces Garmin's own JSON value exactly. `is_partial` marks the leftover final lap of a run that was lapped by distance: it ends with the activity, every earlier lap was triggered by distance, and it is shorter than all of them. In the real data every run's last lap was one, from 4 m to 811 m, so it isn't only tiny stubs. A short last interval lapped by hand is not flagged. A FIT file with any decode error is refused, because a truncated file still decodes some laps and trusting it would lose data silently. The activity is still saved, without laps.)
- [x] `[claude]` Idempotent upsert by Garmin activity id. (Activities are upserted by id, and laps are updated in place by activity and lap number with any surplus laps removed, so a repeat run leaves the whole database byte-identical. A fingerprint check on the real data caught a first version that re-inserted every lap with a new internal id. `first_seen_at` and `missing_from_garmin_at` are never touched, `last_synced_at` is the raw summary file's modification time, and enrichment is never touched.)
- [x] `[claude]` Tolerate missing fields without failing. (Only an id, a start time and a type are required. Every other field becomes NULL, so for example the 5 activities with no elevation gain or cadence parse fine. One broken activity doesn't stop the others.)
- [x] `[claude]` Store every activity type and set `is_run` from the type key, using an explicit list kept in one place, not a substring or prefix test. The types endpoint returns 155 keys; 11 contain "run" but two are not runs (`runToBikeTransition_v2`, `wheelchair_push_run`), and a `running` prefix would miss `ultra_run`. Start with `running`, `trail_running`, `treadmill_running`, `track_running`, `street_running`, `indoor_running`, `virtual_run`, `ultra_run` and `obstacle_run`. The real data so far uses `running`, `trail_running`, `treadmill_running` and `ultra_run`. (The list is in `run_types.py`.)
- [x] `[claude]` Added to M3, because the plan had no step for it: parse the raw wellness files into `wellness_daily`, using the sources confirmed in Phase 0. VO2 max is stored only on the days Garmin reports a change, so whoever reads it carries the last value forward. The `runlog parse` command does activities, laps and wellness in one go.

Done when five sample runs match Garmin Connect (distance, time, HR, laps) within rounding, and re-running creates no duplicates. **Met on 2026-11-21**, in Docker on the real data: 31 activities (24 runs), 239 laps and 56 wellness days parsed in 4 seconds. Every activity column equals Garmin's own JSON. For every run the laps add up to the activity totals (distance and time exactly, heart rate within 0.63 bpm, which is rounding), and each run's lap count equals Garmin's own `lapCount`. Parsing again leaves the database byte-identical, checked by fingerprint, and the raw files are untouched. The owner's own look at five runs in Garmin Connect is still worth doing as a last eyeball check. 220 tests pass and ruff is clean.

**M4: Enrichment UI v1 (M)**
- [x] `[claude]` Run list (newest first; shows the `title` enrichment in place of the Garmin name when set, and a "needs enrichment" badge for runs (`is_run`) on or after `enrichment_start_date` that have no enrichment rows (other activity types show muted and never get the badge); older runs are history and are never nagged) and run detail (summary plus laps). (The list shows all activity types, 40 to a page, with an "all activities" and a "runs only" view. A run's page shows the numbers, the laps with the leftover final lap muted, and the notes form. Unknown pages and a database that needs migrating get a readable page, not raw JSON or a crash.)
- [x] `[claude]` `enrichment_start_date` setting in `profile`, defaulting to the day the form is first used. Older runs stay viewable and can still be enriched by hand, which is handy for testing the export. (Nothing is flagged until the first save. That save sets the date to today, using the container's timezone, so set `TZ` in `.env`. The Settings page changes it.)
- [x] `[claude]` Run form generated from the active enrichment types: those marked `show_by_default` appear up front and an "add another" control offers the rest. Each type is saved as its own row with a value and an optional note. (Scales are rows of tap-sized buttons with a dash for "not recorded"; number, bool and text types have their own inputs. Saving is all-or-nothing: if any value is invalid, nothing is saved and the form comes back with what was typed. Clearing a field deletes its row, so "not recorded" stays different from 0. Fields that weren't on the form are never touched, and a retired type stays visible, tagged, on runs that already have a value for it.)
- [x] `[claude]` "Manage types" page to add, edit and retire enrichment types (key, label, kind, scale, hint) without touching the schema. The scale of a type that already has data is locked. (A type's key and kind never change. The lock is enforced on the server as well as shown on the page. A new type needs no code change: it appears on every run's form, or in "Add another", straight away.)
- [x] `[claude]` Mobile-friendly layout; saves without a full page reload (HTMX). (htmx 2.0.11 is vendored under `src/runlog/web/static/` with its integrity checked against npm's published hash, and nothing is loaded from the internet. A strict content security policy forbids inline scripts and styles, and a test checks that no page needs them. Checked in the built-in browser at desktop and phone width, in light and dark: no sideways overflow, no console errors, and a save keeps the same page load.)
- [x] `[claude]` Prefill `feel` and `rpe` from Garmin if the Phase 0 spike showed they are available. (They are. Migration 0003 adds `activities.watch_feel` and `watch_rpe`, which `parse` fills from the detail JSON. The form preselects the mapped value (feel = value/25 + 1, effort = value/10) with "From your watch. Save to keep it.", and it is only saved if the form is saved, so a person confirms it. A saved value always wins over the suggestion. The owner confirmed the mapping on 2026-11-22: the watch's 50 and 40 were their answers of feel 3 and effort 4. M5 should decide whether the pack includes unconfirmed watch values.)
- [x] `[claude]` Origin check on the web app's POST requests (reject any other origin), with a test. The Host check (localhost only) already exists, added in M1. (A POST must come from exactly this app's own address, port and scheme, or from a browser that says it is same-origin. Every kind of change is covered by a test. Trying it in a real browser found a bug the tests could not: with `Referrer-Policy: no-referrer`, browsers send `Origin: null` on ordinary form posts, which the check refused. The policy is now `same-origin`.)
- [x] `[claude]` `runlog backup`: copy the database with SQLite's online backup to a dated file in `data/backups/` (and to a second location set in `.env`), keeping the last few. Enrichment can't be re-fetched from Garmin, so this exists from the first day enrichment is used; M9 only automates it. (A second folder is set with `RUNLOG_BACKUP_COPY_DIR`; in Docker it must be a folder mounted into the container. Each copy is checked for integrity and for identical row counts before it counts, a bad copy is deleted, only files named like our own backups are ever pruned, and it works while the app is serving.)

Done when a run can be enriched in under 30 seconds, a new type can be added and used without a code change, a re-sync leaves all enrichment untouched, and `runlog backup` produces a copy that opens and holds the same enrichment rows. **Met on 2026-11-22.** Checked in a real browser on a scratch copy of your database, then in a throwaway container built from the new image: a run opens, the watch's feel and effort are preselected, Save keeps them and the notes without a reload, a new type added on the Types page appears on a run's form (or in "Add another") with no code change, a foreign-origin POST is refused and saves nothing, `parse` never writes the enrichment tables, and `runlog backup` made a copy while the app was serving that passed its integrity check and held the same row and content. The "under 30 seconds" target is for the owner to judge: a run is a few taps, and a watch-suggested rating needs only Save.

**M5: Export pack v1 (M)**
- [x] `[claude]` Profile table with a simple form (max HR, LTHR, zones). Races are not stored for now; they are given to Claude in the prompt. (Garmin already knows the numbers, so `fetch` now saves its heart rate zones too (`data/raw/profile/heart_rate_zones.json`) and `parse` puts them in the `profile` table: max HR, lactate threshold, resting HR, the five zone floors and the method (heart rate reserve for this account). Each value remembers its source. The Settings page shows them with "from Garmin" or "set by you", lets you type over any value (a value you set is never overwritten by Garmin's), and has a button to go back to Garmin's. It also has a free-text box for data notes, which the pack shows to Claude: that is where "from 2026-11-22 my watch records 3D distance and speed" goes.)
- [x] `[claude]` `runlog export --weeks 8 [--format md|json]`: Markdown by default and JSON as an option, both rendered from one structured object. Contents: athlete profile, a legend of the enrichment types in use (label, scale and hint), data notes (no enrichment before `enrichment_start_date`; a missing value means "not recorded", never zero; from 2026-11-22 the watch records 3D distance and speed, which can make distances slightly different from earlier runs), and a per-run list with every enrichment row rendered generically from its type, plus one short line for each non-run activity (type, duration, average HR) so Claude sees the full load. The pack never includes GPS coordinates, place names, or the owner's name, id or image fields, all of which are in the raw activity JSON. Garmin's own activity names usually contain a place ("<Town> Running"), so the pack uses only a title the owner chose, or just the activity type, never `garmin_name`. (Built as one `Pack` object that both formats render from. Every query names its columns instead of using `SELECT *`, and three tests, at the pack, page and command-line level, fail if Garmin's name leaks: confirmed by deliberately introducing a leak. Options: `--weeks 1..104`, `--format md|json`, `--prompt NAME` (Markdown only), `--output FILE`. Choices made: runs are oldest first; a run's ratings come in type order; the watch's own feel and effort are shown as `(watch)` only where the owner hasn't saved a value; a run from before notes started gets no ratings line at all, while one after the start date with none says "Ratings and notes: not recorded" (JSON has the three states `recorded`, `not_recorded` and `before_notes_started`); the leftover final lap is dropped when under 100 m; laps close to a kilometre show their pace alone, anything else shows distance and time; the legend explains each rating and includes retired types only if they appear; and there are no weekly rollups or wellness yet, which is M8. For the real data, 8 weeks is about 10,000 characters. Also added, beyond the plan: an Export page with the options, the pack ready to read, a Copy to clipboard button and a download link, with a warning that the runner's own titles and notes go in exactly as typed.)
- [x] `[claude]` First prompt template in `prompts/` telling Claude how to read the pack. (It lives in `src/runlog/export/prompts/analysis.md`, inside the package, so it is in the Docker image, not in a top-level `prompts/` folder. `--prompt analysis` or the Export page puts it in front of the pack. It has one placeholder in square brackets for the runner's races and goals, and asks for load, how it felt, warning signs, gaps and an outline for the next two weeks, and says to separate guesses from what the data shows.)

Done when a pasted pack gets an analysis from Claude that uses the enrichment data (enrich a few recent runs by hand to test it). **Built and checked on 2026-11-22** on the real data: the pack, with the request in front, reads correctly and Claude can use the ratings in it. Only two runs have saved ratings so far, so the "how I've felt" part has little to go on; that gap is exactly what the pack's gaps question is for. 526 tests pass and ruff is clean. The runner still has to replace the placeholder with their races, and add the 3D distance data note in Settings.

Illustrative shape of a run in the pack (made-up values):

```markdown
Data notes: no enrichment before 2026-12-01 (made-up date); a missing value means not recorded, not zero
Enrichment legend: feel 1-5 (5 = great) · rpe 1-10 · back 0-10 (0 = no pain) · achilles 0-10 (0 = no pain)

### 2026-11-18 "Hill reps by the canal" (Tue, 8.2 km, 47:10, 5:45/km, avg HR 151)
feel 3 · rpe 6 · back 4 (from km 5) · achilles 0 · notes: stiff after sitting all day
Laps: 1.0 km x 8 with pace and HR per lap
```

**M5b: Pack and dashboard refinements (M)**

Added on 2026-11-22, after M5 went live, from how the export will really be used: a couple of runs at a time, most days. It sits before M6 because it changes what `parse` stores and what the pack and the main page show, and later milestones build on both. The data was checked first (read-only, on the real database and raw files): every item below needs only files `fetch` already saves, with no new Garmin calls.

- [x] `[claude]` Migration `0004` and `parse`: store seconds in each of the five heart rate zones (from the list entry's `hrTimeInZone_1` to `_5`; present on all 25 real runs, and they add up to no more than the run's time, the rest being time below zone 1) and the run, walk and stand split (time for all three, distance for run and walk, from the detail JSON's `splitSummaries` entries `RWD_RUN`, `RWD_WALK` and `RWD_STAND`; run, walk and stand add up to the run's time within a fraction of a second, and walking is typically 15% of a run, up to 38%). A value Garmin did not give is NULL. `parse` fills the existing runs with no new download, as it did for M4. (Done. Migration `0004_zones_and_run_walk` adds ten columns. Zone times are all five or none; a part Garmin left out of the split is 0 when the rest of the split is there (two of the real runs have no walking entry) and everything is NULL when there is no split at all. On a scratch copy of the real database, `parse` filled all 25 runs and changed nothing that was already there: every other table, and every other column, came out identical.)
- [x] `[claude]` One shared rollup (weekly and monthly totals, D19): runs, distance, time, running time, walking time, climb, average pace and average heart rate (weighted by time), time in each zone, and the time and count of other activities. Used by the pack and by the main page, with a test that a week's totals are the same in both. (Done: `src/runlog/rollups.py`, used by the pack and by the main page, with tests that a week matches in both. The average heart rate is weighted by how long each run lasted, and running and walking time and zones are added up only over the runs that have them, saying how many that was.)
- [x] `[claude]` Pack selection (D18): `runlog export --last N | --weeks N | --since DATE`, exactly one of them (default stays `--weeks 8`; the same limits as now, up to 104 weeks back). The Export page gets the same three choices with the chosen one in the page's address, so it can be bookmarked, and opens on "last 2 runs". The pack's header says what was selected, for example "last 2 runs, 2026-11-18 to 2026-11-22". (Done. `--last N` gives exactly the N most recent runs, even when two runs share a day, and asking for more than exist gives all of them and says how many. The page opens on "last 2 runs" with a choice of three and the choice made in the address; typing in one of the three selects it (a tiny script file, `export-choice.js`). Older links with only `weeks=4` still work. The CLI and the page share one set of checks.)
- [x] `[claude]` Pack content: a Monday to Sunday week heading with that week's totals at the top of each week whenever the pack covers more than one week (a one-week pack keeps its single totals line); for each run, time in zones (and the rest, below zone 1) and running, walking and standing time, plus the running pace with walking left out, because the plain average pace includes the walking; per lap, the climb. JSON gets the same grouping (runs under their week) and `climb_m` on each lap. The reading guide explains the new lines and that zone times are as recorded on the day. (Done, with a few choices of mine. Weeks with no runs are still listed, so a gap is visible. A lap's climb is shown as `↑12 m`, not `+12 m`, because a `+` already marks the leftover lap. Standing is only listed when it is 15 seconds or more, since every run has a few. The totals section carries the same lines, so a one-week pack gets zones and the run/walk split too. The JSON is now version 2: `weeks`, each with its `totals` and `runs`, and a `selection`. The analysis prompt was reworded for short packs.)
- [x] `[claude]` Activity page: a "Heart rate zones" block with a bar and time for each zone and the share of the run, and the running and walking time with its share, beside the existing stats. (The laps table there already shows climb.) Bars use `<meter>` or SVG attributes, because the CSP forbids inline styles. (Done: a bar, time and share for each zone, plus the rest of the run as "Below zone 1" when it is a second or more; running, walking and standing time with their shares, and the running pace with the walking left out. Standing is hidden under 15 seconds, and nothing at all shows for a walk or a run with no data.)
- [x] `[claude]` Main page: this week, last week, this month and last month as small tiles (runs, distance, time, climb), then a table of the last 8 weeks and one of the last 12 months with a bar on the distance. The run list below opens on runs only (D21); "all activities" stays one click away. Real charts remain in "Later". (Done: four tiles and the two tables, with a `<meter>` bar on the distance. The weeks table is open and the months table is closed until clicked, because with both open the run list started more than a screen down. The totals show above the first page of the list only. The list opens on runs; `?show=all` shows everything, and anything other than `all` means runs.)

Done when `runlog export --last 2` gives just the last two runs (and any cross-training since the older one) with time in zones, running and walking time and climb per lap; a multi-week export has a total at the top of each week that matches the main page; the main page opens on runs with the week and month totals; and the Export page offers the three choices. Tests and a real-browser check on a scratch copy, as for earlier milestones. Deploying it means a backup, then migration `0004` and `parse` on the real database, which should change nothing that was already there. **Built and checked on 2026-11-22, and deployed the same day.** 678 tests pass and ruff is clean; ten deliberate breakages of the new code were each caught by a test. Checked on a scratch copy of the real database and in a real browser (the main page, a run's zone block, the Export page's three choices, a phone-sized window with no sideways scrolling and no console errors): `--last 2` on the real data gives the last two runs with zones, running and walking time and climb per lap, and a three-week export has a total under each week heading that matches the main page. Deployed with the owner's say-so: a verified backup (`data/backups/runlog-20261122-150829.db`), migration `0004` and `parse` on the real database (every existing row identical to the backup; all 25 runs gained zone times and the run/walk split), then `docker compose up -d --build`. Checked read-only on the live app: the main page, a run's zone block, the Export page, and the downloads in both formats (no Garmin name and no activity id in the pack), and a foreign Host header is still refused.

Illustrative shape of the new lines (made-up values):

```markdown
## Week of Mon 2026-11-16 (so far)

Week total: 2 runs · 14.6 km · 1:21:05 (running 1:12:30, walking 8:35) · 5:33/km · climb 96 m · avg HR 148
Zones: Z1 6:10 · Z2 31:20 · Z3 28:45 · Z4 12:10 · Z5 1:05
Other activities: 1, 40:00 in total

### 2026-11-18 "Hill reps by the canal" (Tue, 8.2 km, 47:10, 5:45/km, avg HR 151)
Running 41:20 (5:18/km) · walking 5:50
Zones: Z1 2:10 · Z2 14:20 · Z3 20:05 · Z4 8:30 · Z5 0:45 (1:20 below Z1)
feel 3 · rpe 6 · back 4 (from km 5) · achilles 0 · notes: stiff after sitting all day
Laps (pace per km; in brackets average HR and climb): 5:58 (138, ↑4 m) · 5:41 (149, ↑12 m) · 5:47 (152, ↑9 m) · ...
```

### Phase 1B: Full history, automation, polish

**M6: History backfill (M)**
- [ ] `[claude]` Skipped, because Phase 0 showed the API reaches the first run (revisit only if that changes): importer for Garmin's account export ZIP (original FIT files plus summary JSON), idempotent and de-duplicated against API-sourced rows.
- [ ] `[claude]` API backfill command: pages through activity history with a simple throttle (about one call a second) and a checkpoint, and stops at the earliest available. Roughly 300 to 700 runs should finish in well under an hour (an estimate; rate limits are unpublished). Wellness backfill defaults to the last 12 months, with a flag to extend it. Sleep summaries and body battery accept at most 30 days per request, so fetch them in chunks of 30 days or fewer (Phase 0); HRV and daily summaries accept a year at a time. Each backfilled activity gets the same downloads as `fetch` gives a recent one (list entry, detail JSON and original file), so zone times and the run and walk split arrive with every old run (M5b).
- [ ] `[claude]` Reconciliation report: counts by year compared with Garmin Connect.

Done when the full history is in the database, counts reconcile, and re-running changes nothing.

**M7: Incremental sync and scheduling (S)**
- [ ] `[claude]` `runlog sync`: re-pull everything since the last successful sync minus 14 days (late watch syncs, renames, deletions, and catch-up after the Mac or container was off) plus the last 7 days of wellness; log to `sync_runs`. Sync never deletes (D16): an activity Garmin stops returning gets `missing_from_garmin_at` set and keeps its enrichment. A sync is a fetch followed by a parse (M3), so new runs reach the database without a manual step. The re-pull must also download the detail JSON again for those days, not only the list, because a run's self evaluation is only in the detail and may be answered or edited after the first fetch.
- [ ] `[claude]` Scheduler inside the container (APScheduler or a small loop): a daily run, a sync on container start, and a "Sync now" button in the UI.
- [ ] `[claude]` Key-expiry warning (14 days before, from an expiry date set in `.env`) and a visible failed-sync or stale-data banner in the UI.

Done when a new run appears the next day with no manual steps, and a few days of the Mac being off are caught up on the next start.

**M8: Export pack v2 (M)**
- [ ] `[claude]` Extend the weekly totals from M5b (which already give runs, distance, time, running and walking time, climb, average HR, time in zones and cross-training time) with the long run, quality sessions, and the weekly average and maximum of each scale-type enrichment such as back or achilles. Add monthly rollups for the older periods, wellness trends (HRV, sleep, resting HR), and notes on what data is missing.
- [ ] `[claude]` Size control: detailed recent weeks, rolled-up older weeks, and a `--max-chars` check. At 3 to 4 runs a week this should rarely bind.
- [ ] `[claude]` Golden-file tests for both the Markdown and JSON formats.
- [ ] `[claude]` Prompt templates for analysis and for plan requests.

Done when 12 weeks of detail plus 12 months of rollups fit comfortably in one Claude message.

**M9: Hardening (S)**
- [ ] `[claude]` Schedule the M4 `runlog backup` daily and copy `data/raw/` too, to a location other than the Mac's own disk where possible, and test a restore from it.
- [ ] `[claude]` Tests for idempotency and "enrichment survives sync".
- [ ] `[claude]` README: Docker setup, key creation, backfill, and a key-rotation runbook.

Done when a fresh clone is working in under 15 minutes by following the README.

### Phase 2: Weekly workout onto the watch (optional)

Scope: about one structured session a week (intervals, tempo). Easy and long runs are not planned. No plan-to-workout engine is needed, so the default is zero or near-zero code.

**P2a: Zero-code path (default)**
- [ ] `[human]` Test intervals.icu end to end: connect Garmin, enable "Upload planned workouts", create one interval run in its workout builder, and confirm it reaches the Garmin Connect calendar and the Forerunner 965. Check repeats and HR versus pace targets.
- [ ] `[claude]` Write a prompt template so Claude outputs the weekly session in intervals.icu's workout text format (confirm the syntax in its docs first).
- [ ] `[human]` Weekly routine: ask Claude, paste into intervals.icu, sync the watch.
- Fallback if it doesn't land: build the workout by hand in Garmin Connect's workout editor (a few minutes a week).

**P2b: Small code (only if pasting becomes annoying)**
- [ ] `[claude]` "Send to intervals.icu" button using its events API (personal API key, HTTP Basic). Store the returned event id in `planned_sessions` and show planned versus actual in the export pack.

**P2c: Only if really wanted**
- Garmin's official Training API (Starter application; reported to need a public website and privacy policy; approval for an individual is unconfirmed), or the unofficial `python-garminconnect` (typed running workouts and scheduling; fragile login). Skip by default.

Known caveats for intervals.icu (re-test in P2a):
- Uploads historically covered about the next week of planned workouts (2020 forum statement).
- Pace targets were not supported in 2020. A March 2026 write-up used percent-of-LTHR running targets successfully.
- Forum reports of workouts silently not uploading. intervals.icu uses two separate Garmin developer apps, one for activities and wellness and one for workout upload, so one can work while the other doesn't.
- Garmin's October 2026 terms change may affect intervals.icu's Garmin integration. Reports so far concern Garmin-sourced data rather than workout uploads, but this is unconfirmed.

Done when next week's quality session reaches the watch with about two minutes of effort.

### Later and ideas

- Races and goals table, if giving them to Claude in the prompt becomes tedious.
- Plan archive with plan-versus-actual adherence.
- Charts beyond the simple bars on the main page (M5b): weekly volume trends, enrichment scores (for example back or achilles) versus load, pace and HR drift.
- Weather and time-of-day capture.
- Several readings of one type within a single run (add an optional distance or time to `enrichments` and drop the unique constraint) if a note such as "from km 5" isn't enough.
- Phone access away from home (Tailscale or hosting).

### Checkpoints

- About 6 months after go-live: review how the system is actually used, what has changed or improved in Garmin's API (Personal API history, rate limits and terms; any Training API access for individuals), and whether Phase 2 is worth doing.
- Before the Personal API key expires (maximum 1 year): renew it, re-read the Terms Garmin shows at renewal (they can change), and decide whether the repo should go public. Only the code could ever go public; the data stays private. Review the whole git history for keys, GPS data or personal details first, since history is permanent.

## 6. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Personal API history depth or rate limits are worse than hoped | Slow or incomplete backfill | Seed from the account export; throttle; checkpoint; Phase 0 tests depth |
| Personal API terms forbid retention or AI use | Blocks the plan | Read the terms in Phase 0; make a conscious go or no-go decision (done 2026-11-21: go, for personal and private use; re-read them at each key renewal) |
| Garmin changes, pauses or restricts the Personal API (rules shifted in October 2026) | Automatic sync stops | Raw store plus export seed means full history is kept; client sits behind an interface; fall back to periodic manual export or the unofficial library |
| Key expires (maximum 1 year) | Sync silently stops | Store the expiry date; warn 14 days before; runbook |
| API FIT files lack some Garmin-only fields | Missing metrics | Keep JSON as well; seed from the export's original files |
| Sensitive health data exposure | Privacy | Local-only database, `data/` and `.env` gitignored and excluded from the Docker build context, UI published on 127.0.0.1 only with Host and Origin checks, FileVault, backups to a private location, no secrets in the repo |
| Unofficial-library fallback hits 429 lockouts | Only matters if used | Use sparingly, one login a day, stored tokens |
| intervals.icu's Garmin upload affected by Garmin's October terms | Phase 2a fails | Test early; fall back to building the workout by hand in Garmin Connect |
| Repo goes public later with sensitive history in it | Leaked key, GPS tracks or health data | Treat the repo as public from day one: never commit real data, keys or personal details; synthetic or scrubbed fixtures; secret scanner; review history before changing visibility |
| SQLite on a Docker bind mount misbehaves (WAL mode can fail on Docker for Mac) | Locking or I/O errors | Default journal mode, single writer, test in M1; switch to a named volume if needed |
| Mac asleep or Docker stopped | Missed syncs | Each sync catches up from the last success; "Sync now" button; stale-data banner |
| The official wrapper is young (first release October 2026) or lags the API | Missing fields or endpoints, or a breaking upgrade | Pin the version; keep it behind our adapter; its `get()` reaches endpoints it has no method for; fall back to raw HTTP |
| Enrichment lost (bad migration, disk failure, deleted file) | Irreplaceable: unlike Garmin data it can't be re-fetched | `runlog backup` from M4, automated and restore-tested in M9 |
| Scope creep | Never finishing | Phase gates; Phase 1A is shippable on its own |

## 7. Open questions

1. Seed enrichment types: the starting set (`title`, `notes`, `feel` 1-5, `rpe` 1-10, `back` 0-10, `achilles` 0-10) and the pain scale ("0 = no pain, 10 = unable to run") are proposals. Confirm or tweak before M4; types are data, so this isn't blocking.

2. Assumptions made when M5b was added (2026-11-22), not blocking; say if any is wrong. (a) "The main dashboard" is the main page (`/`), with the totals above the run list, not a separate page. (b) Weeks start on Monday. (c) `--weeks N` stays a rolling window of N times 7 days ending today, so the first week of a pack can be partial and is labelled, rather than meaning whole calendar weeks. (d) The Export page opens on "last 2 runs"; the command keeps `--weeks 8` as its default. (e) The main page's totals count runs only, with other activities shown as a separate time figure. (f) Week headings appear only when a pack spans more than one week.

Resolved on 2026-11-21 (see section 3 and the decision log): stack, where it runs, shoes, races, other enrichment fields, watch model (Forerunner 965), history size (3 to 4 years, at most 3 to 4 runs a week), enrichment for new runs only, export format (Markdown plus a JSON option), and repo visibility (private for now).

## 8. Appendix: Garmin facts (checked 2026-11-21)

Labels: (Garmin) from Garmin's own pages, (press) from news or vendor write-ups, (third-party) from guides or forums.

**Personal API** (Garmin FAQ and Garmin's wrapper repo `garmin/connect-personal-api-python`, Apache-2.0)
- Create a key at https://connect.garmin.com/app/settings/personalApiToken. Accept the Terms, choose an expiry of 30, 90 or 180 days or 1 year, then copy the key (shown once; a lost key means delete and recreate). Garmin emails about a week before expiry.
- Token exchange: `POST https://personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token` with header `Authorization: ApiKey <key>`. The response is an OAuth2 access token valid for 24 hours or until the key expires. There are no refresh tokens; request a new one.
- API host `https://personal.connectapi.garmin.com` (a `.cn` host also exists), confirmed from the Swagger docs at https://developer.garmin.com/gc-developer-program/personal/swagger-docs/ on 2026-11-21 (the page needs JavaScript to render).
- Official wrapper (checked 2026-11-21): PyPI `garmin-connect-personal-api-python` 1.1.0, released 2026-11-20 (1.0.0 on 2026-10-21). Published by Garmin Ltd., Apache-2.0, Python 3.12+, depends only on `requests`. The PyPI page links to the GitHub repo `garmin/connect-personal-api-python` (a Garmin organisation; not archived, no open issues). Import name `garmin_personal_api`. `PersonalApiAuthenticator` exchanges the key and caches the bearer token (reused while more than an hour remains on its JWT `exp`; default cache `~/.config/garmin/connect-personal-api-bearer-token.json`, configurable). `GarminPersonalApiClient` has one method per endpoint (`search_activities`, `get_activity`, `download_activity`, `get_activity_types`, the wellness calls) plus `get()` for any other GET. The key comes from `GARMIN_PERSONAL_API_KEY`, a key file or an argument. Limits: it returns decoded JSON, does no retries or throttling, does not retry a 401, and holds a whole ZIP in memory. Its `HttpError` carries no response headers, so rate-limit headers can only be seen by giving it our own `requests.Session` with a response hook (the probe does this). It also installs a `gc-personal` command-line tool.
- Endpoints seen in the wrapper README (all of them also appear in the Swagger docs):
  - Activities: `GET /activitylist-service/activities/search/activities?start=&limit=[&startDate=&endDate=&activityType=&activitySubType=]`, `GET /activity-service/activity/{activityId}`, `GET /download-service/files/activity/{activityId}` (returns a ZIP).
  - Wellness: `/sleep-service/sleep/dailySleep?date=`, `/sleep-service/sleep/dailySleepSummariesByDate?startDate=&endDate=`, `/hrv-service/hrv/{date}`, `/hrv-service/hrv/daily/{start}/{end}`, `/wellness-service/wellness/bodyBattery/reports/daily?startDate=&endDate=`, `/wellness-service/wellness/dailyHeartRate?date=`, `/metrics-service/metrics/maxmet/daily/{start}/{end}`, `/biometric-service/heartRateZones/v2`, `/usersummary-service/v2/dailysummaries?startDate=&endDate=`, plus stress, steps, hydration and weight.
  - Also in the Swagger docs but not the wrapper README: `GET /activity-service/activity/activityTypes/simple` (the list of activity type keys, for `is_run`), `GET /activity-service/activity/{id}/workouts`, `GET /wellnessactivity-service/activity/summary/range/{from}/{until}`, `GET /userprofile-service/userprofile/settings` and `GET /fitnessage-service/fitnessage/v2/{date}`.
  - Swagger schema check (2026-11-21; field names only, no real responses seen yet). The activity detail has `splitSummaries` (laps or splits, each with a `splitType`), `trainingEffect`, `anaerobicTrainingEffect`, `activityTrainingLoad`, `recoveryHeartRate`, running dynamics (`groundContactTime`, `strideLength`, `verticalOscillation`), and `directWorkoutFeel`, `directWorkoutRpe` and `perceivedWorkoutEffort`, whose names suggest the watch's self evaluation. The Swagger docs list no training readiness or training status endpoints. Whether real responses fill these fields is still a Phase 0 check.
- Not published: history depth, rate limits, field lists. The Terms are shown only at key creation.
- Intended for "developers, hobbyists, data enthusiasts, and individuals", and "not intended for commercial applications serving multiple end users" (Garmin).

**Developer programme tiers** (Garmin overview page)
- Personal: pull-only; activity (JSON and FIT), health, women's health.
- Starter (apply, approval needed): adds the Training and Courses APIs; push-only delivery; no historical data; limited users.
- Enterprise: unlimited users; push or pull; history of one month or more; golf API.
- The Training API (workouts and plans to the Garmin Connect calendar, synced to the watch) is not in Personal.
- (press) Applications were closed for months in 2026 and reopened on 21 October 2026 in this form. Starter reportedly needs a public website and privacy policy.

**Account export** (third-party guides; not confirmed in Garmin's docs)
- Full archive only, no incremental option, asynchronous (can take days). Reported to contain original FIT files in zips plus a summarised-activities JSON. Users report the summary lacks lap times, so FIT files are the detail source. Check a real export before writing the importer.

**FIT SDK** (PyPI and GitHub checked 2026-11-21): `garmin-fit-sdk` 21.222.0, published by Garmin International from `garmin/fit-python-sdk`. Its licence is Garmin's own FIT Protocol License, not an open-source one, so the project depends on it but never copies its code into the repo. It has a `Decoder` and an `Encoder`; the encoder produced a valid synthetic FIT file with session, lap and record messages in an offline test, so synthetic test fixtures are practical.

**FIT fields** (press): Runalyze reported on 6 October 2026 that API-delivered FIT files drop some undocumented Garmin fields (VO2 max, recovery time, performance condition). Whether this applies to personal keys is unknown.

**Watch self evaluation** (Garmin manuals): the Forerunner manuals describe a post-activity self evaluation (perceived effort, then how it felt). The 955 manual page was found and the 965 page was not, so the 965 is assumed to match. It must be enabled in the device settings, and the ratings can be reviewed in Garmin Connect. Whether they come through the Personal API is a Phase 0 check.

**Terms context** (press, not Garmin's text): Garmin's October 2026 developer terms reportedly stop licensees passing Garmin data to services Garmin hasn't approved, and the revised agreement reportedly bars using Garmin data to train AI models. The Personal API's own terms are not public.

**Unofficial `python-garminconnect`** (README and release notes): v0.3.20 in October 2026, actively maintained. Reads activities, laps and wellness (including training readiness and status). Builds typed running workouts (warm-up, intervals, repeat groups, pace and HR targets), uploads and schedules them, and can set activity names. Login uses the mobile SSO flow with MFA support. The old `garth` auth was deprecated in March 2026, and there are reports of 429 lockouts lasting 48 hours or more.

**intervals.icu** (forum and API notes)
- API: base `https://intervals.icu/api/v1`, HTTP Basic with username `API_KEY` and the key as password, athlete id `0` for self. Events endpoints (`/athlete/{id}/events`) create planned workouts. Limits of 5000 requests a day and 10 a second.
- Its API access to Garmin-sourced data is expected to be blocked under Garmin's October 2026 terms (intervals.icu's own notice, not finalised).

**Sources**
- https://developer.garmin.com/gc-developer-program/overview/
- https://developer.garmin.com/gc-developer-program/personal/personal-faq/
- https://developer.garmin.com/gc-developer-program/enterprise/program-faq/
- https://developer.garmin.com/gc-developer-program/enterprise/training-api/
- https://github.com/garmin/connect-personal-api-python
- https://pypi.org/project/garmin-connect-personal-api-python/
- https://pypi.org/project/garmin-fit-sdk/
- https://github.com/cyberjunky/python-garminconnect
- https://the5krunner.com/2026/10/22/garmin-personal-api/
- https://the5krunner.com/2026/10/14/garmin-api-intervals-third-party-apps/
- https://openwearables.io/blog/garmin-connect-developer-program-reopened
- https://tryterra.co/blog/garmin-connect-developer-program-pause
- https://takeoutday.org/guides/how-to-export-garmin-connect-data
- https://www8.garmin.com/manuals-apac/webhelp/forerunner955/EN-SG/GUID-676F8BB8-0175-49E2-8933-3178FD4D1D6A-5403.html
- https://forum.intervals.icu/t/api-access-to-intervals-icu/609
- https://forum.intervals.icu/t/upload-planned-workouts-to-garmin-connect/1521
- https://nakmuaycoder.github.io/nakmuaycoder-r-d-lab/posts/project-chiang-m-ai/04-the-automation-warehouse/

## 9. Decision log

- 2026-11-21: Plan created. D1 to D7 agreed in conversation. Phase 2 confirmed as optional: about one structured workout a week; easy and long runs are not planned.
- 2026-11-21 (v2): D8 to D11 added. Enrichment is type-driven (one row per activity and type, with user-defined types); shoes stay in Garmin; races are not stored for now; Python confirmed, and the app runs locally in Docker Compose.
- 2026-11-21 (v3): D12 to D14 added. The watch is a Forerunner 965; history is 3 to 4 years at no more than 3 to 4 runs a week; enrichment is for new runs only; export is Markdown with a JSON option; the repo is private for now but built as if it could go public, to be revisited in about a year depending on how Garmin's API evolves. Seed enrichment types stay as proposed until confirmed.
- 2026-11-21 (v4): Review fixes. D3 reworded to API-first with the export only if needed (matching M6). The stack's test fixtures are now synthetic only (the old wording contradicted D14). `.gitignore` moved to the start of Phase 0, before any real data is fetched. `runlog backup` moved into M4 because enrichment can't be re-fetched. D15 added (all activity types stored with `is_run`) and D16 added (sync never deletes). Host and Origin checks added for the local web UI.
- 2026-11-21: `.gitignore` and `.dockerignore` added. Garmin's Swagger docs read: API host confirmed, and the schema lists splits, training effect, training load and the self-evaluation fields (appendix updated). No decisions changed.
- 2026-11-21 (v5): D17 added. The official Garmin Personal API wrapper is used from Phase 0 onwards, behind our own adapter. Its PyPI package was checked against Garmin's GitHub organisation first. D4 reworded (JSON is stored as decoded, FIT zips byte for byte), the key variable is `GARMIN_PERSONAL_API_KEY`, and a wrapper risk row was added.
- 2026-11-21: Phase 0 partial results. The key works, and the activity list reaches the account's first activity, so the account export is optional and M6's importer is skipped (D3's fallback isn't needed). The probe script was run for `check`, `types` and `history`. `is_run` will use an explicit type list (see M3).
- 2026-11-21: Phase 0 probes all run. Laps must come from the FIT file (the JSON has only four split summaries). Sleep and body battery need chunks of 30 days or fewer. Every `wellness_daily` column has a confirmed source. Self evaluation is unresolved: its fields are absent on five recent runs, so it needs a run recorded with the watch setting on. The Personal API Terms gate was cleared the same day on the owner's reading: personal use of their own data is allowed as long as it stays private. No decisions changed.
- 2026-11-21: M1 built and verified (project skeleton, Docker setup, settings, migrations, `runlog init-db` and `serve`). Choices made along the way: no `raw_json` or `fit_path` columns, because raw files are found from the activity id under `data/raw/`; `hrv_weekly_avg` and `laps.is_partial` added from Phase 0 findings; the Host check moved forward from M4 to M1; tests use `httpx2`, which Starlette's test client now prefers; `spikes/` is excluded from ruff. SQLite's default journal mode worked on the bind mount, so the named-volume fallback isn't needed. The optional gitleaks pre-commit hook is not done.
- 2026-11-21: M2 built and verified (the Garmin adapter over the official wrapper, the raw store, and `runlog fetch`). Choices made along the way: `--days N` means N calendar days including today; summaries are always rewritten while details and files are downloaded only when missing (`--refresh` forces them); wellness raw files are one per day, grouped by kind; the adapter skips Garmin's all-null placeholder for a day with no sleep but still fails loudly on a sleep entry that has data and no date; `requests` became a direct dependency; and `TZ` should be set in `.env`.
- 2026-11-21: M3 built and verified (`runlog parse`: activities, laps from the FIT files, and wellness into the database). Choices made along the way: laps are read only for runs; `is_partial` marks the leftover final lap of a run lapped by distance (every run had one, 4 to 811 m); cadence is steps per minute for both feet; a FIT file with any decode error is refused; laps are updated in place so a repeat parse leaves the database byte-identical (the first version re-inserted them with new ids and was caught by a fingerprint check on the real data); `last_synced_at` is the raw summary file's modification time; and a plan gap was filled by adding wellness parsing to M3.
- 2026-11-21: The owner turned on post-activity self evaluation on the Forerunner 965 and decided to ignore Garmin's account export for now.
- 2026-11-22: The first run with self evaluation on confirmed that Garmin's feel and effort come through the API (in the detail JSON and the FIT session). The owner also turned on 3D distance and speed.
- 2026-11-22: M4 built and verified (the run list and run page, the notes form with HTMX, manage types, settings, and `runlog backup`). Choices made along the way: the watch's feel and effort are stored in new `activities` columns (migration 0003) and only suggested in the form, so a person confirms them by saving; saving is all-or-nothing and an empty field deletes its row; a type's key and kind never change and its scale is locked once it has data; htmx is vendored with its integrity checked and the app has a strict content security policy and no CDN; every page refuses to run on a database that needs migrating and says so; `Referrer-Policy` is `same-origin` (found in the browser); and every test now gets its own throwaway data folder and no API key, after one test run wrote a backup into the real data folder (the stray file was removed, and nothing else was touched).
- 2026-11-22: M4 deployed on the owner's machine: a verified backup of the real database, then migration 0003 and `parse` (0 differences in the existing data), then the container was replaced with the M4 image. The live app lists all 32 activities, shows the watch's values on this morning's run, and is reachable from this machine only.
- 2026-11-22: M5 built and verified (the export pack as Markdown or JSON, the analysis prompt, `runlog export`, the Export page, and the athlete profile). Choices made along the way: Garmin's heart rate zones are fetched and parsed into the profile, with an override form and a reset, instead of asking the owner to type them; the prompt lives inside the package; the pack uses "the runner" in its own text; unconfirmed watch answers are included but marked (watch); leftover laps under 100 m are dropped; static files are always revalidated (`Cache-Control: no-cache`) so an upgrade's new stylesheet shows up straight away; and the check in a real browser found nothing new this time, but confirmed the Copy button, the wrapping, and the profile override and reset.
- 2026-11-22: M5 deployed on the owner's machine (the container replaced with the M5 image). Checked read-only on the live app: the run list, the Export page and download in both formats (24 runs, no Garmin place name and no activity id anywhere in the pack), the profile values labelled "from Garmin", and the app reachable from this machine only.
- 2026-11-22: Seven refinements requested after M5 and fitted in as M5b, before M6: export the last run, the last N runs, N weeks or everything since a date; time in heart rate zones for each run (app and export); a total at the top of each week in the export; weekly and monthly totals on the main page; the main page opens on runs; walking and running time in each run; and climb for each lap in the export. Checked against the real data first, read-only: zone times are in the list entry for all 25 runs; the run, walk and stand split is in the detail JSON and adds up to the run's time; climb is already stored for all 246 laps. Nothing needs a new Garmin call, and `parse` fills the existing runs. Decisions D18 to D21 and the assumptions in section 7 record the choices; M8's weekly rollups now build on M5b's, and M6's backfill brings the same extra data with each old run.
- 2026-11-22: M5b built and verified (all seven refinements). Choices made along the way: a lap's climb is `↑12 m` because `+` already marks a leftover lap; standing time is only mentioned from 15 seconds; weeks with no runs are still listed in a multi-week pack; a one-week pack keeps a single totals section (with the same zone and split lines) instead of week headings; the pack's JSON is version 2, with runs under their week; the Export page opens on the last 2 runs and its choice lives in the address; the main page shows the weeks table open and the months table closed so the run list stays near the top; and the analysis prompt now allows for a pack of just a run or two.
- 2026-11-22: M5b deployed on the owner's machine (backup, migration 0004, parse, new container), then checked read-only on the live app.
