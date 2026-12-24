"""Turn hourly consumption readings into cumulative statistics rows.

Pure functions, with no Home Assistant imports, so the arithmetic can be tested
on its own. The importer in ``statistics.py`` does the reading and writing.
"""

from __future__ import annotations

import math
from datetime import datetime, time, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping, Sequence

from .transform import MADRID

# Two sums closer than this are the same value; it only absorbs float rounding.
_TOLERANCE = 1e-6


def month_start(now: datetime) -> datetime:
    """Return, in UTC, midnight in Spain on the first of the month ``now`` is in.

    ``now`` has to be aware. Which month it is in is decided in Spanish time
    too. That midnight is 23:00 UTC of the day before on winter time and 22:00
    UTC on summer time, so it falls in the previous UTC day.
    """
    first = now.astimezone(MADRID).date().replace(day=1)
    return datetime.combine(first, time.min, MADRID).astimezone(timezone.utc)


def parse_measurements(
    raw: Iterable[Mapping[str, Any]],
) -> tuple[dict[datetime, float], int]:
    """Read API measurement nodes into ``{hour start (UTC): kWh}``.

    Returns the readings and the number of nodes that were skipped. A node is
    skipped when its start is missing or unparseable, when it does not start
    exactly on the hour (the recorder rejects a whole batch containing one such
    row), or when its value is not a finite number.
    """
    readings: dict[datetime, float] = {}
    skipped = 0
    for node in raw:
        start = _parse_start(node.get("startAt"))
        value = _parse_value(node.get("value"))
        if start is None or value is None:
            skipped += 1
            continue
        readings[start] = value
    return readings, skipped


def _parse_start(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        start = datetime.fromisoformat(value)
    except ValueError:
        return None
    if start.tzinfo is None:
        # The query asks for timezone "Etc/GMT", so a naive value is UTC.
        start = start.replace(tzinfo=timezone.utc)
    start = start.astimezone(timezone.utc)
    if start.minute or start.second or start.microsecond:
        return None
    return start


def _parse_value(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(Decimal(str(value)))
    except (InvalidOperation, ValueError):
        return None
    return number if math.isfinite(number) else None


def build_statistics(
    readings: Mapping[datetime, float],
    existing: Sequence[tuple[datetime, float]],
) -> list[dict[str, Any]]:
    """Return the statistics rows that have to be written.

    ``readings`` is what the API returned: hour start -> kWh used in that hour.
    ``existing`` is what is already stored for the same stretch of time, as
    ``(hour start, cumulative sum)`` in ascending order.

    The first existing row is the anchor: it and everything before it are left
    alone, and every later hour gets ``sum = anchor sum + consumption since``.
    For each hour the API value wins; an hour the API did not return keeps the
    consumption it was stored with. That way a late hour, or a corrected one,
    moves all the sums after it, and a stored hour is never dropped because one
    response happened to leave it out.

    With nothing stored yet, sums start from zero at the first reading.

    Only rows that are new or whose sum changed are returned.
    """
    stored_sum: dict[datetime, float] = dict(existing)
    stored_use: dict[datetime, float] = {
        start: total - existing[i][1]
        for i, (start, total) in enumerate(existing[1:])
    }

    if existing:
        anchor_start, running = existing[0]
        hours = {start for start in readings if start > anchor_start}
        hours.update(stored_use)
    else:
        running = 0.0
        hours = set(readings)

    rows: list[dict[str, Any]] = []
    for start in sorted(hours):
        running += readings[start] if start in readings else stored_use[start]
        previous = stored_sum.get(start)
        if previous is None or abs(previous - running) > _TOLERANCE:
            rows.append({"start": start, "state": running, "sum": running})
    return rows
