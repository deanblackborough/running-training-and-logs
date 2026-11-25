"""Making a pack fit a size limit (plan M8): `runlog export --max-chars N`.

A pack is meant to be pasted into one message. At three or four runs a week the size rarely
matters, but a long window or all of the history can be big. When a limit is set and the pack
is over it, the pack is built again with less detail, a step at a time, until it fits:

1. fewer of the newest weeks in full (the rest become one line per run), then
2. fewer months of earlier history (the oldest months go first).

Nothing is cut from the middle of a week or a month, and the pack says in its data notes what was
cut down, so Claude isn't left to guess why the history stops where it does. If even the smallest
version is too big, nothing is made and the error says how big it is.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from runlog.export.pack import DEFAULT_DETAIL_WEEKS, MAX_HISTORY_MONTHS, Pack, build_pack
from runlog.export.units import count

# What is cut, in this order, until the pack fits: the oldest months of history first (the least
# useful for planning), then the detail of the older weeks, then more of the history, and last
# of all the newest weeks. Each step lowers one number: the months of history ("history") or the
# number of newest weeks shown in full ("detail"). A step is skipped when the pack is already at
# or below it.
CUTS = (
    ("history", 36),
    ("history", 24),
    ("history", 12),
    ("detail", 8),
    ("detail", 6),
    ("detail", 4),
    ("history", 6),
    ("history", 3),
    ("history", 1),
    ("detail", 2),
    ("detail", 1),
    ("history", 0),
)


class PackTooLarge(ValueError):
    """Even the smallest version of the pack is over the limit. The message is for the person."""

    def __init__(self, limit: int, smallest: int) -> None:
        self.limit = limit
        self.smallest = smallest
        super().__init__(
            f"Even with the least detail the pack is {smallest:,} characters, over the limit of "
            f"{limit:,}. Ask for fewer weeks or runs, or raise the limit."
        )


@dataclass
class Fitted:
    pack: Pack
    text: str
    trimmed: str | None  # what was cut down to fit, in words. None when nothing had to be


def build_within(
    conn: sqlite3.Connection,
    *,
    today: date,
    max_chars: int,
    render: Callable[[Pack], str],
    weeks: int | None = None,
    last: int | None = None,
    since: date | None = None,
    history_months: int = 0,
    detail_weeks: int = DEFAULT_DETAIL_WEEKS,
) -> Fitted:
    """The pack, rendered by `render`, within `max_chars`: as asked if it fits, else cut down.

    Raises PackTooLarge when even the least detail doesn't fit. A limit that is not a positive
    number is refused.
    """
    if max_chars < 1:
        raise ValueError("the size limit must be at least 1 character")
    asked = build_pack(
        conn,
        today=today,
        weeks=weeks,
        last=last,
        since=since,
        history_months=history_months,
        detail_weeks=detail_weeks,
    )
    text = render(asked)
    if len(text) <= max_chars:
        return Fitted(asked, text, None)

    # Cutting more than there is would change nothing and only add a note, so the ladder starts
    # from what the pack really holds: the weeks that can be in full, and the months it shows.
    shown_detail = min(detail_weeks, len(asked.weeks))
    shown_history = len(asked.history)
    smallest = len(text)
    for detail, history in _steps(shown_detail, shown_history)[1:]:
        trimmed = _trimmed_note(
            max_chars,
            detail if detail < shown_detail else None,
            detail_weeks,
            history if history < shown_history else None,
            history_months,
        )
        pack = build_pack(
            conn,
            today=today,
            weeks=weeks,
            last=last,
            since=since,
            history_months=history,
            detail_weeks=detail,
            extra_notes=(trimmed,) if trimmed else (),
        )
        text = render(pack)
        if len(text) <= max_chars:
            return Fitted(pack, text, trimmed)
        smallest = len(text)
    raise PackTooLarge(max_chars, smallest)


def _steps(detail_weeks: int, history_months: int) -> list[tuple[int, int]]:
    """The (weeks in full, months of history) to try, from what was asked for to the least."""
    detail, history = detail_weeks, history_months
    steps = [(detail, history)]
    for kind, value in CUTS:
        if kind == "history" and value < history:
            history = value
        elif kind == "detail" and value < detail:
            detail = value
        else:
            continue
        steps.append((detail, history))
    return steps


def _trimmed_note(
    limit: int,
    detail: int | None,
    asked_detail: int,
    history: int | None,
    asked_history: int,
) -> str | None:
    """The data note that says what was cut down, or None when nothing was.

    `detail` and `history` are the new numbers, or None for the one that was not cut.
    """
    cut = []
    if detail is not None:
        newest = "the newest week is" if detail == 1 else f"the newest {detail} weeks are"
        cut.append(
            f"only {newest} shown in full ({asked_detail} were asked for), and older weeks have "
            "one line per run"
        )
    if history is not None:
        asked = "all of it was" if asked_history >= MAX_HISTORY_MONTHS else f"{asked_history} were"
        if history == 0:
            cut.append(f"the earlier history is left out ({asked} asked for)")
        else:
            cut.append(
                f"the earlier history is limited to the last {count(history, 'month')} before "
                f"the weeks ({asked} asked for)"
            )
    if not cut:
        return None
    return (
        f"To fit a limit of {limit:,} characters, this pack was cut down: " + "; ".join(cut) + "."
    )
