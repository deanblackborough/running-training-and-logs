from datetime import date
from pathlib import Path

import pytest

from runlog.config import SettingsError, load_settings


def test_defaults_when_nothing_is_set():
    settings = load_settings({})
    assert settings.data_dir == Path("data")
    assert settings.db_path == Path("data/runlog.db")
    assert settings.raw_dir == Path("data/raw")
    assert settings.log_level == "INFO"
    assert settings.allowed_hosts == ("localhost", "127.0.0.1")
    assert settings.garmin_api_key is None
    assert settings.garmin_key_expires is None


def test_values_are_read_from_the_environment():
    settings = load_settings(
        {
            "RUNLOG_DATA_DIR": "/somewhere/else",
            "RUNLOG_LOG_LEVEL": "debug",
            "RUNLOG_ALLOWED_HOSTS": "localhost, runlog.local ,,",
            "GARMIN_PERSONAL_API_KEY": "  made-up-key  ",
            "GARMIN_KEY_EXPIRES": "2027-11-21",
        }
    )
    assert settings.data_dir == Path("/somewhere/else")
    assert settings.log_level == "DEBUG"
    assert settings.allowed_hosts == ("localhost", "runlog.local")
    assert settings.garmin_api_key == "made-up-key"
    assert settings.garmin_key_expires == date(2027, 11, 21)


def test_blank_values_count_as_not_set():
    # A line such as `GARMIN_PERSONAL_API_KEY=` in .env gives an empty string.
    settings = load_settings(
        {
            "GARMIN_PERSONAL_API_KEY": "",
            "GARMIN_KEY_EXPIRES": "",
            "RUNLOG_DATA_DIR": "",
            "RUNLOG_LOG_LEVEL": "",
            "RUNLOG_ALLOWED_HOSTS": "",
        }
    )
    assert settings.garmin_api_key is None
    assert settings.garmin_key_expires is None
    assert settings.data_dir == Path("data")
    assert settings.log_level == "INFO"
    assert settings.allowed_hosts == ("localhost", "127.0.0.1")


def test_the_api_key_never_appears_in_repr_or_str():
    settings = load_settings({"GARMIN_PERSONAL_API_KEY": "made-up-secret-key"})
    assert "made-up-secret-key" not in repr(settings)
    assert "made-up-secret-key" not in str(settings)


def test_the_throttle_defaults_to_one_second_and_can_be_changed():
    assert load_settings({}).garmin_throttle_seconds == 1.0
    assert load_settings({"RUNLOG_GARMIN_THROTTLE_SECONDS": ""}).garmin_throttle_seconds == 1.0
    assert load_settings({"RUNLOG_GARMIN_THROTTLE_SECONDS": "0.25"}).garmin_throttle_seconds == 0.25
    assert load_settings({"RUNLOG_GARMIN_THROTTLE_SECONDS": "0"}).garmin_throttle_seconds == 0.0


@pytest.mark.parametrize("bad_value", ["fast", "-1", "61", "nan"])
def test_a_bad_throttle_is_rejected(bad_value):
    with pytest.raises(SettingsError, match="RUNLOG_GARMIN_THROTTLE_SECONDS"):
        load_settings({"RUNLOG_GARMIN_THROTTLE_SECONDS": bad_value})


def test_the_token_cache_lives_inside_the_data_folder():
    settings = load_settings({"RUNLOG_DATA_DIR": "/somewhere"})
    assert settings.bearer_token_file == Path("/somewhere/bearer-token.json")


def test_a_bad_log_level_is_rejected():
    with pytest.raises(SettingsError, match="RUNLOG_LOG_LEVEL"):
        load_settings({"RUNLOG_LOG_LEVEL": "LOUD"})


def test_a_bad_expiry_date_is_rejected():
    with pytest.raises(SettingsError, match="GARMIN_KEY_EXPIRES"):
        load_settings({"GARMIN_KEY_EXPIRES": "next year"})


# ---------------------------------------------------------------- when the app syncs by itself (M7)


def test_the_daily_sync_is_at_six_in_the_morning_unless_changed():
    from datetime import time

    assert load_settings({}).sync_time == time(6, 0)
    assert load_settings({"RUNLOG_SYNC_TIME": "  "}).sync_time == time(6, 0)  # blank means default


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("07:30", (7, 30)),
        ("7:05", (7, 5)),
        ("00:00", (0, 0)),
        ("23:59", (23, 59)),
        (" 06:15 ", (6, 15)),
    ],
)
def test_a_sync_time_is_read_as_hours_and_minutes(text, expected):
    from datetime import time

    assert load_settings({"RUNLOG_SYNC_TIME": text}).sync_time == time(*expected)


@pytest.mark.parametrize("text", ["off", "OFF", "no", "none", "Never"])
def test_off_turns_the_daily_sync_off(text):
    assert load_settings({"RUNLOG_SYNC_TIME": text}).sync_time is None


@pytest.mark.parametrize("text", ["24:00", "6", "06:60", "6am", "noon", "06:30:00", "-1:00"])
def test_a_sync_time_that_is_not_a_time_is_refused_with_the_right_words(text):
    with pytest.raises(SettingsError, match="RUNLOG_SYNC_TIME must look like 06:30, or be 'off'"):
        load_settings({"RUNLOG_SYNC_TIME": text})


# ---------------------------------------------------------------- the daily backup (M9)


def test_the_daily_backup_is_at_half_past_six_and_keeps_fourteen_unless_changed():
    from datetime import time

    settings = load_settings({})
    assert (settings.backup_time, settings.backup_keep) == (time(6, 30), 14)
    assert load_settings(
        {"RUNLOG_BACKUP_TIME": " ", "RUNLOG_BACKUP_KEEP": " "}
    ).backup_time == time(6, 30)


def test_the_backup_time_is_read_like_the_sync_time():
    from datetime import time

    assert load_settings({"RUNLOG_BACKUP_TIME": "3:15"}).backup_time == time(3, 15)
    assert load_settings({"RUNLOG_BACKUP_TIME": "off"}).backup_time is None
    assert (
        load_settings({"RUNLOG_BACKUP_TIME": "07:00", "RUNLOG_SYNC_TIME": "off"}).sync_time is None
    )


@pytest.mark.parametrize("text", ["25:00", "6", "noon"])
def test_a_bad_backup_time_names_its_own_variable(text):
    with pytest.raises(SettingsError, match="RUNLOG_BACKUP_TIME must look like 06:30, or be 'off'"):
        load_settings({"RUNLOG_BACKUP_TIME": text})


def test_how_many_backups_to_keep_is_a_whole_number_from_1_to_365():
    assert load_settings({"RUNLOG_BACKUP_KEEP": "1"}).backup_keep == 1
    assert load_settings({"RUNLOG_BACKUP_KEEP": " 90 "}).backup_keep == 90
    assert load_settings({"RUNLOG_BACKUP_KEEP": "365"}).backup_keep == 365


@pytest.mark.parametrize("text", ["0", "366", "-3", "many", "2.5"])
def test_a_bad_number_to_keep_is_refused(text):
    with pytest.raises(
        SettingsError, match="RUNLOG_BACKUP_KEEP must be a whole number from 1 to 365"
    ):
        load_settings({"RUNLOG_BACKUP_KEEP": text})


def test_there_are_no_trusted_origins_unless_they_are_set():
    assert load_settings({}).trusted_origins == ()
    assert load_settings({"RUNLOG_TRUSTED_ORIGINS": " , "}).trusted_origins == ()


def test_trusted_origins_are_tidied_and_their_host_names_are_allowed_too():
    settings = load_settings(
        {
            "RUNLOG_TRUSTED_ORIGINS": " https://NAS.example.ts.net/ ,http://100.64.0.1:8000,"
            "https://nas.example.ts.net",
        }
    )
    assert settings.trusted_origins == ("https://nas.example.ts.net", "http://100.64.0.1:8000")
    assert settings.allowed_hosts == ("localhost", "127.0.0.1", "nas.example.ts.net", "100.64.0.1")


@pytest.mark.parametrize(
    "bad",
    [
        "nas.example.ts.net",  # no scheme
        "https://*.ts.net",  # a wildcard would trust every machine in the tailnet's domain
        "https://nas.example.ts.net/runlog",  # an origin has no path
        "https://nas.example.ts.net?x=1",
        "ftp://nas.example.ts.net",
        "https://me@nas.example.ts.net",
        "https://nas.example.ts.net:notaport",
        "https://",
    ],
)
def test_a_trusted_origin_that_could_widen_the_setting_is_an_error(bad):
    with pytest.raises(SettingsError, match="RUNLOG_TRUSTED_ORIGINS"):
        load_settings({"RUNLOG_TRUSTED_ORIGINS": bad})


# ---------------------------------------------------------------- the backup service's folder


def test_the_backup_services_folder_is_off_unless_it_is_set():
    assert load_settings({}).backups_dir is None
    assert load_settings({"RUNLOG_BACKUPS_DIR": ""}).backups_dir is None
    assert load_settings({"RUNLOG_BACKUPS_DIR": "  "}).backups_dir is None  # a blank line in .env


def test_the_backup_services_folder_is_a_path_when_it_is_set():
    assert load_settings({"RUNLOG_BACKUPS_DIR": "/backups"}).backups_dir == Path("/backups")
    assert load_settings({"RUNLOG_BACKUPS_DIR": " ./b "}).backups_dir == Path("b")
