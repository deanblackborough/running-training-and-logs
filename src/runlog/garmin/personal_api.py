"""Our one doorway to Garmin's Personal API (plan decision D17).

The rest of the app only knows the small `GarminSource` interface below. Only this file imports
Garmin's own wrapper library, so the wrapper can be replaced without touching anything else.

What the wrapper does: exchange the API key for a 24-hour token (and cache it), and offer one
method per endpoint. What it doesn't do, and this file adds:
  * a pause between requests (Garmin doesn't publish rate limits, so we are polite),
  * retries with growing delays for network trouble, HTTP 429 and HTTP 5xx,
  * one fresh token when Garmin answers 401 (the token may simply have expired),
  * paging through the activity list, and splitting wellness ranges into small chunks,
  * loud, clear errors when Garmin's answers don't look the way we rely on.
"""

import io
import logging
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import requests
from garmin_personal_api import (
    GarminPersonalApiClient,
    GarminPersonalApiError,
    HttpError,
    PersonalApiAuthenticator,
)

log = logging.getLogger(__name__)

# Phase 0 found that sleep and body battery reject ranges longer than 30 days (HTTP 400).
WELLNESS_CHUNK_DAYS = 30

# The kinds of daily wellness data we keep, as named in the raw per-day files.
WELLNESS_KINDS = ("sleep", "hrv", "body_battery", "vo2max", "daily_summary")


# ---------------------------------------------------------------- errors


class GarminError(Exception):
    """Something went wrong talking to Garmin."""


class GarminAuthError(GarminError):
    """Garmin refused the API key or token. Retrying won't help."""


class GarminHttpError(GarminError):
    """Garmin answered with an HTTP error we don't retry, such as 400 or 404."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


class GarminDataError(GarminError):
    """Garmin's answer doesn't look the way we rely on, for example a field has gone missing."""


class GarminNoFileError(GarminError):
    """This activity has no original file (a manually entered activity, for example)."""


# ---------------------------------------------------------------- what the rest of the app uses


class GarminSource(Protocol):
    """Everything the rest of the app needs from Garmin. Tests use a fake with these methods."""

    def list_activities(
        self, *, start_date: date | None = None, end_date: date | None = None
    ) -> Iterator[dict[str, Any]]: ...

    def activity_detail(self, activity_id: int) -> dict[str, Any]: ...

    def activity_file(self, activity_id: int) -> bytes: ...

    def wellness_days(self, start: date, end: date) -> dict[date, dict[str, dict[str, Any]]]: ...

    def heart_rate_zones(self) -> dict[str, Any] | None: ...


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 4  # retries after the first attempt
    base_delay_s: float = 2.0  # the delays are 2, 4, 8 and 16 seconds
    max_delay_s: float = 60.0


class PersonalApiSource:
    """Garmin data through the official wrapper, with throttling, retries and checks."""

    def __init__(
        self,
        client: Any,
        refresh_token: Callable[[], str],
        *,
        throttle_s: float = 1.0,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        """`client` is the wrapper's GarminPersonalApiClient. `refresh_token` returns a new token.

        `sleep` and `clock` can be replaced in tests so they don't really wait.
        """
        self._client = client
        self._refresh_token = refresh_token
        self._throttle_s = throttle_s
        self._retry = retry or RetryPolicy()
        self._sleep = sleep
        self._clock = clock
        self._last_request_at: float | None = None

    # ------------------------------------------------------------ activities

    def activity_types(self) -> list[dict[str, Any]]:
        """Every activity type Garmin knows, as a list of {"key": ...} objects."""
        data = self._call("activity types", self._client.get_activity_types)
        return _list_of_dicts(data, "activity types")

    def list_activities(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        page_size: int = 100,
        max_pages: int = 500,
    ) -> Iterator[dict[str, Any]]:
        """Yield activity summaries, newest first, for an inclusive date window (or all of them).

        Pages through the list until Garmin returns an empty page. We don't stop at a short page,
        because Garmin might quietly cap the page size below what we asked for.
        """
        seen: set[int] = set()
        offset = 0
        for _ in range(max_pages):
            request = partial(
                self._client.search_activities,
                start=offset,
                limit=page_size,
                start_date=start_date,
                end_date=end_date,
            )
            page = _list_of_dicts(self._call(f"activity list at offset {offset}", request), "list")
            if not page:
                return
            fresh = []
            for item in page:
                activity_id = item.get("activityId")
                if not isinstance(activity_id, int):
                    raise GarminDataError("an item in the activity list has no numeric activityId")
                # A new activity can appear mid-way and push items onto the next page, so
                # repeats are skipped rather than treated as an error.
                if activity_id not in seen:
                    seen.add(activity_id)
                    fresh.append(item)
            if not fresh:
                raise GarminDataError("the activity list repeated itself: paging is not advancing")
            yield from fresh
            offset += len(page)
        raise GarminDataError(f"the activity list went past {max_pages} pages; stopping")

    def activity_detail(self, activity_id: int) -> dict[str, Any]:
        """One activity's detail JSON."""
        what = f"detail of activity {activity_id}"
        detail = self._call(what, partial(self._client.get_activity, activity_id))
        if not isinstance(detail, dict) or not isinstance(detail.get("summaryDTO"), dict):
            raise GarminDataError(f"{what}: the reply has no summaryDTO")
        return detail

    def activity_file(self, activity_id: int) -> bytes:
        """The original activity file as ZIP bytes (it holds the FIT file)."""
        what = f"file of activity {activity_id}"

        def download() -> bytes:
            try:
                return self._client.download_activity(activity_id)
            except HttpError:
                raise
            except GarminPersonalApiError as error:
                # The wrapper raises this plain error when the file response is empty.
                raise GarminNoFileError(f"{what}: Garmin sent an empty file") from error

        try:
            data = self._call(what, download)
        except GarminHttpError as error:
            if error.status_code == 404:
                raise GarminNoFileError(f"{what}: Garmin has no file for it") from error
            raise
        if not isinstance(data, bytes | bytearray) or not zipfile.is_zipfile(io.BytesIO(data)):
            raise GarminDataError(f"{what}: the reply is not a ZIP file")
        return bytes(data)

    # ------------------------------------------------------------ wellness

    def sleep_summaries(self, start: date, end: date) -> list[dict[str, Any]]:
        data = self._call("sleep", partial(self._client.get_daily_sleep_summaries, start, end))
        return _list_of_dicts(data, "sleep summaries")

    def hrv_summaries(self, start: date, end: date) -> list[dict[str, Any]]:
        data = self._call("HRV", partial(self._client.get_daily_hrv_summaries, start, end))
        return _list_inside(data, "hrvSummaries", "HRV summaries")

    def body_battery(self, start: date, end: date) -> list[dict[str, Any]]:
        data = self._call("body battery", partial(self._client.get_daily_body_battery, start, end))
        return _list_of_dicts(data, "body battery")

    def vo2max(self, start: date, end: date) -> list[dict[str, Any]]:
        """VO2 max is only reported on the days it changes."""
        data = self._call("VO2 max", partial(self._client.get_daily_vo2_max, start, end))
        return _list_of_dicts(data, "VO2 max")

    def daily_summaries(self, start: date, end: date) -> list[dict[str, Any]]:
        data = self._call("daily summaries", partial(self._client.get_daily_summaries, start, end))
        return _list_inside(data, "data", "daily summaries")

    def wellness_days(self, start: date, end: date) -> dict[date, dict[str, dict[str, Any]]]:
        """All daily wellness data for an inclusive date window, grouped by day.

        The result looks like {date: {"sleep": {...}, "hrv": {...}, ...}}. A day only has the
        kinds Garmin had data for. The window is fetched in chunks of WELLNESS_CHUNK_DAYS.
        """
        fetchers = {
            "sleep": self.sleep_summaries,
            "hrv": self.hrv_summaries,
            "body_battery": self.body_battery,
            "vo2max": self.vo2max,
            "daily_summary": self.daily_summaries,
        }
        days: dict[date, dict[str, dict[str, Any]]] = {}
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=WELLNESS_CHUNK_DAYS - 1))
            for kind, fetch in fetchers.items():
                for entry in fetch(chunk_start, chunk_end):
                    day = _entry_date(kind, entry)
                    if day is not None:
                        days.setdefault(day, {})[kind] = entry
            chunk_start = chunk_end + timedelta(days=1)
        return dict(sorted(days.items()))

    def heart_rate_zones(self) -> dict[str, Any] | None:
        """Garmin's heart rate zones and thresholds, or None if it has none.

        Garmin sends a list with one entry per sport. We use the running one if there is one,
        otherwise the "DEFAULT" one, otherwise the first.
        """
        data = self._call("heart rate zones", self._client.get_heart_rate_zones)
        entries = _list_of_dicts(data, "heart rate zones")
        for sport in ("RUNNING", "DEFAULT"):
            for entry in entries:
                if entry.get("sport") == sport:
                    return entry
        return entries[0] if entries else None

    # ------------------------------------------------------------ plumbing

    def close(self) -> None:
        self._client.close()

    def _wait_for_throttle(self) -> None:
        if self._last_request_at is not None:
            wait = self._throttle_s - (self._clock() - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
        self._last_request_at = self._clock()

    def _call(self, what: str, request: Callable[[], Any]) -> Any:
        """Make one Garmin request with the throttle, a token refresh and retries."""
        refreshed = False
        retries_used = 0
        while True:
            self._wait_for_throttle()
            try:
                return request()
            except HttpError as error:
                status = error.status_code
                if status == 401 and not refreshed:
                    self._get_new_token()
                    refreshed = True
                    continue
                if status in (401, 403):
                    raise GarminAuthError(
                        f"Garmin refused the credentials while fetching {what} (HTTP {status}). "
                        "Check the API key and its expiry date."
                    ) from error
                if status == 429 or status >= 500:
                    self._back_off(what, f"HTTP {status}", retries_used, error)
                    retries_used += 1
                    continue
                # 400, 404 and so on mean our request is wrong. Asking again won't change that.
                raise GarminHttpError(f"{what}: Garmin answered HTTP {status}", status) from error
            except requests.exceptions.JSONDecodeError as error:
                raise GarminDataError(f"{what}: Garmin's reply was not valid JSON") from error
            except (requests.ConnectionError, requests.Timeout) as error:
                self._back_off(what, type(error).__name__, retries_used, error)
                retries_used += 1
            except requests.RequestException as error:
                raise GarminError(f"{what}: the request failed ({type(error).__name__})") from error

    def _back_off(self, what: str, reason: str, retries_used: int, error: Exception) -> None:
        """Wait before a retry, or give up if we've retried enough."""
        if retries_used >= self._retry.max_retries:
            raise GarminError(f"{what}: gave up after {retries_used} retries ({reason})") from error
        delay = min(self._retry.max_delay_s, self._retry.base_delay_s * 2**retries_used)
        log.warning(
            "%s: %s. Retrying in %.0f s (retry %d of %d)",
            what,
            reason,
            delay,
            retries_used + 1,
            self._retry.max_retries,
        )
        self._sleep(delay)

    def _get_new_token(self) -> None:
        log.info("Garmin refused the token. Asking for a new one.")
        try:
            self._client.update_bearer_token(self._refresh_token())
        except HttpError as error:
            raise GarminAuthError(
                f"Garmin would not issue a new token (HTTP {error.status_code}). "
                "Check the API key and its expiry date."
            ) from error
        except (GarminPersonalApiError, requests.RequestException) as error:
            raise GarminError(f"could not get a new token ({type(error).__name__})") from error


# ---------------------------------------------------------------- reading Garmin's answers


def _list_of_dicts(data: Any, what: str) -> list[dict[str, Any]]:
    """Check that an answer is a list of objects. An empty answer counts as an empty list."""
    if data is None:
        return []
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise GarminDataError(f"{what}: expected a list of objects, got {type(data).__name__}")
    return data


def _list_inside(data: Any, key: str, what: str) -> list[dict[str, Any]]:
    """Some answers wrap their list in an object, for example {"data": [...]}."""
    if data is None:
        return []
    if not isinstance(data, dict) or key not in data:
        raise GarminDataError(f"{what}: expected an object with a '{key}' list")
    return _list_of_dicts(data[key], what)


def _entry_date(kind: str, entry: dict[str, Any]) -> date | None:
    """The calendar date a wellness entry belongs to. Each endpoint names it differently.

    Returns None for the empty placeholder Garmin sends for a day with no sleep recorded: every
    value, the date included, is null. (Seen in the real data in Phase 0 of M2.) An entry that
    has data but no date is still an error.
    """
    if (
        kind == "sleep"
        and entry.get("calendarDate") is None
        and entry.get("sleepTimeSeconds") is None
    ):
        return None
    if kind == "body_battery":
        text = entry.get("date")
    elif kind == "vo2max":
        text = (entry.get("generic") or entry.get("cycling") or {}).get("calendarDate")
    else:
        text = entry.get("calendarDate")
    try:
        return date.fromisoformat(text[:10])
    except (TypeError, ValueError):
        raise GarminDataError(f"a {kind} entry has no usable date") from None


# ---------------------------------------------------------------- connecting for real


@contextmanager
def open_source(
    api_key: str,
    token_cache_file: Path,
    *,
    throttle_s: float = 1.0,
    retry: RetryPolicy | None = None,
) -> Iterator[PersonalApiSource]:
    """Exchange the API key for a token and give back a ready-to-use source.

    The wrapper caches the 24-hour token in `token_cache_file`, which holds a credential: keep it
    inside data/, which git ignores.
    """
    token_cache_file.parent.mkdir(parents=True, exist_ok=True)
    with PersonalApiAuthenticator(bearer_token_cache_file=token_cache_file) as authenticator:
        try:
            token = authenticator.obtain_token(api_key)
        except HttpError as error:
            if error.status_code in (401, 403):
                raise GarminAuthError(
                    f"Garmin did not accept the API key (HTTP {error.status_code}). "
                    "Check it, and check that it hasn't expired."
                ) from error
            raise GarminError(f"could not get a token (HTTP {error.status_code})") from error
        except requests.RequestException as error:
            raise GarminError(
                f"could not reach Garmin to get a token ({type(error).__name__})"
            ) from error
        except GarminPersonalApiError as error:
            raise GarminError(f"could not get a token ({type(error).__name__})") from error

        def new_token() -> str:
            return authenticator.obtain_token(api_key, force_refresh=True).access_token

        with GarminPersonalApiClient(token.access_token) as client:
            yield PersonalApiSource(client, new_token, throttle_s=throttle_s, retry=retry)
