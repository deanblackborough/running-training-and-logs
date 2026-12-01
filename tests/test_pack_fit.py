"""Keeping a pack under a size limit: what is cut, in what order, and what is said about it (M8)."""

from datetime import date

import pytest

from runlog.export import (
    PackTooLarge,
    build_pack,
    build_within,
    fit,
    render_json,
    render_markdown,
)
from seed import make_long_log

TODAY = date(2026, 11, 22)
ASKED = dict(weeks=4, history_months=240, detail_weeks=4)  # the made-up log: 4 weeks, 2 months


@pytest.fixture
def log(conn):
    make_long_log(conn)
    return conn


def size(conn, **choice):
    """How many characters the pack is, for these choices (without any note about cutting)."""
    return len(render_markdown(build_pack(conn, today=TODAY, **(ASKED | choice))))


def within(conn, limit, render=render_markdown, **choice):
    return build_within(conn, today=TODAY, max_chars=limit, render=render, **(ASKED | choice))


# ---------------------------------------------------------------- when it fits


def test_a_pack_that_fits_is_exactly_the_pack_asked_for(log):
    fitted = within(log, 10**6)
    assert fitted.trimmed is None
    assert fitted.text == render_markdown(build_pack(log, today=TODAY, **ASKED))
    assert fitted.pack.data_notes == build_pack(log, today=TODAY, **ASKED).data_notes


def test_a_limit_exactly_the_size_of_the_pack_still_fits(log):
    assert within(log, size(log)).trimmed is None


# ---------------------------------------------------------------- what is cut, and in what order


def test_one_character_too_big_cuts_only_the_oldest_history(log):
    fitted = within(log, size(log) - 1)
    assert fitted.pack.detail_weeks == 4  # every week stays in full
    assert [month.month for month in fitted.pack.history] == ["2026-10"]  # September went first
    assert fitted.trimmed.endswith(
        "the earlier history is limited to the last 1 month before the weeks "
        "(all of it was asked for)."
    )
    assert "only the newest" not in fitted.trimmed


def test_when_the_history_is_not_enough_older_weeks_lose_their_detail_and_the_note_says_both(log):
    limit = size(log, history_months=0) - 1
    fitted = within(log, limit)
    assert (fitted.pack.detail_weeks, fitted.pack.history) == (1, [])
    assert "only the newest week is shown in full (4 were asked for)" in fitted.trimmed
    assert "the earlier history is left out (all of it was asked for)" in fitted.trimmed
    assert len(fitted.text) <= limit


def test_the_cut_down_pack_says_so_in_its_data_notes_and_so_in_the_text(log):
    limit = size(log) - 1
    fitted = within(log, limit)
    assert fitted.trimmed in fitted.pack.data_notes and fitted.trimmed in fitted.text
    assert fitted.trimmed.startswith(f"To fit a limit of {limit:,} characters, this pack was cut")


def test_asking_for_more_than_there_is_is_not_a_cut(log):
    """240 months and 12 detailed weeks were asked for, but the log has 2 months and 4 weeks."""
    fitted = within(log, size(log, detail_weeks=12) + 10**5, detail_weeks=12)
    assert fitted.trimmed is None
    assert [month.month for month in fitted.pack.history] == ["2026-09", "2026-10"]


def test_a_cut_never_claims_to_cut_what_was_not_cut(log):
    """Only the history is cut here, so the note must not say anything about the weeks."""
    fitted = within(log, size(log) - 1, detail_weeks=12)
    assert fitted.trimmed and "weeks are shown in full" not in fitted.trimmed


@pytest.mark.parametrize("shortfall", [1, 400, 900, 1400])  # the least it can be is 11,325
def test_a_fitted_pack_is_never_over_the_limit(log, shortfall):
    limit = size(log) - shortfall
    fitted = within(log, limit)
    assert len(fitted.text) <= limit


def test_a_smaller_limit_never_gives_a_bigger_pack_or_more_history(log):
    results = [within(log, limit) for limit in range(size(log), 11400, -200)]
    assert [len(r.pack.history) for r in results] == sorted(
        (len(r.pack.history) for r in results), reverse=True
    )
    assert [r.pack.detail_weeks for r in results] == sorted(
        (r.pack.detail_weeks for r in results), reverse=True
    )


def test_the_weeks_totals_do_not_change_when_detail_is_cut(log):
    whole = build_pack(log, today=TODAY, **ASKED)
    fitted = within(log, size(log, history_months=0) - 1)
    assert fitted.pack.detail_weeks < 4
    assert [w.totals for w in fitted.pack.weeks] == [w.totals for w in whole.weeks]
    assert fitted.pack.totals == whole.totals


def test_json_can_be_fitted_too(log):
    json_size = len(render_json(build_pack(log, today=TODAY, **ASKED)))
    fitted = within(log, json_size - 1, render=render_json)
    assert len(fitted.text) <= json_size - 1 and fitted.trimmed


# ---------------------------------------------------------------- when nothing fits


def test_when_even_the_least_detail_is_too_big_nothing_is_made_and_the_size_is_told(log):
    with pytest.raises(PackTooLarge) as error:
        within(log, 500)
    assert error.value.limit == 500 and error.value.smallest > 500
    assert f"the pack is {error.value.smallest:,} characters" in str(error.value)
    assert "over the limit of 500" in str(error.value)


def test_the_size_in_the_error_is_the_smallest_version_not_the_first(log):
    with pytest.raises(PackTooLarge) as error:
        within(log, 500)
    assert error.value.smallest < size(log)


def test_a_limit_below_one_is_refused(log):
    with pytest.raises(ValueError, match="at least 1"):
        within(log, 0)


def test_the_choice_is_checked_before_anything_is_cut(log):
    with pytest.raises(ValueError, match="weeks must be"):
        within(log, 10**6, weeks=0)


# ---------------------------------------------------------------- the ladder


def test_the_ladder_starts_at_what_was_asked_for_and_only_ever_goes_down():
    steps = fit._steps(12, 54)
    assert steps[0] == (12, 54) and steps[-1] == (1, 0)
    for (detail, history), (next_detail, next_history) in zip(steps, steps[1:], strict=False):
        assert next_detail <= detail and next_history <= history
        assert (next_detail, next_history) != (detail, history)  # no step does nothing


def test_the_history_is_cut_before_the_detail_and_the_newest_weeks_last():
    steps = fit._steps(12, 54)
    assert steps[1:4] == [(12, 36), (12, 24), (12, 12)]  # the oldest months first
    assert steps[4] == (8, 12)  # then older weeks lose their detail
    assert steps[-3:] == [(2, 1), (1, 1), (1, 0)]  # the newest week is the last detail to go


def test_steps_that_would_change_nothing_are_skipped():
    assert fit._steps(4, 12) == [(4, 12), (4, 6), (4, 3), (4, 1), (2, 1), (1, 1), (1, 0)]
    assert fit._steps(4, 2) == [(4, 2), (4, 1), (2, 1), (1, 1), (1, 0)]
    assert fit._steps(1, 0) == [(1, 0)]


@pytest.mark.parametrize(
    ("detail", "history", "expected"),
    [
        (4, None, "only the newest 4 weeks are shown in full (12 were asked for), and older "
                  "weeks have one line per run."),
        (1, None, "only the newest week is shown in full"),
        (None, 0, "the earlier history is left out (24 were asked for)"),
        (None, 6, "the earlier history is limited to the last 6 months before the weeks (24 were"),
        (None, None, None),
    ],
)  # fmt: skip
def test_the_note_says_what_was_cut_in_words(detail, history, expected):
    note = fit._trimmed_note(5000, detail, 12, history, 24)
    if expected is None:
        assert note is None
    else:
        assert note.startswith("To fit a limit of 5,000 characters, this pack was cut down: ")
        assert expected in note


def test_asking_for_all_the_history_is_worded_as_all_of_it():
    note = fit._trimmed_note(5000, None, 12, 12, 240)
    assert "(all of it was asked for)" in note
