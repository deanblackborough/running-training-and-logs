import pytest

from fakes import FakeSource, fake_open_source, make_activity, make_full_summary
from fit_factory import lap, make_fit_zip
from runlog.cli import main
from runlog.garmin import GarminAuthError
from runlog.raw_store import RawStore


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Point the CLI at a temporary data folder via the environment, as Docker does."""
    folder = tmp_path / "data"
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(folder))
    return folder


def test_init_db_creates_the_database(data_dir, capsys):
    assert main(["init-db"]) == 0
    assert (data_dir / "runlog.db").exists()
    output = capsys.readouterr().out
    assert "Applied 8 migration(s)" in output
    assert str(data_dir / "runlog.db") in output


def test_init_db_can_be_repeated(data_dir, capsys):
    main(["init-db"])
    capsys.readouterr()
    assert main(["init-db"]) == 0
    assert "already up to date" in capsys.readouterr().out


def test_a_settings_problem_stops_the_command_with_a_message(data_dir, monkeypatch, capsys):
    monkeypatch.setenv("RUNLOG_LOG_LEVEL", "LOUD")
    assert main(["init-db"]) == 2
    assert "RUNLOG_LOG_LEVEL" in capsys.readouterr().err
    assert not data_dir.exists()  # nothing was created


def test_a_command_is_required():
    with pytest.raises(SystemExit) as stopped:
        main([])
    assert stopped.value.code == 2


# ---------------------------------------------------------------- fetch


@pytest.fixture
def fake_garmin(monkeypatch, data_dir):
    """Make `runlog fetch` use a fake Garmin source instead of the real one.

    Returns the fake source, plus a list that records how open_source was called.
    """
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "made-up-key")
    source = FakeSource(activities=[make_activity(11), make_activity(22)])
    opened = []

    def open_fake(api_key, token_file, **kwargs):
        opened.append((api_key, token_file, kwargs))
        return fake_open_source(source)

    monkeypatch.setattr("runlog.garmin.open_source", open_fake)
    source.opened = opened
    return source


def test_fetch_saves_raw_files_and_reports(fake_garmin, data_dir, capsys):
    assert main(["fetch", "--days", "7"]) == 0
    assert (data_dir / "raw" / "activities" / "11" / "original.zip").exists()
    assert (data_dir / "raw" / "activities" / "22" / "detail.json").exists()
    output = capsys.readouterr().out
    assert "2 listed, 2 new" in output
    assert "made-up-key" not in output  # the key is never printed


def test_fetch_uses_the_key_the_token_file_and_the_throttle_from_settings(
    fake_garmin, data_dir, monkeypatch
):
    monkeypatch.setenv("RUNLOG_GARMIN_THROTTLE_SECONDS", "0.5")
    main(["fetch"])
    api_key, token_file, kwargs = fake_garmin.opened[0]
    assert api_key == "made-up-key"
    assert token_file == data_dir / "bearer-token.json"
    assert kwargs == {"throttle_s": 0.5}


def test_fetch_defaults_to_56_days(fake_garmin):
    main(["fetch"])
    start, end = fake_garmin.listed_window
    assert (end - start).days == 55


def test_fetch_without_a_key_explains_what_to_do(data_dir, monkeypatch, capsys):
    monkeypatch.delenv("GARMIN_PERSONAL_API_KEY", raising=False)
    assert main(["fetch"]) == 2
    assert "GARMIN_PERSONAL_API_KEY" in capsys.readouterr().err
    assert not data_dir.exists()


def test_fetch_rejects_a_silly_number_of_days(fake_garmin, capsys):
    assert main(["fetch", "--days", "0"]) == 2
    assert "at least 1" in capsys.readouterr().err


def test_fetch_exits_with_an_error_when_some_downloads_failed(fake_garmin, capsys):
    fake_garmin.detail_fails = {11}
    assert main(["fetch"]) == 1
    assert "Problem: activity 11 detail" in capsys.readouterr().err


def test_fetch_reports_an_authentication_failure_plainly(data_dir, monkeypatch, capsys):
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "made-up-key")

    def refuse(*args, **kwargs):
        raise GarminAuthError("Garmin did not accept the API key (HTTP 401).")

    monkeypatch.setattr("runlog.garmin.open_source", refuse)
    assert main(["fetch"]) == 1
    error = capsys.readouterr().err
    assert "Fetch stopped: Garmin did not accept the API key" in error
    assert "made-up-key" not in error


# ---------------------------------------------------------------- parse


@pytest.fixture
def raw_run(data_dir):
    """A made-up run saved in the raw store of the temporary data folder."""
    store = RawStore(data_dir / "raw")
    store.save_activity_summary(11, make_full_summary(11))
    store.save_activity_detail(11, {"activityId": 11, "summaryDTO": {}})
    store.save_activity_file(11, make_fit_zip([lap(), lap(distance=9.0, trigger="session_end")]))
    return store


def test_parse_creates_the_database_by_itself_and_fills_it(raw_run, data_dir, capsys):
    assert main(["parse"]) == 0  # no init-db first: parse sets the database up
    output = capsys.readouterr().out
    assert "Activities: 1 parsed (1 runs; laps read for 1, 0 had no file)" in output

    from runlog.config import load_settings
    from runlog.db import connect

    conn = connect(load_settings().db_path)
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0] == 2
    conn.close()


def test_parse_can_be_repeated_without_duplicates(raw_run, data_dir):
    from runlog.config import load_settings
    from runlog.db import connect

    assert main(["parse"]) == 0
    assert main(["parse"]) == 0
    conn = connect(load_settings().db_path)
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0] == 2
    conn.close()


def test_parse_exits_with_an_error_when_something_could_not_be_parsed(raw_run, data_dir, capsys):
    raw_run.save_activity_summary(22, make_full_summary(22, startTimeGMT=None))
    assert main(["parse"]) == 1
    assert "Problem: activity 22" in capsys.readouterr().err


def test_parse_with_nothing_to_parse_is_fine(data_dir, capsys):
    assert main(["parse"]) == 0
    assert "Activities: 0 parsed" in capsys.readouterr().out


# ---------------------------------------------------------------- export


def recent(days_ago=2):
    from datetime import date, timedelta

    return (date.today() - timedelta(days=days_ago)).isoformat()


@pytest.fixture
def logged(conn):
    """A database with one recent run that has ratings."""
    import seed

    seed.add_run(conn, 1, recent())
    seed.save(conn, 1, "feel", num=3)
    seed.save(conn, 1, "back", num=2, note="from km 5")
    return conn


def test_export_prints_the_pack_as_markdown(logged, capsys):
    assert main(["export"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Training pack:") and "feel 3 · back 2 (from km 5)" in out
    assert "Sandwell" not in out


def test_export_can_print_json(logged, capsys):
    import json

    assert main(["export", "--format", "json", "--weeks", "4"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["selection"] == {"kind": "weeks", "label": "last 4 weeks"}
    # --weeks is a rolling window of 28 days ending today, so it touches four Monday-to-Sunday
    # weeks only on a Sunday and five on every other day (the first one is partial).
    from datetime import date, timedelta

    from runlog.rollups import monday_of

    today = date.today()
    touched = (monday_of(today) - monday_of(today - timedelta(days=27))).days // 7 + 1
    assert len(data["weeks"]) == touched
    assert sum(len(week["runs"]) for week in data["weeks"]) == 1


def test_export_with_no_choice_is_the_last_eight_weeks(logged, capsys):
    assert main(["export"]) == 0
    assert "(last 8 weeks)" in capsys.readouterr().out.splitlines()[0]


def test_export_can_give_just_the_last_run(logged, capsys):
    import seed

    seed.add_run(logged, 2, recent(5), distance=5000.0)  # an older, shorter run
    assert main(["export", "--last", "1"]) == 0
    out = capsys.readouterr().out
    assert "(last run)" in out.splitlines()[0]
    assert "8.00 km" in out and "5.00 km" not in out  # only the most recent run


def test_export_can_give_the_last_few_runs(logged, capsys):
    import seed

    seed.add_run(logged, 2, recent(5), distance=5000.0)
    seed.add_run(logged, 3, recent(9), distance=6000.0)
    assert main(["export", "--last", "2"]) == 0
    out = capsys.readouterr().out
    assert "(last 2 runs)" in out.splitlines()[0]
    assert "8.00 km" in out and "5.00 km" in out and "6.00 km" not in out


def test_export_can_give_everything_since_a_date(logged, capsys):
    import seed

    seed.add_run(logged, 2, recent(20), distance=5000.0)
    assert main(["export", "--since", recent(10)]) == 0
    out = capsys.readouterr().out
    assert f"(since {recent(10)})" in out.splitlines()[0]
    assert "8.00 km" in out and "5.00 km" not in out


def test_export_can_put_a_request_in_front(logged, capsys):
    assert main(["export", "--prompt", "analysis"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("I'm sharing a data pack") and "\n---\n\n# Training pack:" in out


def test_export_can_write_to_a_file(logged, tmp_path, capsys):
    target = tmp_path / "pack.md"
    assert main(["export", "--output", str(target)]) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and f"Wrote {target}" in captured.err
    assert target.read_text(encoding="utf-8").startswith("# Training pack:")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--weeks", "0"], "--weeks must be from 1 to 104"),
        (["--weeks", "105"], "--weeks must be from 1 to 104"),
        (["--last", "0"], "--last must be from 1 to 500"),
        (["--last", "501"], "--last must be from 1 to 500"),
        (["--since", "2999-01-01"], "--since must not be in the future"),
        (["--since", "2000-01-01"], "--since must be within the last 104 weeks"),
        (["--format", "json", "--prompt", "analysis"], "only works with the Markdown format"),
        (["--prompt", "nope"], "There is no prompt called 'nope'"),
    ],
)
def test_export_refuses_bad_options(logged, capsys, args, message):
    assert main(["export", *args]) == 2
    captured = capsys.readouterr()
    assert message in captured.err and captured.out == ""


@pytest.mark.parametrize(
    "args",
    [
        ["--last", "2", "--weeks", "4"],
        ["--weeks", "4", "--since", "2026-11-01"],
        ["--last", "1", "--since", "2026-11-01"],
    ],  # fmt: skip
)
def test_export_takes_only_one_of_last_weeks_and_since(logged, capsys, args):
    with pytest.raises(SystemExit) as stopped:
        main(["export", *args])
    assert stopped.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["yesterday", "2026-13-01", "01/11/2026", ""])
def test_export_since_must_be_a_real_date(logged, capsys, bad):
    with pytest.raises(SystemExit) as stopped:
        main(["export", "--since", bad])
    assert stopped.value.code == 2
    assert "is not a date like 2026-11-01" in capsys.readouterr().err


def test_export_without_a_database_says_what_to_do(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "empty"))
    assert main(["export"]) == 1
    assert "runlog init-db" in capsys.readouterr().err
    assert not (tmp_path / "empty").exists()  # and it didn't create one


def test_export_on_a_database_that_needs_updating_says_so(logged, capsys):
    logged.execute("DELETE FROM schema_migrations WHERE version = '0004_zones_and_run_walk'")
    logged.commit()
    assert main(["export"]) == 1
    assert "needs updating" in capsys.readouterr().err
