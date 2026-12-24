"""Import hourly consumption into Home Assistant's long-term statistics."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import Callable

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import DOMAIN
from .coordinator import OctopusCoordinator
from .lib.consumption import build_statistics, parse_measurements

_LOGGER = logging.getLogger(__name__)

# How far back from the newest stored hour the importer re-reads the API, to
# pick up hours that were published late or corrected afterwards.
STATISTICS_LOOKBACK_DAYS = 10
# The look-back costs one request per day, so it runs once in this interval.
# Other runs only re-read from the day of the newest stored hour.
STATISTICS_LOOKBACK_INTERVAL = timedelta(hours=24)


class OctopusConsumptionStatisticsImporter:
    """Feed hourly consumption from the API into long-term statistics.

    Each run re-reads the API for a stretch of days ending today and brings the
    stored rows in line with it, so hours that arrive late or are corrected are
    not lost. A run never imports past a day whose request failed: it stops
    there and the next run starts from the same place.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: OctopusCoordinator,
        account: str,
        single: bool,
    ) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._account = account
        safe_account = slugify(account)
        self._statistic_id = f"{DOMAIN}:energy_consumption_{safe_account}"
        self._name = "Consumo Electrico" if single else f"Consumo Electrico ({account})"
        self._remove_listener: Callable[[], None] | None = None
        self._lock = asyncio.Lock()
        self._last_lookback: datetime | None = None

    async def async_setup(self) -> None:
        """Run an initial sync and subscribe to coordinator updates."""
        await self.async_import()
        self._remove_listener = self._coordinator.async_add_listener(self._schedule_update)

    def close(self) -> None:
        """Unsubscribe from coordinator updates."""
        if self._remove_listener:
            self._remove_listener()
            self._remove_listener = None

    def _schedule_update(self) -> None:
        """Schedule processing for the latest coordinator data."""
        self._hass.async_create_task(self.async_import())

    async def async_import(self) -> None:
        prefix = f"OctopusConsumptionStats[{self._account}]"
        if self._lock.locked():
            # Every run re-reads its whole window, so the one in progress
            # already covers whatever this one would have done.
            _LOGGER.debug("%s: import already running, skipping", prefix)
            return
        async with self._lock:
            try:
                await self._async_import(prefix)
            except Exception as err:  # pylint: disable=broad-except
                _LOGGER.exception(
                    "%s: error importing consumption statistics: %s", prefix, err
                )

    async def _async_import(self, prefix: str) -> None:
        now = dt_util.utcnow()
        today = now.date()
        lookback = (
            self._last_lookback is None
            or now - self._last_lookback >= STATISTICS_LOOKBACK_INTERVAL
        )

        existing = await self._async_existing_rows(
            STATISTICS_LOOKBACK_DAYS if lookback else 0
        )
        if existing:
            # The first stored row in the window is the anchor the sums are
            # rebuilt from, so its day is where the API is read from.
            day = existing[0][0].date()
        else:
            # Nothing stored yet: backfill the current month.
            day = today.replace(day=1)
        first_day = day

        readings: dict[datetime, float] = {}
        skipped = 0
        failed_day = None
        while day <= today:
            day_start = datetime.combine(day, time.min, dt_util.UTC)
            fetched = await self._coordinator.async_fetch_hourly_consumption(
                self._account, day_start, day_start + timedelta(days=1)
            )
            if fetched is None:
                # Importing later days would move the newest stored hour past
                # this one, and it would never be asked for again.
                failed_day = day
                break
            parsed, bad = parse_measurements(fetched)
            readings.update(parsed)
            skipped += bad
            day += timedelta(days=1)

        if skipped:
            _LOGGER.warning(
                "%s: skipped %d measurement(s) with a missing or off-the-hour "
                "start, or a non-numeric value",
                prefix,
                skipped,
            )

        statistics = build_statistics(readings, existing)
        if statistics:
            metadata = {
                "has_sum": True,
                "name": self._name,
                "source": DOMAIN,
                "statistic_id": self._statistic_id,
                "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                "unit_class": "energy",
                "mean_type": 0,
            }
            async_add_external_statistics(self._hass, metadata, statistics)

        if failed_day is None and lookback:
            self._last_lookback = now

        _LOGGER.debug(
            "%s: read %s to %s (%s), %d reading(s), %d stored row(s) in window, "
            "wrote %d row(s)%s",
            prefix,
            first_day,
            today if failed_day is None else failed_day - timedelta(days=1),
            "with look-back" if lookback else "newest day only",
            len(readings),
            len(existing),
            len(statistics),
            "" if failed_day is None else f"; request for {failed_day} failed, will retry",
        )

    async def _async_existing_rows(
        self, lookback_days: int
    ) -> list[tuple[datetime, float]]:
        """Stored rows from ``lookback_days`` before the newest one, oldest first."""
        recorder = get_instance(self._hass)
        last = await recorder.async_add_executor_job(
            get_last_statistics, self._hass, 1, self._statistic_id, True, {"sum"}
        )
        last_rows = last.get(self._statistic_id)
        if not last_rows:
            return []

        newest = dt_util.utc_from_timestamp(last_rows[0]["start"])
        window_start = datetime.combine(
            newest.date() - timedelta(days=lookback_days), time.min, dt_util.UTC
        )
        result = await recorder.async_add_executor_job(
            statistics_during_period,
            self._hass,
            window_start,
            None,
            {self._statistic_id},
            "hour",
            None,
            {"sum"},
        )
        return sorted(
            (dt_util.utc_from_timestamp(row["start"]), float(row["sum"]))
            for row in result.get(self._statistic_id, [])
            if row.get("sum") is not None
        )
