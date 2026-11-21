import pytest

from runlog.run_types import RUN_TYPE_KEYS, is_run_type


@pytest.mark.parametrize("key", sorted(RUN_TYPE_KEYS))
def test_every_listed_type_is_a_run(key):
    assert is_run_type(key)


def test_the_types_seen_in_the_real_data_are_covered():
    # Phase 0 found these four in the account's history.
    for key in ("running", "trail_running", "treadmill_running", "ultra_run"):
        assert is_run_type(key)


@pytest.mark.parametrize(
    "key",
    [
        "runToBikeTransition_v2",  # a triathlon transition, not a run
        "bikeToRunTransition_v2",
        "wheelchair_push_run",  # a different sport
        "walking",
        "indoor_cycling",
        "strength_training",
        "running_machine",  # a made-up name: no guessing from the word "running"
        "RUNNING",  # keys are lower case; no fuzzy matching
        "",
        None,
    ],
)
def test_everything_else_is_not_a_run(key):
    assert not is_run_type(key)
