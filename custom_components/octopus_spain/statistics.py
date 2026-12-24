"""Import hourly consumption into Home Assistant's long-term statistics.

``async_setup_statistics`` starts an import for every account when the config
entry is set up and after every coordinator update. The imports are background
tasks of the config entry: setup does not wait for them, and unloading the
entry cancels one that is still running.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN, HOURLY_CONSUMPTION_DAYS
from .coordinator import OctopusCoordinator
from .lib.consumption import build_statistics, month_start, parse_measurements
from .runtime import OctopusSpainConfigEntry

_LOGGER = logging.getLogger(__name__)

# How far back from the newest stored hour the importer re-reads the API, to
# pick up hours that were published late or corrected afterwards.
STATISTICS_LOOKBACK_DAYS = 10
# The look-back costs one request per day, so it runs once in this interval.
# Other runs only re-read from the day of the newest stored hour.
STATISTICS_LOOKBACK_INTERVAL = timedelta(hours=24)


@callback
def async_setup_statistics(
    hass: HomeAssistant, entry: OctopusSpainConfigEntry
) -> None:
    """Import the statistics of every account, now and after each update.

    Call it once the coordinator has data. It returns at once; the imports run
    in the background.
    """
    coordinator = entry.runtime_data.coordinator
    importers: dict[str, OctopusConsumptionStatisticsImporter] = {}

    @callback
    def _async_start_imports() -> None:
        if not coordinator.last_update_success:
            # Listeners are told about a failed update too. The data is then
            # that of an earlier update, which has been imported already.
            return
        accounts = coordinator.data
        for account in accounts:
            importer = importers.get(account)
            if importer is None:
                # At setup, or an account the API lists for the first time.
                importer = OctopusConsumptionStatisticsImporter(
                    hass=hass,
                    coordinator=coordinator,
                    account=account,
                    single=len(accounts) == 1,
                )
                importers[account] = importer
            entry.async_create_background_task(
                hass,
                importer.async_import(),
                name=f"{DOMAIN} statistics import {account}",
            )

    _async_start_imports()
    entry.async_on_unload(coordinator.async_add_listener(_async_start_imports))


class OctopusConsumptionStatisticsImporter:
    """Feed hourly consumption from the API into long-term statistics.

    Each run reads a stretch of days ending today and brings the stored rows in
    line with it, so hours that arrive late or are corrected are not lost. The
    days the coordinator fetched in its last update are taken from its data;
    the importer only requests the days that are not among them. A run never
    imports past a day whose request failed, whoever made the request: it
    stops there and the next run starts from the same place.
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
        self._lock = asyncio.Lock()
        self._last_lookback: datetime | None = None

    async def async_import(self) -> None:
        """Run one import, unless one is already running for this account.

        Safe to cancel: the lock is released, and nothing is written, because
        the rows are handed to the recorder in one call after the last request.
        """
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
        not_before: datetime | None = None
        if existing:
            # The first stored row in the window is the anchor the sums are
            # rebuilt from, so its day is where the API is read from.
            day = existing[0][0].date()
        else:
            # Nothing stored yet: backfill the current month, which starts at
            # midnight in Spain. That is late in the evening of the day before
            # in UTC, so that day is read too and its earlier hours dropped.
            not_before = month_start(now)
            day = not_before.date()
        first_day = day

        # What the coordinator's last update fetched for this account, per UTC
        # day; None for a day whose request failed.
        account_data = (self._coordinator.data or {}).get(self._account) or {}
        coordinator_days = account_data.get(HOURLY_CONSUMPTION_DAYS) or {}

        readings: dict[datetime, float] = {}
        skipped = 0
        requested = 0
        failed_day = None
        while day <= today:
            if day in coordinator_days:
                fetched = coordinator_days[day]
            else:
                requested += 1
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

        if not_before is not None:
            readings = {
                start: value
                for start, value in readings.items()
                if start >= not_before
            }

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
                "unit_class": EnergyConverter.UNIT_CLASS,
                "mean_type": StatisticMeanType.NONE,
            }
            async_add_external_statistics(self._hass, metadata, statistics)

        if failed_day is None and lookback:
            self._last_lookback = now

        _LOGGER.debug(
            "%s: read %s to %s (%s, %d request(s) of its own), %d reading(s), "
            "%d stored row(s) in window, wrote %d row(s)%s",
            prefix,
            first_day,
            today if failed_day is None else failed_day - timedelta(days=1),
            "with look-back" if lookback else "newest day only",
            requested,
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
