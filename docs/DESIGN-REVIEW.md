# runlog: design review

Reviewed 2026-11-25 against `main` at `a626d28` (clean tree). Reviewer's brief: judge it as a senior
Python lead would, for three goals: **solid**, **easy to adjust**, and **fit to publish** (CV repo,
each user brings their own Garmin key).

Nothing in `src/` or `tests/` was changed. This file is the only thing added, and it is not
committed. Scratch output went to the session scratchpad, not the repo.

## 1. Verdict

The foundations are better than most personal projects, and in a few places better than many
professional ones: the raw store as source of truth, enrichment isolated from sync by design,
verified backups and a restore that refuses to overwrite, one shared code path for every number
shown, and 99% test coverage. I found no secret, no real Garmin data and no vulnerable
dependency in the repo or its history.

What stops it being "solid, adjustable and publishable" is not the core. It is four things:

1. **Failure handling is the weakest part of the sync.** One unreadable file makes every sync
   "failed" for up to 90 days, the scheduler decides what to retry by comparing English sentences,
   and the lock's heartbeat is documented for syncs but only implemented for backfills (A1 to A3).
2. **Time is implicit.** "Today" and "this week" come from the process time zone in 27 places. A
   stranger who forgets `TZ` gets silently shifted weeks (A4).
3. **The structure has grown by accretion.** A 695-line closure holds every web route, SQL sits in
   22 modules, a display module is imported by the export layer, and the same validation exists
   three times (B1 to B5).
4. **None of the public-facing scaffolding exists yet:** no CI, no type checking, no demo mode, no
   auth option, a 555-line build diary as the main doc, and history that contains personal text
   (G, H).

None of it needs a rewrite. The test suite makes every item below a behaviour-preserving change you
can verify. Section 6 puts them in an order.

## 2. What I ran

| Check | Result |
|---|---|
| `pytest` | 1,565 passed, about 12 s |
| Coverage | 99% (4,747 statements, 68 missed; worst file 95%) |
| `ruff check` / `ruff format --check` | clean, 90 files (but only rules E, F, I, B, UP are on) |
| `mypy src/runlog --ignore-missing-imports` | **20 errors in 9 files** (there is no type checker in the project) |
| `ruff` with `DTZ,S,SIM,RUF,C4,PT,PERF,RET,PLR` added | 125 findings, mostly meaningful (G3) |
| `bandit` | 0 high; 23 medium, all `B608` f-string SQL (checked: every one is built from constants and `?` marks, so false positives); 2 low (`assert` in `pack.py:438`, `render.py:198`) |
| `pip-audit` on the locked runtime deps | no known vulnerabilities |
| Secret scan of all git history (key, JWT, bearer, UUID, `sk-`, AKIA patterns) | nothing found |
| Data files ever committed (`.fit .gpx .tcx .zip .db .env`, `data/`, tokens) | none, in history or at HEAD |
| Size | 9.8k lines of source, 15.9k of tests (1.6 to 1), 34 test files |
| Biggest functions | `register_pages` 695 lines / 118 branches, `build_pack` 211 / 34, `build_parser` 173, `_backfill` 142 / 33 |

## 3. What is already strong (keep these)

* **Adapter boundary.** `GarminSource` is a `Protocol`; only `personal_api.py` imports Garmin's
  wrapper. Tests use a fake. Swapping the source is a one-file job. (The unused `source IN
  ('api','export')` column shows the door was meant to be used.)
* **Raw store as the system of record** with atomic writes (temp file, `fsync`, `os.replace`).
  The database can be rebuilt from it, and a test proves it.
* **Enrichment is physically separate from synced data**, and `enrichments.activity_id` has no
  `ON DELETE CASCADE` on purpose, so a bad delete fails loudly instead of eating notes.
* **NULL means "not recorded", never zero**, applied consistently through parse, rollups, pack and
  render. It is the kind of rule that usually rots; here it has tests.
* **One code path per number.** `zones.run_zone_times`, `rollups`, `dashboard.range_row`: the page,
  the list behind a row and the export cannot disagree. Tests assert it.
* **Backups are verified, not hoped for:** online backup API, integrity check, row-count
  comparison, per-folder due-ness judged from file names (no state to lose), restore only into an
  empty folder.
* **Pure functions where it counts:** `decide()`, `sync_window()`, `latest_slot()`,
  `backup_due()` take the clock as an argument. This is the model the rest of the code should
  follow (see A4).
* **Security basics done properly for a local app:** strict CSP with no inline script, no
  `|safe`, Jinja autoescape, Host allow-list, Origin / `Sec-Fetch-Site` check on every POST,
  vendored htmx with a recorded hash, non-root container, `.dockerignore` excluding secrets,
  token cache mode 0600, API key `repr=False`, 30 s request timeouts and bounded retries.
* **Golden-file tests for both export formats** and a schema version on the JSON.
* **Honest documentation of decisions** (D1 to D41). The content is good; the packaging is the
  problem (H2).

## 4. Findings

Severity: **High** = fix before publishing or before it can lose or hide data. **Med** = real
design cost or a likely surprise. **Low** = polish. Effort: **S** under a session, **M** a session,
**L** several.

### A. Correctness and robustness

| ID | Sev | Finding | Where | Fix | Effort |
|---|---|---|---|---|---|
| A1 | Med | **A partial failure is a failed sync, and it can repeat for 90 days.** Any item in `fetched.failures` or `parsed.failures` sets the whole sync to `failed`. `last_good_sync_at` only counts `ok`, so the window is anchored at the last fully clean sync. One FIT file that always fails to decode (`garmin/fit.py:83` refuses any file with decode errors) therefore fails every sync, shows the red banner, triggers four retries a day, and widens the re-download window each day until the 90-day cap. | `sync/runner.py:179-183`, `:269`; `garmin/fit.py:83-85` | Add a third outcome, `partial`: the sync advances the last-good marker, records which activity failed and why, and shows a quieter notice ("1 activity could not be read"). Retry only the failed activity, and give up on one after N tries. | M |
| A2 | Med | **Failure kinds are English sentences.** The scheduler decides "never retry" by `last.message not in NO_RETRY`, where `NO_RETRY` holds the exact UI strings. Rewording a message silently changes retry behaviour. | `sync/schedule.py:55`, `:113`; `sync/runner.py:55-62` | `sync_runs.failure_code` column (migration 0009) with a `StrEnum` (`NO_KEY`, `KEY_REFUSED`, `NEEDS_UPDATE`, `NETWORK`, `PARTIAL`, ...). Messages are for people only. | S |
| A3 | Med | **A sync never heartbeats, although the docs say it does.** The runner docstring says a running job touches its row "every few seconds"; only `backfill.py:186,282` calls `touch_run`. `STALE_AFTER` is 10 minutes. With four retries (2+4+8+16 s of backoff plus up to 30 s timeout per attempt) a flaky Garmin and a 90-day catch-up of 50 to 100 requests can exceed that, and a second sync is then allowed to start. Harm is limited (atomic writes, idempotent upserts) but the lock stops being a lock. | `sync/runner.py:22-24`, `:49` | Pass a `beat` callback into `fetch_recent` (as backfill already does) or heartbeat from `PersonalApiSource._call`. | S |
| A4 | Med | **Time zone and "today" are implicit.** 27 calls to `date.today()` / `datetime.now()` across `cli`, `pages`, `runner`, `backfill`, `fetch`, `notices` depend on the process `TZ`. Weeks run Monday to Sunday by local date (D19), so a wrong zone silently moves runs between weeks. Default is UTC for anyone who forgets `.env`. `ruff DTZ011` flags all 24 of the `today()` calls. | `config.py:16`, `web/pages.py` (many), `cli.py` | `Settings.timezone: ZoneInfo` from `RUNLOG_TIMEZONE` (fall back to `TZ`), validated at start-up and shown on the Settings page; a small `Clock` object (`today()`, `now()`) injected via the app context (B7); turn on `DTZ` in ruff. The pure functions already take `today`; this finishes the job. | M |
| A5 | Low | **`last_synced_at` is read from file mtimes.** `activity_saved_at` returns the summary file's `st_mtime`, and `parse` writes it to the database. A restore or sync tool that does not preserve mtimes (rsync without `-t`, many cloud sync clients) makes `parse` produce different data from the same raw files. | `raw_store.py:73-75`, `sync/parse.py:459` | Record the fetch time in the data (a `fetched_at` sidecar, or written to the row at fetch time) and stop parsing it from the filesystem. | S |
| A6 | Low | **403 is treated as "key refused"** and is in `NO_RETRY`, so a 403 for any other reason (an endpoint Garmin has not enabled, bot protection) stops retries and tells you to renew your key. | `garmin/personal_api.py:290-294` | Keep 401 as auth. Report 403 separately and allow one retry a day. | S |
| A7 | Low | **After a stop mid-sync, the next start-sync can be skipped.** A killed container leaves a `running` row for up to 10 minutes. The start-sync sees "running", does nothing, and the `starting` flag is already spent, so nothing is attempted until the next 06:00 slot. Data is not lost (14-day overlap) but "a new run just appears" is delayed. Also `tick()` spends `starting` before it checks the database exists. | `sync/schedule.py:186-208` | At app start, close `running` rows left by this container (store a host/pid token in the row so a `docker compose run sync` in another process is not hit). Set `stop_grace_period` in compose. | S |
| A8 | Low | **Argument explosion and boolean traps.** `fetch_activity(source, store, summary, number, total, refresh, refresh_details, result)` is called as `..., False, False, fetched)`; `_guarded` has 10 untyped positional parameters. | `sync/fetch.py:89`, `sync/backfill.py:122`, `:250` | A frozen `FetchOptions` / `BackfillOptions` dataclass; keyword-only arguments. ruff `PLR0913` flags 16 functions. | S |
| A9 | Low | **Blocking SQLite inside `async def` handlers.** Six POST handlers are `async def` (for `await request.form()`) and then do blocking DB work on the event loop. A busy lock waits up to SQLite's 5 s default, freezing every request, including `/healthz`. | `web/pages.py:343, 401, 426, 512, 528, 543` | `form = await request.form()` then `await run_in_threadpool(_save, form)`, or one tiny helper for it. | S |

### B. Architecture and maintainability

| ID | Sev | Finding | Where | Fix | Effort |
|---|---|---|---|---|---|
| B1 | Med | **`register_pages` is one 695-line closure** (118 branches) holding every route plus all the form and query validation. It cannot be tested or read in pieces, and every new page grows it. | `web/pages.py:87-781` | Split into `APIRouter`s by area (`runs`, `sync`, `types`, `settings`, `export`), inject the connection with `Depends(get_conn)`, move context builders into `web/viewmodels/`. Mechanical; the 2,069-line `test_pages.py` guards it. | M |
| B2 | Med | **Export validation exists three times.** CLI (`history_months`, `cmd_export`), web (`export_choice`, `export_history`, `export_options`, `data_request`) and the pack (`check_choice`). The rules match today, but the web re-checks the `last`, `weeks` and `since` limits and then calls `check_choice`, which checks them again, each with its own wording. A change to a limit has to be made in several places. | `cli.py:33,282-352`, `web/pages.py:569-731`, `export/pack.py:365` | One `ExportRequest` dataclass with `from_args()`, `from_query()` and `validate()`. One set of limits, one error type. | S |
| B3 | Med | **Layering is flat and leaks.** `export/pack.py:24` imports `runlog.dashboard`, a presentation module that also queries the database. `runs.py` and `dashboard.py` mix SQL, domain rules and display strings (`RunRow` holds pre-formatted text). `rollups.py` is "pure arithmetic" but takes `sqlite3.Row`. | `export/pack.py:24`, `runs.py`, `dashboard.py`, `rollups.py` | Three layers: `domain` (plain dataclasses and functions, no `sqlite3`), `store` (SQL in, domain objects out), `web` (view models and formatting). Enforce with an `import-linter` contract in CI so it stays that way. | L |
| B4 | Med | **SQL is spread over 22 modules (about 70 `execute` sites)**, so adding one Garmin metric means editing the migration, `ACTIVITY_COLUMNS`, `snapshot`, `rollups._COLUMNS`, the pack query, the renderers and the dashboard. Hand-written SQL is a good choice here; the problem is that it is not in one place. | `sync/parse.py:29`, `rollups.py:30`, `export/pack.py:452`, `sync/runner.py:498` | `store/activities.py` etc.: named query functions, one column registry with the subsets each consumer needs. Keep SQL by hand; do not add an ORM. | L |
| B5 | Med | **Oversized units.** `build_pack` is 211 lines and 34 branches, `pack.py` is 1,052 lines (data classes, the prose reading guide and the builders together), `_backfill` is 142 lines and 33 branches, `render_report` 33 branches. | `export/pack.py:394`, `sync/backfill.py:164` | Split `pack.py` into `pack_model.py`, `pack_build.py`, `reading_guide.py`. Turn `build_pack` into named steps (select window, load rows, build weeks, build history, assemble). | M |
| B6 | Low | **`cli.py` does work.** `build_parser` is 173 lines; `cmd_export` and `cmd_export_data` resolve choices and render. | `cli.py:282-404`, `:407-579` | A `cli/` package: parse, call a service, print, return an exit code. Exit codes as named constants. | S |
| B7 | Low | **No application context.** `RawStore(settings.raw_dir)` is built in 6 places; the `open_source(key, token_file, throttle)` call is repeated in `cli` (twice), `runner` and `backfill`; every test that needs a fake patches something. | `cli.py:99,210`, `sync/runner.py:126`, `sync/backfill.py:191` | An `AppContext` (settings, clock, `open_db()`, `raw_store`, `garmin_source()` factory) passed to commands, routes and the scheduler. This is also what makes A4 clean. | M |
| B8 | Low | **Stringly-typed enums:** sync `status` (`ok`, `failed`, `busy`), `kind`, `value_kind`, `Selection.kind`, `notes_status`, `detail` (`full`, `compact`), notice level. | many | `StrEnum` for each. Add `CHECK (kind IN ('sync','backfill'))` to `sync_runs` (it has none). | S |
| B9 | Low | **Untyped template contexts** (`activity_context`, `settings_context` return `dict[str, Any]`; `athlete: dict[str, Any]`; `data_request` returns `tuple[Any, ...]`), so a renamed field fails at render time. | `web/pages.py` | A dataclass or `TypedDict` per template. | S |
| B10 | Low | **Milestone language in the code.** 62 comments and docstrings cite "plan M5d", "D35" and the like; `cli.py:3` still says "More commands arrive with later milestones". When `PLAN.md` is restructured (H2) these dangle. | `src/` | Keep decisions as files at stable paths (`docs/decisions/D35-....md`) so the IDs still resolve, and strip milestone talk from docstrings. | S |
| B11 | Low | **The scheduler lives in the web process.** A restart interrupts a sync, and `uvicorn --workers 2` would run two schedulers (the lock saves you). Fine on localhost. If you ever host it (the NAS or Tailscale idea), a `runlog worker` command as a second compose service on the same image is the cleaner shape. | `web/app.py:27-39` | Optional. Decide when hosting is real. | M |

### C. Data model

| ID | Sev | Finding | Where | Fix | Effort |
|---|---|---|---|---|---|
| C1 | Med | **`profile` is a key/value bag with four unrelated jobs:** heart-rate numbers (from Garmin or typed by you), your free-text background (health history), app state (`enrichment_start_date`) and the training phase. Everything is `TEXT`, parsed by each reader, with provenance in a `source` column. | `profile.py`, `db/migrations/0001` | Keep the table, but put a typed `AthleteProfile` accessor in front with a key registry (type, validator, who may overwrite). Treat the table as sensitive (it holds health text) in the backup docs. | M |
| C2 | Med | **Types are "data", but behaviour hangs on three magic keys:** `title` (`runs.py:182,203`) and `feel` / `rpe` (`enrichment.py:276-278`). Retire or lose `feel` and the watch suggestions silently vanish. A new user reading "add types without code" will not expect that. | `enrichment.py:276`, `runs.py:182` | A `role` column on `enrichment_types` (`title`, `watch_feel`, `watch_rpe`, NULL) plus `counts_as_note`. The migration back-fills from today's keys. | S |
| C3 | Low | **`activities` has about 48 columns** mixing list-summary, detail-derived and FIT-derived values; zone data alone is 12 columns whose names are built with f-strings in about ten places (`f"zone{n}_s"`), which defeats grep and type checking. | `rollups.py`, `zones.py`, `export/pack.py` | If zones ever change shape, move to an `activity_zones` child table (activity, zone, seconds, low_bpm, high_bpm). Otherwise leave it. Note only. | L |
| C4 | Med | **Migration safety is by convention.** No checksum, so an edited-after-applied migration is undetectable; no automatic backup before applying one (the README asks you to remember); the web layer re-reads every migration file on every request via `pending_versions`. `executescript` inside `BEGIN/COMMIT` also means a future table rebuild (needed to change a CHECK) cannot toggle `foreign_keys`. | `db/migrate.py:48-94`, `db/status.py:24`, `web/pages.py:91-97` | `schema_migrations.checksum`; back up automatically before applying; compute "pending" once at start-up; write one short doc on the table-rebuild pattern. Optionally let `serve` migrate itself after that backup (it removes a manual step for new users). | S |
| C5 | Low | **Vestigial schema:** `activities.source IN ('api','export')` (the importer was skipped); `sync_runs.kind` comment lists `fetch`, which is never written, and has no CHECK. | `0001_initial_schema.sql` | Drop the `export` option or add the CHECK. | S |
| C6 | Low | **No schema doc.** The PLAN data-model sketch is out of date. | `docs/PLAN.md` | A generated `docs/schema.md` (from `sqlite_master`) plus a test that fails when it is stale. | S |
| C7 | Low | **SQLite settings are implicit** (`timeout` is Python's default 5 s; no stated `busy_timeout` or `synchronous`). The default journal mode is a deliberate, tested choice for bind mounts. | `db/connection.py` | Name the timeout as a constant and say why in the comment. | S |

### D. Web and security

| ID | Sev | Finding | Where | Fix | Effort |
|---|---|---|---|---|---|
| D1 | High for public | **There is no authentication, and the Host check is not auth.** A LAN client can send `Host: localhost`. Only the compose port mapping `127.0.0.1:8000:8000` protects the data. Someone who copies the repo and edits that line exposes their health data. You also have hosting thoughts (NAS, Tailscale) on file. | `compose.yaml`, `web/security.py` | Optional login (`RUNLOG_AUTH_PASSWORD`, session cookie), and a loud Settings-page warning when the request's Host is not loopback and no password is set. Default stays no-login on loopback. | M |
| D2 | Med (hosting) | **Origin check breaks behind a TLS proxy.** `is_same_origin` compares the Origin scheme with `request.url.scheme`; behind a proxy that is `http` while the browser says `https`, so every POST is refused with 403. | `web/security.py:31-42` | `RUNLOG_TRUSTED_ORIGINS`, or run uvicorn with `--proxy-headers --forwarded-allow-ips` and document it, with a test. | S |
| D3 | Low | **Middleware and headers.** `@app.middleware("http")` is `BaseHTTPMiddleware`; HTML responses (health data) have no `Cache-Control: no-store`; no `Permissions-Policy`, `Cross-Origin-Opener-Policy` or `Cross-Origin-Resource-Policy`. The CSP itself is strong. | `web/security.py:48-63` | Pure ASGI middleware, plus the extra headers. | S |
| D4 | Low | **Repeated database checks per request.** `database()` calls `read_status` (a second connection and three queries, including the migration scan), the main page calls it again, and `notices` opens another connection and calls it a third time. | `web/pages.py:91,142`, `notices.py:94` | One request-scoped connection via `Depends`; migrations checked once at start-up; notices cached for about 30 s. | S |
| D5 | Low | **`\d` and `isdecimal()` accept non-ASCII digits** (`-?\d+` in `enrichment.py:32`). `int()` accepts them, so it is harmless, but it is an input-validation nit. | `enrichment.py:32` | `re.ASCII` or `[0-9]`. | S |
| D6 | Low | **Vendored htmx 2.0.11.** Pinned with a recorded hash (good). Check for a newer 2.0.x before publishing, and put the re-check in `SECURITY.md`. | `web/static/README.md` | | S |

### E. Export

| ID | Sev | Finding | Where | Fix | Effort |
|---|---|---|---|---|---|
| E1 | Low | **Prompts are package resources.** The docstring says "edit them freely", but in Docker that means rebuilding the image. | `export/prompts.py` | A `data/prompts/` overlay (`RUNLOG_PROMPTS_DIR`) that wins over the packaged ones. Lets a public user personalise without forking. | S |
| E2 | Low | **Metric units, Monday weeks and English prose are fixed** (D19). Fine for you. A public user in the US or Germany will hit it. | `formatting.py`, `export/units.py`, `rollups.py` | Either state "metric, Monday-start only" in the README, or add `RUNLOG_UNITS` and `RUNLOG_WEEK_STARTS`. Decide before publishing. | M |
| E3 | Low | **JSON schema is a number, not a document.** | `export/pack.py:38` | Generate and publish `docs/pack.schema.json`, validate it in a test. | S |
| E4 | Low | **No source attribution in the pack** (see section 5). | `export/render.py` | One configurable line at the foot of the pack. | S |

### F. Operations, Docker, configuration

| ID | Sev | Finding | Where | Fix | Effort |
|---|---|---|---|---|---|
| F1 | High for public | **UID 1000 baked in.** `useradd --uid 1000` with a bind-mounted `./data`: on a Linux host whose user is not 1000 the app cannot write and `init-db` dies with `PermissionError`. Docker Desktop on macOS hides this (your UID is 501 and it works), so it will never show up for you. | `Dockerfile:27`, `compose.yaml` | `user: "${RUNLOG_UID:-1000}:${RUNLOG_GID:-1000}"` in compose and a README line. | S |
| F2 | Low | **Container hardening is minimal.** Nothing writes outside `/data`. | `compose.yaml` | `read_only: true` with a tmpfs `/tmp`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `init: true`, `stop_grace_period`. | S |
| F3 | Low | **Image hygiene.** Base image unpinned by digest; `pip install uv` in the final image; no OCI labels; the `HEALTHCHECK` is liveness only. | `Dockerfile` | `COPY --from=ghcr.io/astral-sh/uv:0.13.9`, multi-stage, pin the digest (let Renovate move it), add `/readyz` (DB reachable, migrations current, last-sync age). | S |
| F4 | Low | **Settings parsing is hand-rolled** (readable and well tested, so keep it) but `load_settings` repeats one pattern five times, and there is no way to print the effective config. | `config.py:67-125` | Small `_env_int` / `_env_date` helpers, and `runlog config` printing non-secret effective settings. It halves "it doesn't work" issues on a public repo. | S |
| F5 | Low | **Logging is plain text only.** Activity IDs are logged at INFO (not secret). | `logging_setup.py` | Optional `RUNLOG_LOG_FORMAT=json`. | S |

### G. Tooling, CI and tests

| ID | Sev | Finding | Where | Fix | Effort |
|---|---|---|---|---|---|
| G1 | **High** | **There is no CI.** No `.github/`, no pre-commit config. The 1,565 tests only run when you remember to. The plan's "optional gitleaks hook" is still unticked. | repo root | GitHub Actions: ruff check and format, mypy, pytest with `--cov-fail-under=95`, pip-audit, `docker build`, gitleaks. About 30 lines. Add `.pre-commit-config.yaml`. | S |
| G2 | Med | **No type checker.** mypy finds 20 errors, mostly Optional narrowing: `enrichment.py:187,346,353,394,454-459` (`_clean_scale` reuses `low, high` as `str` then `int`), `parse.py:191,263`, `runner.py:127` and `backfill.py:192` (`api_key` is `str | None`), `cli.py:244`, `garmin/fit.py:169`, `zones.py:55`, `personal_api.py:378`, `pack.py:451,751`. None looked like a live bug, but they are exactly where one would hide. | `pyproject.toml` | Fix them, add `[tool.mypy]` (strict for new modules), `py.typed`, and run it in CI. | S |
| G3 | Low | **Lint rules are minimal.** The extra rules found 125 issues: 24 `DTZ011` (A4), 23 `S608` (all safe, but add a reasoned `noqa` or a helper), 16 `PLR0913` (A8), 14 `PLR2004`, 9 long-function warnings (B5), 2 `S101` asserts that vanish under `-O`. The 29 `RUF001` hits are your deliberate en dashes: ignore that rule. | `pyproject.toml:40` | Enable `DTZ, S, SIM, RUF, C4, PT, PERF, RET` and a few `PL`. | S |
| G4 | Low | **The `IN (?, ?, ...)` builder is copy-pasted** about 8 times (`", ".join("?" for _ in ...)`). | `runs.py`, `runner.py`, `export/pack.py` | One `sql.placeholders(n)` helper. It also quiets `S608`. | S |
| G5 | Low | **Test shape.** 34 flat test files; `test_pages.py` is 2,069 lines; many tests assert exact English strings, so a copy edit ripples through hundreds. | `tests/` | Mirror the `src/` layout, keep exact-string assertions in golden files, and add: property tests (`hypothesis`) for rollup and zone invariants (weeks sum to the total, shares sum to 100, boundaries rise); contract tests that replay scrubbed Garmin responses against the adapter; one Playwright smoke test of the three htmx interactions; `mutmut` nightly to automate the 56 hand-made breakages. | M |
| G6 | Low | **Dependency upkeep.** Lock file and Docker base are updated by hand. | | Dependabot or Renovate for `uv.lock`, Docker and Actions. | S |

### H. Public readiness

| ID | Sev | Finding | Fix | Effort |
|---|---|---|---|---|
| H1 | **High** | **Git history holds personal text.** `cd94a33` has race dates, goals and injury history (you accepted this in D29), the commit author metadata carries a work-domain email, and messages such as "Backup" and "Update plan" will read oddly on a CV. History cannot be fixed after it is public. | Publish from a fresh history: an orphan commit, or a short curated sequence of commits that tells the story. Keep this repo private as the archive. | S |
| H2 | **High** | **`docs/PLAN.md` is the main document and should not be.** 555 lines (about 66k tokens): plan, decisions, a verification diary and real figures (yearly distances and run counts, specific run dates, the zone-change dates, a local path `/Users/dean/runlog-backups` at line 367, your key-expiry date at lines 348 and 552). It reads as an agent's session log. 62 code comments point into it. | Split into `docs/ARCHITECTURE.md` (diagram, modules, data flow, invariants), `docs/decisions/` (D1 to D41 as short files; keep the IDs so code comments still resolve), `docs/DEVELOPMENT.md`. Move the diary to your private archive and replace real numbers with synthetic ones. | M |
| H3 | **High** | **No demo.** Nobody can try it without a Garmin key and real runs, and a reviewer will not. | `runlog demo` seeding a synthetic database (reuse `tests/seed.py::make_long_log`), and a compose profile that runs the app on it with no key. Take README screenshots from the demo data (this also avoids publishing screenshots of real Garmin data). | M |
| H4 | Med | **README is written for you.** `git clone <this repository's address>` (line 24), no screenshot, no "what and why", no architecture picture, no disclaimer. | Add what and why, a screenshot, a 60-second demo quick start, a one-page architecture diagram, an unaffiliated-with-Garmin disclaimer and a "personal project, no support" line. | S |
| H5 | Med | **Missing project files.** No `SECURITY.md` (threat model: local only, no login, secrets in `.env`, token cache), `CONTRIBUTING.md` (or "not accepting PRs"), `CHANGELOG.md`, issue templates, third-party notices (htmx 0BSD is there; add the FIT SDK licence and the Apache-2.0 wrapper). `pyproject.toml:7` has `Private :: Do Not Upload` and no authors, URLs or readme. | Add them. Remove the classifier only if you ever publish a package. | S |
| H6 | Low | **`spikes/garmin_probe.py`** (527 lines, "throwaway", Phase 0) is in the tree. `.gitignore` also mentions `tests/fixtures/**`, which does not exist. | Move to `scripts/` with a clear header, or leave it in the private archive. | S |
| H7 | Low | **How it was built.** The prose style of `PLAN.md` will tell a reviewer. A plain one-line statement in the README is better than leaving them to infer it. Your call. | | S |

## 5. Garmin's terms: what I could and could not verify

I looked at Garmin's own pages, not only commentary. Your reading, "I'm not offering the app to
users, each person creates and uses their own key", is the right shape of argument. I could not
confirm that the terms permit it.

**Confirmed, from [Garmin's Personal API FAQ](https://developer.garmin.com/gc-developer-program/personal/personal-faq/):**

* The Personal API is for personal use: an individual building personal applications on their own
  Garmin data with a self-generated key.
* It is "not intended for commercial applications serving multiple end users."
* Keys last 30, 90, 180 days or one year; tokens last 24 hours; no refresh tokens.
* You must accept terms when you create a key.

**Not covered by anything I could read:**

* Whether source code that uses a person's own key may be published or shared as open source. The
  FAQ is silent.
* Whether each user must make their own key (implied, never stated).
* Anything about passing the data to third parties or AI tools.
* The Personal API's own terms. They are shown at key creation and are not linked from the pages.
  Your plan already notes you did not save a copy (D29 and the Phase 0 gate).
* Rate limits.

**Reported but unverified (secondary coverage only):** Garmin revised its Developer Program terms
in October 2026 to restrict forwarding Garmin-sourced data and some AI uses, and that it is unclear
whether personal use is treated differently. The
[Developer API brand guidelines](https://developer.garmin.com/downloads/brand/Garmin-Developer-API-Brand-Guidelines.pdf)
(version dated 30 June 2025, which predates the Personal API) ask apps that show or export
device-sourced data to credit Garmin in the wording of their examples, and give an example of a
product name that is not acceptable because it begins with "Garmin". They are written for the
Developer Program, so whether they bind a Personal API user is open. I could only read the first
page of the PDF.

**What I would do, whatever the answer:**

1. At your next key renewal, read the terms and **save a copy outside the repo**. Re-read them
   before the repo goes public, not after.
2. Publish **code only**. Never publish real Garmin data, raw files or screenshots of your own data
   (H3 gives you synthetic data for that).
3. Do not name anything "Garmin-something". `runlog` is fine.
4. Add the disclaimer (unaffiliated, trademarks belong to Garmin, each user accepts Garmin's terms
   with their own key and is responsible for them) and a one-line "Data source: Garmin device data"
   at the foot of the export (E4). It is cheap insurance against the attribution rule.
5. The "paste into Claude" step sends the user's data to a third party at the user's own hand.
   Say so plainly in the README, and let the user decide.
6. If you want certainty, ask Garmin through the developer program's support channel. This is not
   legal advice.

## 6. Suggested order

**Phase 0: safety net (1 session).** G1 CI and pre-commit, G2 fix the mypy errors, G3 stricter
lint, G6 dependency bot. Nothing changes behaviour, and every later phase is checked by it.

**Phase 1: robustness (1 to 2 sessions).** A1 partial syncs, A2 failure codes, A3 sync heartbeat,
A6 the 403 case, A7 stale-lock clean-up, C4 migration checksum and auto-backup, C2 roles. Migration
0009 carries `failure_code`, `checksum` and `role`. This is the part I would not leave: it is
where data or trust can quietly go wrong.

**Phase 2: structure (3 to 4 sessions, behaviour-preserving, golden tests as the guard).** B7
`AppContext` and the clock (also finishes A4), B2 `ExportRequest`, B1 routers, then B3 and B4 (the
domain / store / web split with an `import-linter` rule), B5 splits. Do B3 and B4 last and
gradually; they are the biggest and the least urgent.

**Phase 3: publish (2 to 3 sessions).** H3 demo mode, H2 docs split, H4 and H5, D1 optional login
and D2, F1 UID and F2 hardening, E1 prompts overlay, E2 decision on units, Section 5 items, then
H1: create the public repo from a fresh history as the very last step.

## 7. Looked at and found fine

So you know it was checked and not skipped:

* Parameterised SQL everywhere; every f-string SQL is built from constants or `?` lists.
* No `|safe`, `innerHTML`, `eval` in templates or the four small static scripts.
* The API key never reaches a log line or `repr` as far as I read; token cache is 0600 and in
  `data/`.
* `RawStore` guards paths by forcing the id through `int()`; the profile file name must be an
  identifier.
* Retries and backoff are bounded; the wrapper's 30 s request timeout applies.
* `update_missing` has a guard against a short Garmin list flagging a fortnight of runs.
* Backup `copy_raw` never follows links, never deletes from the copy, refuses a folder inside
  `data/raw/`, and stops after 20 failures.
* Migrations run in one transaction each and refuse a database newer than the code.
* The Dockerfile installs with `--locked`, runs non-root, and the image excludes `.env` and
  `data/`.
* The sync lock uses `BEGIN IMMEDIATE`, so two starters cannot both win.
* Test isolation: an autouse fixture points every test at a temporary folder and clears the key.

## 8. Decisions for you

1. **Fresh history for the public repo?** I recommend yes (H1).
2. **Login option, or stay loopback-only forever?** I recommend adding it (D1), mainly because the
   repo will be copied by people who change the port mapping.
3. **Support other units and week starts, or declare metric / Monday only?** Either is fine; pick
   before publishing (E2).
4. **Keep hand-written SQL?** I recommend yes, centralised (B4), not an ORM.
5. **Scheduler in the web process, or a separate worker?** Keep as is until you host it (B11).
6. **Where do you want the architecture and decision docs to live** once `PLAN.md` is split (H2)?
