# Working on the code

[← runlog](../README.md)

```bash
uv sync                      # installs Python 3.12 and everything, in .venv
uv run pytest                # the tests, which take about 20 seconds
uv run ruff check . && uv run ruff format --check .
uv run --env-file .env runlog export --last 2      # any command, outside Docker
```

Tests use made-up data and a temporary folder, never your real `data/`. The code is in `src/runlog/`:
`sync/` talks to Garmin and fills the database, `export/` builds the pack, `web/` is the app, and
`db/migrations/` holds the database changes in order. Golden files for the pack are in
`tests/golden/`: if you change its wording on purpose, `UPDATE_GOLDEN=1 uv run pytest
tests/test_golden.py` rewrites them, and `git diff` shows what changed.

The backup program is separate Go code in [`backup/`](../backup/README.md), with its own tests
(`cd backup && go test ./...`, about 20 seconds). Some Python tests run the built program:
`tests/test_backup_contract.py` checks that it and the app agree on the files they share, and a few
others restore with it to check your notes and login come back. They are skipped unless you build
the program and point `RUNLOG_BACKUP_BIN` at it: `backup/README.md` has the two commands.

GitHub Actions runs those same checks from a clean checkout on every push to `main` and every pull
request ([`.github/workflows/tests.yml`](../.github/workflows/tests.yml)): first the Go program
(format, vet, tests, a check for known vulnerabilities, and the build), then the Python app, with the
program the first job built so the tests that need it run. It needs no secrets, and
you can start it by hand from the Actions tab to test any branch. `uv sync --locked` makes it fail
if `uv.lock` is out of date, so run `uv lock` after changing the dependencies in `pyproject.toml`.

Garmin's own libraries are used as dependencies and never copied: the official Personal API wrapper
and Garmin's FIT SDK (which has its own licence). This repository's licence is in
[LICENSE](../LICENSE).
