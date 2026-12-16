"""The notices at the top of every page, and the not-on-Garmin marks (plan M7)."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from runlog import notices
from runlog.cli import main
from runlog.config import load_settings
from runlog.notices import STALE_AFTER, Notice, collect, key_notice
from runlog.sync import runner
from runlog.web.app import create_app
from seed import add_run
from sync_helpers import add_sync, source_with, summary

TODAY = date(2026, 11, 22)
NOW = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)


def with_env(settings, **extra):
    """Settings for the same data folder, with a made-up key and these extra variables."""
    env = {
        "RUNLOG_DATA_DIR": str(settings.data_dir),
        "GARMIN_PERSONAL_API_KEY": "made-up-key",
        **extra,
    }
    return load_settings(env)


def expiring(settings, days_from_today, today=TODAY):
    return with_env(
        settings, GARMIN_KEY_EXPIRES=(today + timedelta(days=days_from_today)).isoformat()
    )


def kinds(found):
    return [notice.kind for notice in found]


# ---------------------------------------------------------------- the key running out


def test_no_expiry_date_means_nothing_to_warn_about(settings):
    assert key_notice(with_env(settings), TODAY) is None


@pytest.mark.parametrize("days", [15, 30, 365])
def test_a_key_with_more_than_two_weeks_left_gets_no_warning(settings, days):
    assert key_notice(expiring(settings, days), TODAY) is None


def test_two_weeks_before_it_expires_a_warning_starts(settings):
    notice = key_notice(expiring(settings, 14), TODAY)
    assert (notice.kind, notice.level) == ("key", "warn")
    assert "expires in 14 days (Sun 6 Dec 2026)" in notice.text


@pytest.mark.parametrize(
    ("days", "when"), [(7, "in 7 days"), (2, "in 2 days"), (1, "tomorrow"), (0, "today")]
)
def test_the_warning_says_how_soon(settings, days, when):
    notice = key_notice(expiring(settings, days), TODAY)
    assert notice.level == "warn" and f"expires {when} (" in notice.text


def test_an_expired_key_is_an_error(settings):
    notice = key_notice(expiring(settings, -1), TODAY)
    assert (notice.kind, notice.level) == ("key", "error")
    assert "expired on Sat 21 Nov 2026, so syncing will fail" in notice.text


def test_the_warning_says_how_to_renew_it(settings):
    text = key_notice(expiring(settings, 3), TODAY).text
    for word in (
        "Garmin Connect settings",
        "GARMIN_PERSONAL_API_KEY",
        "GARMIN_KEY_EXPIRES",
        "restart",
    ):
        assert word in text, word


# ---------------------------------------------------------------- a failed or out-of-date sync


def test_without_a_key_there_are_no_notices_at_all(conn, settings):
    expired = load_settings(
        {"RUNLOG_DATA_DIR": str(settings.data_dir), "GARMIN_KEY_EXPIRES": "2020-01-01"}
    )
    add_sync(conn, NOW - timedelta(days=9), "failed", message="x")
    assert collect(expired, today=TODAY, now=NOW) == []


def test_a_failed_sync_is_an_error_that_says_why_and_when_the_last_good_one_was(conn, keyed, utc):
    add_sync(conn, datetime(2026, 11, 20, 8, 0, tzinfo=UTC), "ok")
    add_sync(
        conn, datetime(2026, 11, 22, 6, 0, tzinfo=UTC), "failed", message="Garmin refused the key."
    )
    (notice,) = collect(keyed, today=TODAY, now=NOW)
    assert (notice.kind, notice.level) == ("failed", "error")
    assert notice.text == (
        "The last sync failed (Sun 22 Nov, 06:00): Garmin refused the key. "
        "The last good sync was Fri 20 Nov, 08:00."
    )


def test_a_failed_sync_with_no_good_one_before_it_says_so(conn, keyed, utc):
    add_sync(
        conn, datetime(2026, 11, 22, 6, 0, tzinfo=UTC), "failed", message="Garmin refused the key."
    )
    (notice,) = collect(keyed, today=TODAY, now=NOW)
    assert notice.text.endswith("There has not been a good sync yet.")


def test_the_notice_goes_when_the_next_sync_works(conn, keyed, utc):
    add_sync(
        conn, datetime(2026, 11, 22, 6, 0, tzinfo=UTC), "failed", message="Garmin refused the key."
    )
    add_sync(conn, datetime(2026, 11, 22, 6, 30, tzinfo=UTC), "ok")
    assert collect(keyed, today=TODAY, now=NOW) == []


def test_data_not_synced_for_over_thirty_six_hours_is_out_of_date(conn, keyed, utc):
    add_sync(conn, NOW - timedelta(hours=37), "ok")
    (notice,) = collect(keyed, today=TODAY, now=NOW)
    assert (notice.kind, notice.level) == ("stale", "warn")
    assert (
        "may be out of date: the last good sync was 37 hours ago (Fri 20 Nov, 23:00)" in notice.text
    )
    assert "every day at 06:00 while the app is running, or press Sync now" in notice.text


def test_it_counts_in_days_from_two_days_on(conn, keyed, utc):
    add_sync(conn, NOW - timedelta(days=5, hours=3), "ok")
    (notice,) = collect(keyed, today=TODAY, now=NOW)
    assert "the last good sync was 5 days ago" in notice.text


def test_thirty_six_hours_exactly_is_not_yet_out_of_date(conn, keyed, utc):
    add_sync(conn, NOW - STALE_AFTER, "ok")
    assert collect(keyed, today=TODAY, now=NOW) == []
    conn.execute("DELETE FROM sync_runs")
    add_sync(conn, NOW - STALE_AFTER - timedelta(seconds=1), "ok")
    assert kinds(collect(keyed, today=TODAY, now=NOW)) == ["stale"]


def test_a_backfill_counts_as_a_good_sync_for_freshness(conn, keyed, utc):
    add_sync(conn, NOW - timedelta(days=5), "ok")
    add_sync(conn, NOW - timedelta(hours=2), "ok", kind="backfill")
    assert collect(keyed, today=TODAY, now=NOW) == []


def test_with_the_daily_sync_off_it_says_to_press_sync_now(conn, settings, utc):
    off = with_env(settings, RUNLOG_SYNC_TIME="off")
    add_sync(conn, NOW - timedelta(days=3), "ok")
    (notice,) = collect(off, today=TODAY, now=NOW)
    assert notice.text.endswith("Press Sync now to bring it up to date.")
    assert "every day" not in notice.text


def test_a_new_install_that_has_never_synced_shows_nothing(conn, keyed):
    assert collect(keyed, today=TODAY, now=NOW) == []


def test_a_sync_that_is_still_running_is_neither_failed_nor_old(conn, keyed):
    runner.begin_run(conn)
    assert collect(keyed, today=TODAY, now=NOW) == []


def test_a_failure_is_shown_instead_of_the_out_of_date_notice_not_as_well_as_it(conn, keyed, utc):
    add_sync(conn, NOW - timedelta(days=4), "ok")
    add_sync(conn, NOW - timedelta(hours=1), "failed", message="Garmin refused the key.")
    assert kinds(collect(keyed, today=TODAY, now=NOW)) == ["failed"]


def test_the_most_urgent_notices_come_first(conn, settings, utc):
    keyed = expiring(settings, 5)  # a warning
    add_sync(
        conn, NOW - timedelta(hours=1), "failed", message="Garmin refused the key."
    )  # an error
    assert [(n.kind, n.level) for n in collect(keyed, today=TODAY, now=NOW)] == [
        ("failed", "error"),
        ("key", "warn"),
    ]


def test_without_a_database_only_the_key_is_judged(settings):
    nothing = with_env(
        settings.__class__(
            data_dir=settings.data_dir / "elsewhere", log_level="INFO", allowed_hosts=()
        ),
        GARMIN_KEY_EXPIRES="2026-11-25",
    )
    assert kinds(collect(nothing, today=TODAY, now=NOW)) == ["key"]


def test_a_notice_that_cannot_be_worked_out_never_takes_the_page_down(conn, settings, monkeypatch):
    def boom(_conn):
        raise RuntimeError("a surprise")

    monkeypatch.setattr(runner, "latest_runs", boom)
    assert kinds(collect(expiring(settings, 3), today=TODAY, now=NOW)) == [
        "key"
    ]  # the rest survives


# ---------------------------------------------------------------- on the pages


def client_for(settings):
    return TestClient(create_app(settings), base_url="http://localhost")


def paragraphs(text):
    region = re.search(r'<div class="notices"[^>]*>(.*?)</div>', text, re.S)
    return (
        []
        if region is None
        else re.findall(r'<p class="notice (\w+)">(.*?)</p>', region.group(1), re.S)
    )


def real_expiring(settings, days):
    return expiring(settings, days, today=date.today())


def test_a_notice_shows_at_the_top_of_every_page(conn, settings):
    add_run(conn, 1, "2026-11-20")
    client = client_for(real_expiring(settings, 5))
    for path in ("/settings", "/export", "/export/data", "/types", "/activities/1", "/missing"):
        found = paragraphs(client.get(path).text)
        assert (
            len(found) == 1
            and found[0][0] == "warn"
            and "Your Garmin key expires in 5 days" in found[0][1]
        ), path


def test_the_notices_come_before_the_page_itself(conn, settings):
    text = client_for(real_expiring(settings, 5)).get("/settings").text
    assert text.index('class="notices"') < text.index("<h1>Settings</h1>")


def test_there_is_no_notice_region_when_there_is_nothing_to_say(conn, settings):
    assert 'class="notices"' not in client_for(real_expiring(settings, 100)).get("/settings").text
    assert 'class="notices"' not in client_for(settings).get("/settings").text  # no key at all


def test_a_failed_sync_shows_on_other_pages_but_not_on_the_main_page_whose_box_says_it(conn, keyed):
    add_run(conn, 1, "2026-11-20")
    add_sync(
        conn, datetime.now(UTC) - timedelta(hours=1), "failed", message="Garmin refused the key."
    )
    client = client_for(keyed)
    assert [level for level, _ in paragraphs(client.get("/settings").text)] == ["error"]
    main_page = client.get("/").text
    assert paragraphs(main_page) == []  # the notice is left to the Sync now box
    assert "Sync failed" in main_page and "Garmin refused the key." in main_page


def test_the_key_and_out_of_date_notices_do_show_on_the_main_page(conn, settings):
    add_run(conn, 1, "2026-11-20")
    keyed = real_expiring(settings, 3)
    add_sync(conn, datetime.now(UTC) - timedelta(days=3), "ok")
    shown = [text for _, text in paragraphs(client_for(keyed).get("/").text)]
    assert any("Your Garmin key expires in 3 days" in text for text in shown)
    assert any("may be out of date" in text for text in shown)


def test_what_a_failure_says_is_shown_as_plain_text_never_as_markup(conn, keyed):
    add_sync(
        conn,
        datetime.now(UTC) - timedelta(hours=1),
        "failed",
        message="<b>boom</b> & <script>x</script>",
    )
    text = client_for(keyed).get("/settings").text
    assert "<b>boom</b>" not in text and "&lt;b&gt;boom&lt;/b&gt;" in text
    assert "<script>x</script>" not in text


def test_the_notices_are_styled_for_light_and_dark(conn, settings):
    css = client_for(settings).get("/static/app.css").text
    assert ".notice.warn" in css and ".notice.error" in css and ".notices {" in css


# ---------------------------------------------------------------- Settings says what it knows


def settings_text(settings):
    text = client_for(settings).get("/settings").text
    return re.sub(
        r"\s+",
        " ",
        re.sub(r"<[^>]+>", " ", re.search(r'id="garmin-status">(.*?)</ul>', text, re.S).group(1)),
    )


def test_settings_says_when_there_is_no_key(conn, settings):
    text = settings_text(settings)
    assert "No Garmin key is set" in text and "can't sync by itself without a key" in text


def test_settings_asks_for_an_expiry_date_when_there_is_none(conn, settings):
    text = settings_text(with_env(settings))
    assert "A Garmin key is set." in text
    assert (
        "No expiry date is set, so the app can't warn you" in text
        and "GARMIN_KEY_EXPIRES=YYYY-MM-DD" in text
    )


def test_settings_shows_the_expiry_and_the_daily_sync(conn, settings):
    text = settings_text(real_expiring(settings, 100))
    assert "The key expires on" in text and "(100 days from now)" in text
    assert "syncs by itself when it starts and every day at 06:00" in text


def test_settings_says_when_the_key_has_expired(conn, settings):
    assert "(3 days ago)" in settings_text(real_expiring(settings, -3))
    assert "(1 day from now)" in settings_text(real_expiring(settings, 1))


def test_settings_says_when_the_daily_sync_is_off(conn, settings):
    off = with_env(settings, RUNLOG_SYNC_TIME="off", GARMIN_KEY_EXPIRES="2999-01-01")
    assert "Syncing by itself is off (RUNLOG_SYNC_TIME=off)" in settings_text(off)


def test_settings_shows_a_different_time_when_it_is_set(conn, settings):
    assert "every day at 07:45" in settings_text(with_env(settings, RUNLOG_SYNC_TIME="7:45"))


# ---------------------------------------------------------------- activities Garmin stopped listing


def test_a_run_garmin_no_longer_lists_says_so_on_its_page_and_in_the_list(conn, settings):
    add_run(conn, 1, "2026-11-20")
    add_run(conn, 2, "2026-11-21")
    conn.execute(
        "UPDATE activities SET missing_from_garmin_at = '2026-11-22T09:30:00Z'"
        " WHERE garmin_activity_id = 1"
    )
    conn.commit()
    client = client_for(settings)
    page = client.get("/activities/1").text
    assert "Garmin no longer lists this activity (noticed Sun 22 Nov" in page
    assert "It is kept here, with everything you wrote." in page
    assert "Garmin no longer lists" not in client.get("/activities/2").text
    # In the list only the flagged run has the mark.
    cards = re.findall(
        r'<li class="run[^"]*">.*?<a href="/activities/(\d+)">(.*?)</li>',
        client.get("/runs").text,
        re.S,
    )
    assert {int(activity_id): "not on Garmin" in body for activity_id, body in cards} == {
        1: True,
        2: False,
    }


def test_a_flagged_run_keeps_its_notes_and_can_still_be_edited(conn, settings):
    add_run(conn, 1, "2026-11-20")
    conn.execute(
        "UPDATE activities SET missing_from_garmin_at = '2026-11-22T09:30:00Z' WHERE garmin_activity_id = 1"
    )
    conn.commit()
    client = client_for(settings)
    notes = conn.execute("SELECT id FROM enrichment_types WHERE key = 'notes'").fetchone()["id"]
    answer = client.post(
        "/activities/1/enrichments", data={f"type_{notes}": "kept"}, follow_redirects=False
    )
    assert answer.status_code in (200, 303)
    assert "Garmin no longer lists this activity" in client.get("/activities/1").text


# ---------------------------------------------------------------- the command


def test_the_sync_command_repeats_the_expiry_warning_on_stderr(
    conn, settings, garmin, monkeypatch, capsys
):
    soon = (date.today() + timedelta(days=4)).isoformat()
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "made-up-key")
    monkeypatch.setenv("GARMIN_KEY_EXPIRES", soon)
    garmin(source_with(summary(11, day=date.today())))
    assert main(["sync"]) == 0
    captured = capsys.readouterr()
    assert "1 new run" in captured.out and "Your Garmin key expires in 4 days" in captured.err
    assert "Your Garmin key" not in captured.out


def test_the_sync_command_says_nothing_about_the_key_when_it_is_far_off(
    conn, settings, garmin, monkeypatch, capsys
):
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "made-up-key")
    monkeypatch.setenv("GARMIN_KEY_EXPIRES", (date.today() + timedelta(days=200)).isoformat())
    garmin(source_with(summary(11, day=date.today())))
    assert main(["sync"]) == 0
    assert "Garmin key" not in capsys.readouterr().err


def test_a_notice_is_just_text_and_a_level():
    assert Notice("key", "warn", "x") == Notice("key", "warn", "x")
    assert notices.KEY_WARNING_DAYS == 14 and STALE_AFTER == timedelta(hours=36)


# ---------------------------------------------------------------- backups (plan M9)


def make_backup(folder, age):
    """A backup file made `age` before NOW. Only its name matters to the notices."""
    folder.mkdir(parents=True, exist_ok=True)
    moment = NOW - age
    (folder / f"runlog-{moment:%Y%m%d-%H%M%S}.db").write_text("x", encoding="utf-8")


def second_folder(settings, folder):
    return load_settings(
        {"RUNLOG_DATA_DIR": str(settings.data_dir), "RUNLOG_BACKUP_COPY_DIR": str(folder)}
    )


def test_an_install_with_no_backup_yet_shows_nothing(conn, settings):
    assert collect(settings, today=TODAY, now=NOW) == []


def test_a_recent_backup_shows_nothing(conn, settings):
    make_backup(settings.backup_dir, timedelta(hours=20))
    assert collect(settings, today=TODAY, now=NOW) == []


def test_a_backup_a_day_and_a_half_old_is_still_fine(conn, settings):
    """A daily backup plus a day of slack: it is only worth a warning after two days."""
    make_backup(settings.backup_dir, timedelta(hours=30))
    assert collect(settings, today=TODAY, now=NOW) == []


def test_a_backup_over_two_days_old_is_a_warning_even_without_a_garmin_key(conn, settings):
    make_backup(settings.backup_dir, timedelta(days=3, hours=2))
    (notice,) = collect(settings, today=TODAY, now=NOW)
    assert (notice.kind, notice.level) == ("backup", "warn")
    assert notice.text.startswith("Your newest backup is 3 days ago (Thu 19 Nov, 10:00).")
    assert "every day at 06:30 while it is running" in notice.text
    assert "run `runlog backup` to make one now" in notice.text


def test_forty_eight_hours_exactly_is_not_yet_old(conn, settings):
    make_backup(settings.backup_dir, notices.BACKUP_STALE_AFTER)
    assert collect(settings, today=TODAY, now=NOW) == []
    for old in settings.backup_dir.iterdir():
        old.unlink()
    make_backup(settings.backup_dir, notices.BACKUP_STALE_AFTER + timedelta(seconds=1))
    assert kinds(collect(settings, today=TODAY, now=NOW)) == ["backup"]


def test_it_says_nothing_when_the_daily_backup_is_turned_off(conn, settings):
    make_backup(settings.backup_dir, timedelta(days=30))
    off = load_settings({"RUNLOG_DATA_DIR": str(settings.data_dir), "RUNLOG_BACKUP_TIME": "off"})
    assert collect(off, today=TODAY, now=NOW) == []


def test_the_backup_check_itself_says_nothing_when_the_daily_backup_is_off(conn, settings):
    """Straight to the check, so a mistake in it can't hide behind the notices catching errors."""
    make_backup(settings.backup_dir, timedelta(days=30))
    off = load_settings({"RUNLOG_DATA_DIR": str(settings.data_dir), "RUNLOG_BACKUP_TIME": "off"})
    assert notices.backup_notices(off, NOW) == []
    assert kinds(notices.backup_notices(settings, NOW)) == ["backup"]  # and it does speak when on


def test_a_second_folder_that_has_nothing_in_it_is_a_warning(conn, settings, tmp_path):
    make_backup(settings.backup_dir, timedelta(hours=5))
    (notice,) = collect(second_folder(settings, tmp_path / "second"), today=TODAY, now=NOW)
    assert notice.kind == "backup"
    assert notice.text.startswith(
        "Your backups are not reaching the second folder: there is none there yet."
    )
    assert "Is the disk or share it is on connected?" in notice.text


def test_a_second_folder_whose_newest_backup_is_old_says_how_old(conn, settings, tmp_path):
    make_backup(settings.backup_dir, timedelta(hours=5))
    make_backup(tmp_path / "second", timedelta(days=4))
    (notice,) = collect(second_folder(settings, tmp_path / "second"), today=TODAY, now=NOW)
    assert "not reaching the second folder: the newest is 4 days ago." in notice.text


def test_a_second_folder_that_is_keeping_up_shows_nothing(conn, settings, tmp_path):
    make_backup(settings.backup_dir, timedelta(hours=5))
    make_backup(tmp_path / "second", timedelta(hours=5))
    assert collect(second_folder(settings, tmp_path / "second"), today=TODAY, now=NOW) == []


def test_both_folders_can_be_out_of_date_at_once(conn, settings, tmp_path):
    make_backup(settings.backup_dir, timedelta(days=5))
    make_backup(tmp_path / "second", timedelta(days=5))
    found = collect(second_folder(settings, tmp_path / "second"), today=TODAY, now=NOW)
    assert kinds(found) == ["backup", "backup"]


def test_a_failed_sync_is_listed_before_a_backup_warning(conn, keyed, utc):
    add_sync(conn, NOW - timedelta(hours=1), "failed", message="Garmin refused the key.")
    make_backup(keyed.backup_dir, timedelta(days=4))
    assert kinds(collect(keyed, today=TODAY, now=NOW)) == ["failed", "backup"]  # errors come first


def test_a_backups_folder_that_cannot_be_read_does_not_take_the_notices_down(conn, settings):
    settings.backup_dir.parent.mkdir(parents=True, exist_ok=True)
    settings.backup_dir.write_text("a file where the folder should be", encoding="utf-8")
    assert collect(settings, today=TODAY, now=NOW) == []


def test_the_warning_is_at_the_top_of_every_page(conn, settings):
    make_backup(settings.backup_dir, timedelta(days=9))
    page = client_for(settings).get("/").text  # the page uses the real clock: the age is large
    assert "Your newest backup is" in page and 'class="notice' in page


def backup_text(settings):
    text = client_for(settings).get("/settings").text
    section = re.search(r'id="backup-status">(.*?)</ul>', text, re.S).group(1)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", section))


def test_settings_says_when_there_has_been_no_backup_and_that_there_is_no_second_folder(
    conn, settings
):
    text = backup_text(settings)
    assert "backs up your database by itself every day at 06:30" in text
    assert "It keeps the newest 14." in text
    assert (
        "No backup has been made yet. The app makes the first one shortly after it starts." in text
    )
    assert "No second folder is set, so your backups only exist on this computer" in text
    assert "see docs/backups.md" in text


def test_settings_says_when_the_newest_backup_was_made_and_how_many_there_are(conn, settings):
    make_backup(settings.backup_dir, timedelta(hours=5))
    make_backup(settings.backup_dir, timedelta(days=1, hours=5))
    text = backup_text(settings)
    assert "The newest backup was made " in text and "There are 2 in the backups folder." in text
    assert "No backup has been made yet" not in text


def test_settings_says_what_the_second_folder_holds(conn, settings, tmp_path):
    second = second_folder(settings, tmp_path / "second")
    assert "Nothing has reached it yet." in backup_text(second)
    make_backup(tmp_path / "second", timedelta(hours=3))
    text = backup_text(second)
    assert (
        "A second folder is set: each backup also goes there, with a copy of the raw Garmin" in text
    )
    assert "The newest backup there was made " in text and "No second folder is set" not in text


def test_settings_says_when_the_daily_backup_is_off(conn, settings):
    off = load_settings({"RUNLOG_DATA_DIR": str(settings.data_dir), "RUNLOG_BACKUP_TIME": "off"})
    text = backup_text(off)
    assert (
        "Backing up by itself is off (RUNLOG_BACKUP_TIME=off). Only runlog backup makes one."
        in text
    )
    assert "shortly after it starts" not in text


# ---------------------------------------------------------------- the backup service's backups


def service_settings(settings, folder, **extra):
    """Settings for the same data folder, reading the backup service's folder."""
    return load_settings(
        {"RUNLOG_DATA_DIR": str(settings.data_dir), "RUNLOG_BACKUPS_DIR": str(folder), **extra}
    )


def write_status(folder, **fields):
    """A status.json like the one the service writes after a good run, with these changes."""
    import json

    folder.mkdir(parents=True, exist_ok=True)
    status = {
        "schema": 1,
        "finished": f"{NOW - timedelta(hours=5):%Y-%m-%dT%H:%M:%SZ}",
        "ok": True,
        "backup": "runlog-x.db",
        "rows": {"activities": 10},
        "raw": {"copied": 0, "unchanged": 3, "failed": 0},
        "warnings": [],
        "problems": [],
        **fields,
    }
    (folder / "status.json").write_text(json.dumps(status), encoding="utf-8")


def service_folder(tmp_path, *, age=timedelta(hours=5), **status):
    """A service folder with a backup made `age` ago and a status.json."""
    folder = tmp_path / "backups"
    make_backup(folder, age)
    write_status(folder, **status)
    return folder


def test_a_service_folder_with_nothing_in_it_yet_shows_nothing(conn, settings, tmp_path):
    for folder in (tmp_path / "not-there", tmp_path):
        assert collect(service_settings(settings, folder), today=TODAY, now=NOW) == []


def test_recent_backups_and_a_good_status_show_nothing(conn, settings, tmp_path):
    found = collect(service_settings(settings, service_folder(tmp_path)), today=TODAY, now=NOW)
    assert found == []


def test_a_service_whose_newest_backup_is_over_two_days_old_is_a_warning(conn, settings, tmp_path):
    folder = service_folder(tmp_path, age=timedelta(days=3, hours=2))
    (notice,) = collect(service_settings(settings, folder), today=TODAY, now=NOW)
    assert (notice.kind, notice.level) == ("backup", "warn")
    assert notice.text.startswith("Your newest backup is 3 days ago (Thu 19 Nov, 10:00).")
    assert "The backup service makes one every day" in notice.text
    assert "docker compose logs backup" in notice.text
    assert "runlog backup" not in notice.text  # that command is the app's own, not the service's


def test_the_service_is_watched_even_when_the_apps_own_backup_is_off(conn, settings, tmp_path):
    folder = service_folder(tmp_path, age=timedelta(days=5))
    watched = service_settings(settings, folder, RUNLOG_BACKUP_TIME="off")
    assert kinds(collect(watched, today=TODAY, now=NOW)) == ["backup"]


def test_the_apps_own_backups_are_ignored_when_the_service_is_the_one_watched(
    conn, settings, tmp_path
):
    make_backup(settings.backup_dir, timedelta(days=9))  # the app's own is old...
    folder = service_folder(tmp_path)  # ...and the service's is fine
    watched = service_settings(settings, folder, RUNLOG_BACKUP_COPY_DIR=str(tmp_path / "nowhere"))
    assert collect(watched, today=TODAY, now=NOW) == []


def test_without_the_services_folder_the_apps_own_backups_are_watched_as_before(
    conn, settings, tmp_path
):
    make_backup(settings.backup_dir, timedelta(days=9))
    assert settings.backups_dir is None
    (notice,) = collect(settings, today=TODAY, now=NOW)
    assert "runlog backup" in notice.text


def test_a_failed_run_is_an_error_that_says_why_and_when(conn, settings, tmp_path):
    folder = service_folder(
        tmp_path,
        ok=False,
        problems=["There is no database at /data/runlog.db. Run `runlog init-db`."],
    )
    (notice,) = collect(service_settings(settings, folder), today=TODAY, now=NOW)
    assert (notice.kind, notice.level) == ("backup", "error")
    assert notice.text == (
        "The last backup failed (Sun 22 Nov, 07:00): "
        "There is no database at /data/runlog.db. Run `runlog init-db`."
    )


def test_a_failed_run_that_does_not_say_why_still_says_it_failed(conn, settings, tmp_path):
    folder = service_folder(tmp_path, ok=False, problems=[])
    (notice,) = collect(service_settings(settings, folder), today=TODAY, now=NOW)
    assert notice.level == "error" and notice.text.endswith("it did not say why.")


def test_the_services_own_warnings_are_shown_as_it_wrote_them(conn, settings, tmp_path):
    shrank = "The data shrank since runlog-a.db: activities 879 → 12. Nothing was pruned."
    folder = service_folder(tmp_path, warnings=[shrank])
    (notice,) = collect(service_settings(settings, folder), today=TODAY, now=NOW)
    assert (notice.kind, notice.level) == ("backup", "warn")
    assert notice.text == f"The backup service says (Sun 22 Nov, 07:00): {shrank}"


def test_a_lot_of_warnings_are_cut_off_and_say_how_many_more(conn, settings, tmp_path):
    folder = service_folder(tmp_path, warnings=[f"warning {n}" for n in range(1, 8)])
    found = collect(service_settings(settings, folder), today=TODAY, now=NOW)
    assert [notice.text.rsplit(": ", 1)[-1] for notice in found[:3]] == [
        "warning 1",
        "warning 2",
        "warning 3",
    ]
    assert len(found) == 4
    assert found[3].text == "The backup service had 4 more to say: `docker compose logs backup`."


def test_a_restore_check_that_failed_is_an_error(conn, settings, tmp_path):
    folder = service_folder(
        tmp_path,
        verify={
            "finished": f"{NOW - timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}",
            "ok": False,
            "backup": "runlog-x.db",
            "problem": "runlog-x.db fails SQLite's integrity check",
        },
    )
    (notice,) = collect(service_settings(settings, folder), today=TODAY, now=NOW)
    assert (notice.kind, notice.level) == ("backup", "error")
    assert notice.text.startswith("The backup service could not restore its newest backup")
    assert "fails SQLite's integrity check" in notice.text
    assert "docker compose run --rm backup verify" in notice.text


def test_a_restore_check_that_passed_shows_nothing(conn, settings, tmp_path):
    folder = service_folder(
        tmp_path, verify={"finished": f"{NOW:%Y-%m-%dT%H:%M:%SZ}", "ok": True, "backup": "x"}
    )
    assert collect(service_settings(settings, folder), today=TODAY, now=NOW) == []


def test_a_status_file_that_cannot_be_read_is_a_warning_and_not_a_crash(conn, settings, tmp_path):
    folder = service_folder(tmp_path)
    (folder / "status.json").write_text("{not json", encoding="utf-8")
    (notice,) = collect(service_settings(settings, folder), today=TODAY, now=NOW)
    assert (notice.kind, notice.level) == ("backup", "warn")
    assert "status.json cannot be read" in notice.text and "not valid JSON" in notice.text


def test_an_empty_status_file_says_nothing_it_cannot_know(conn, settings, tmp_path):
    folder = service_folder(tmp_path)
    (folder / "status.json").write_text("{}", encoding="utf-8")
    assert collect(service_settings(settings, folder), today=TODAY, now=NOW) == []


def test_a_service_folder_that_is_a_file_does_not_take_the_notices_down(conn, settings, tmp_path):
    folder = tmp_path / "a-file"
    folder.write_text("where the folder should be", encoding="utf-8")
    assert collect(service_settings(settings, folder), today=TODAY, now=NOW) == []


def test_a_failed_backup_comes_before_a_warning(conn, settings, tmp_path):
    folder = service_folder(
        tmp_path, ok=False, problems=["It broke."], warnings=["It also warned."]
    )
    found = collect(service_settings(settings, folder), today=TODAY, now=NOW)
    assert [notice.level for notice in found] == ["error", "warn"]


def test_the_service_text_is_shown_escaped_on_the_page(conn, settings, tmp_path):
    folder = service_folder(tmp_path, warnings=["<script>alert(1)</script> & <b>bold</b>"])
    page = client_for(service_settings(settings, folder)).get("/").text
    assert "<script>alert(1)</script>" not in page and "<b>bold</b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &lt;b&gt;bold&lt;/b&gt;" in page


# ---------------------------------------------------------------- Settings, with the service


def test_settings_says_the_service_makes_the_backups_and_none_has_been_made_yet(
    conn, settings, tmp_path
):
    text = backup_text(service_settings(settings, tmp_path / "backups"))
    assert "Your backups are made by the backup service, a separate container" in text
    assert "No backup has been made yet. The service makes the first one when it starts." in text
    assert "It has not tried restoring a backup yet." in text
    assert "RUNLOG_BACKUP_HOST_DIR" in text and "see docs/backups.md" in text


def test_settings_no_longer_says_the_app_backs_up_when_the_service_does(conn, settings, tmp_path):
    text = backup_text(service_settings(settings, tmp_path / "backups"))
    assert "The app backs up your database by itself" not in text
    assert "second folder" not in text
    assert "runlog backup" not in text


def test_settings_says_what_the_service_last_did(conn, settings, tmp_path):
    folder = service_folder(
        tmp_path,
        verify={"finished": f"{NOW - timedelta(days=2):%Y-%m-%dT%H:%M:%SZ}", "ok": True},
    )
    make_backup(folder, timedelta(days=1, hours=5))
    text = backup_text(service_settings(settings, folder))
    assert "The newest backup was made " in text and "There are 2 in the backups folder." in text
    assert "Its last run (" in text and ") went fine." in text
    assert "The last check was " in text and "and it passed." in text
    assert "No backup has been made yet" not in text
    assert "has not tried restoring" not in text


def test_settings_says_when_the_last_run_failed_or_warned_or_the_restore_check_failed(
    conn, settings, tmp_path
):
    folder = service_folder(
        tmp_path,
        ok=False,
        problems=["There is no database."],
        warnings=["The data shrank: activities 879 → 12."],
        verify={"ok": False, "problem": "it does not restore"},
    )
    text = backup_text(service_settings(settings, folder))
    assert "failed: There is no database." in text
    assert "It warned: The data shrank: activities 879 → 12." in text
    assert "Its last check that it can restore its newest backup" in text
    assert "failed: it does not restore" in text


def test_settings_says_when_the_status_file_cannot_be_read(conn, settings, tmp_path):
    folder = service_folder(tmp_path)
    (folder / "status.json").write_text("[]", encoding="utf-8")
    text = backup_text(service_settings(settings, folder))
    assert "The service's status.json cannot be read (it is not a JSON object)" in text
    assert "went fine" not in text


def test_settings_shows_the_services_words_escaped(conn, settings, tmp_path):
    folder = service_folder(tmp_path, warnings=["<img src=x onerror=alert(1)>"])
    page = client_for(service_settings(settings, folder)).get("/settings").text
    assert "<img src=x" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
