"""Which of Garmin's activity types count as a run (plan decision D15).

An explicit list, kept here and nowhere else. Don't test for "run" inside the name: Garmin has 155
type keys and 11 of them contain "run", but two are not runs (`runToBikeTransition_v2` and
`wheelchair_push_run`), and a test for names starting with "running" would miss `ultra_run`.

If Garmin adds a new kind of run, add its key here and run `runlog parse` again.
"""

RUN_TYPE_KEYS = frozenset(
    {
        "running",
        "trail_running",
        "treadmill_running",
        "track_running",
        "street_running",
        "indoor_running",
        "virtual_run",
        "ultra_run",
        "obstacle_run",
    }
)


def is_run_type(type_key: str | None) -> bool:
    return type_key in RUN_TYPE_KEYS
