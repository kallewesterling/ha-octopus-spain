"""Unit tests for the readings -> cumulative statistics arithmetic (no network)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from custom_components.octopus_spain.lib import consumption
from custom_components.octopus_spain.lib.consumption import (
    build_statistics,
    parse_measurements,
)

HOUR = timedelta(hours=1)
T0 = datetime(2026, 3, 1, tzinfo=UTC)


def h(n: int) -> datetime:
    return T0 + n * HOUR


def sums(rows) -> list[tuple[int, float]]:
    """Rows as (hour number, sum), for compact comparisons."""
    return [(int((row["start"] - T0) / HOUR), row["sum"]) for row in rows]


def stored(rows) -> list[tuple[datetime, float]]:
    return [(row["start"], row["sum"]) for row in rows]


FIVE_HOURS = {h(i): 1.0 for i in range(5)}
FIVE_STORED = stored(build_statistics(FIVE_HOURS, []))


def test_first_import_sums_from_zero():
    rows = build_statistics({h(1): 0.5, h(0): 0.25, h(3): 1.0}, [])
    assert sums(rows) == [(0, 0.25), (1, 0.75), (3, 1.75)]
    assert all(row["state"] == row["sum"] for row in rows)


def test_nothing_to_write_when_stored_rows_match():
    assert build_statistics(FIVE_HOURS, FIVE_STORED) == []


def test_new_hours_continue_from_the_last_sum():
    rows = build_statistics({**FIVE_HOURS, h(5): 2.0, h(6): 0.5}, FIVE_STORED)
    assert sums(rows) == [(5, 7.0), (6, 7.5)]


def test_late_hour_is_inserted_and_later_sums_move_up():
    # Stored without hour 2: sums are 1, 2, 3, 4 for hours 0, 1, 3, 4.
    with_hole = [(h(0), 1.0), (h(1), 2.0), (h(3), 3.0), (h(4), 4.0)]
    rows = build_statistics(FIVE_HOURS, with_hole)
    assert sums(rows) == [(2, 3.0), (3, 4.0), (4, 5.0)]


def test_corrected_hour_rewrites_itself_and_everything_after():
    rows = build_statistics({**FIVE_HOURS, h(3): 4.0}, FIVE_STORED)
    assert sums(rows) == [(3, 7.0), (4, 8.0)]


def test_hours_missing_from_the_api_keep_their_stored_consumption():
    # The API only returns hour 4, with a higher value; hours 1 to 3 are absent.
    rows = build_statistics({h(4): 3.0}, FIVE_STORED)
    assert sums(rows) == [(4, 7.0)]


def test_anchor_row_and_anything_before_it_are_left_alone():
    # Hour 0 is the anchor. A different value for it, or a reading before it,
    # must not be written and must not shift the later sums.
    rows = build_statistics(
        {h(-1): 9.0, h(0): 5.0, **{h(i): 1.0 for i in range(1, 5)}}, FIVE_STORED
    )
    assert rows == []


def test_float_noise_does_not_cause_rewrites():
    readings = {h(i): 0.1 for i in range(50)}
    first = build_statistics(readings, [])
    assert build_statistics(readings, stored(first)) == []


def test_parse_measurements_accepts_utc_offsets_and_z():
    readings, skipped = parse_measurements(
        [
            {"startAt": "2026-03-01T00:00:00+00:00", "value": "0.25"},
            {"startAt": "2026-03-01T01:00:00Z", "value": 1},
            {"startAt": "2026-03-01T03:00:00+01:00", "value": "2.5"},
            {"startAt": "2026-03-01T03:00:00", "value": "4"},
        ]
    )
    assert readings == {h(0): 0.25, h(1): 1.0, h(2): 2.5, h(3): 4.0}
    assert skipped == 0


def test_parse_measurements_skips_what_the_recorder_would_reject():
    readings, skipped = parse_measurements(
        [
            {"startAt": "2026-03-01T00:00:00+00:00", "value": "1"},
            {"startAt": "2026-03-01T01:30:00+00:00", "value": "1"},  # not on the hour
            {"startAt": "2026-03-01T02:00:01+00:00", "value": "1"},  # not on the hour
            {"startAt": None, "value": "1"},
            {"value": "1"},
            {"startAt": "yesterday", "value": "1"},
            {"startAt": "2026-03-01T03:00:00+00:00", "value": None},
            {"startAt": "2026-03-01T04:00:00+00:00", "value": "abc"},
            {"startAt": "2026-03-01T05:00:00+00:00", "value": "NaN"},
        ]
    )
    assert readings == {h(0): 1.0}
    assert skipped == 8


def test_parse_measurements_last_value_wins_for_a_repeated_hour():
    readings, skipped = parse_measurements(
        [
            {"startAt": "2026-03-01T00:00:00+00:00", "value": "1"},
            {"startAt": "2026-03-01T00:00:00+00:00", "value": "2"},
        ]
    )
    assert readings == {h(0): 2.0}
    assert skipped == 0


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        # Winter time, UTC+1: the month starts at 23:00 UTC the day before.
        pytest.param(utc(2026, 3, 20, 12), utc(2026, 2, 28, 23), id="winter"),
        # Summer time, UTC+2: at 22:00 UTC the day before.
        pytest.param(utc(2026, 7, 10, 12), utc(2026, 6, 30, 22), id="summer"),
        # The clocks change during March and October, not on the first.
        pytest.param(utc(2026, 3, 30, 12), utc(2026, 2, 28, 23), id="after-change"),
        pytest.param(utc(2026, 11, 2, 12), utc(2026, 10, 31, 23), id="november"),
        pytest.param(utc(2026, 1, 15, 12), utc(2025, 12, 31, 23), id="january"),
        # Already the first in Spain while UTC is still on the last of the month.
        pytest.param(utc(2026, 6, 30, 22, 30), utc(2026, 6, 30, 22), id="local-first"),
        pytest.param(utc(2026, 6, 30, 22), utc(2026, 6, 30, 22), id="exactly-midnight"),
        # Still the last of the month in Spain.
        pytest.param(utc(2026, 6, 30, 21, 59), utc(2026, 5, 31, 22), id="local-last"),
    ],
)
def test_month_start_is_local_midnight_on_the_first(now, expected) -> None:
    start = consumption.month_start(now)

    assert start == expected
    assert start.utcoffset() == timedelta(0), "the result is in UTC"


def test_month_start_takes_any_time_zone() -> None:
    """The same instant gives the same answer whatever zone it is written in."""
    tokyo = timezone(timedelta(hours=9))
    now = utc(2026, 6, 30, 22, 30).astimezone(tokyo)

    assert consumption.month_start(now) == utc(2026, 6, 30, 22)
