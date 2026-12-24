import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import Any, Mapping, Callable

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    CURRENCY_EURO,
    UnitOfEnergy,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from .const import DOMAIN
from .coordinator import OctopusCoordinator
from .lib.consumption import build_statistics, parse_measurements
from .runtime import OctopusSpainConfigEntry

_LOGGER = logging.getLogger(__name__)

# How far back from the newest stored hour the importer re-reads the API, to
# pick up hours that were published late or corrected afterwards.
STATISTICS_LOOKBACK_DAYS = 10
# The look-back costs one request per day, so it runs once in this interval.
# Other runs only re-read from the day of the newest stored hour.
STATISTICS_LOOKBACK_INTERVAL = timedelta(hours=24)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OctopusSpainConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    # The first refresh has already run in the integration's async_setup_entry.
    coordinator = entry.runtime_data.coordinator

    sensors = []
    accounts = list(coordinator.data)
    _LOGGER.info(
        "async_setup_entry: coordinator data after first refresh — accounts=%s",
        accounts if accounts else "(none — no sensors will be created)",
    )
    if not accounts:
        _LOGGER.warning(
            "async_setup_entry: coordinator returned no account data; "
            "no sensor entities will be registered. Check HA logs for login/API errors."
        )
    single_account = len(accounts) == 1
    for account in accounts:
        sensors.append(
            OctopusWallet(account, "solar_wallet", "Solar Wallet", coordinator, single_account)
        )
        sensors.append(
            OctopusWallet(
                account, "octopus_credit", "Octopus Credit", coordinator, single_account
            )
        )
        sensors.append(OctopusInvoice(account, coordinator, single_account))
        sensors.append(OctopusConsumption(account, coordinator, single_account))
    for account in accounts:
        importer = OctopusConsumptionStatisticsImporter(
            hass=hass,
            coordinator=coordinator,
            account=account,
            single=single_account,
        )
        await importer.async_setup()
        entry.async_on_unload(importer.close)

    async_add_entities(sensors)


class OctopusWallet(CoordinatorEntity[OctopusCoordinator], SensorEntity):

    def __init__(
        self,
        account: str,
        key: str,
        name: str,
        coordinator: OctopusCoordinator,
        single: bool,
    ) -> None:
        super().__init__(coordinator=coordinator)
        self._state = None
        self._key = key
        self._account = account
        self._attrs: Mapping[str, Any] = {}
        self._attr_name = name if single else f"{name} ({account})"
        self._attr_unique_id = f"{key}_{account}"
        self.entity_description = SensorEntityDescription(
            key=f"{key}_{account}",
            icon="mdi:piggy-bank-outline",
            native_unit_of_measurement=CURRENCY_EURO,
            state_class=SensorStateClass.MEASUREMENT
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._handle_coordinator_update()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        account_data = self.coordinator.data.get(self._account, {})
        self._state = account_data.get(self._key)
        self.async_write_ha_state()

    @property
    def native_value(self) -> StateType:
        return self._state


class OctopusInvoice(CoordinatorEntity[OctopusCoordinator], SensorEntity):

    def __init__(self, account: str, coordinator: OctopusCoordinator, single: bool) -> None:
        super().__init__(coordinator=coordinator)
        self._state = None
        self._account = account
        self._attrs: Mapping[str, Any] = {}
        self._attr_name = "Última Factura Octopus" if single else f"Última Factura Octopus ({account})"
        self._attr_unique_id = f"last_invoice_{account}"
        self.entity_description = SensorEntityDescription(
            key=f"last_invoice_{account}",
            icon="mdi:currency-eur",
            native_unit_of_measurement=CURRENCY_EURO,
            state_class=SensorStateClass.MEASUREMENT
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._handle_coordinator_update()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        account_data = self.coordinator.data.get(self._account, {})
        data = account_data.get('last_invoice', {})
        self._state = data.get('amount')
        self._attrs = {
            'Inicio': data.get('start'),
            'Fin': data.get('end'),
            'Emitida': data.get('issued')
        }
        self.async_write_ha_state()

    @property
    def native_value(self) -> StateType:
        return self._state

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        return self._attrs


class OctopusConsumption(CoordinatorEntity[OctopusCoordinator], SensorEntity):
    """Sensor showing the latest hourly power consumption."""

    def __init__(self, account: str, coordinator: OctopusCoordinator, single: bool) -> None:
        super().__init__(coordinator=coordinator)
        self._state = None
        self._account = account
        self._attrs: Mapping[str, Any] = {}
        self._attr_name = "Consumo por Hora" if single else f"Consumo por Hora ({account})"
        self._attr_unique_id = f"hourly_consumption_{account}"
        self.entity_description = SensorEntityDescription(
            key=f"hourly_consumption_{account}",
            icon="mdi:lightning-bolt",
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            state_class=SensorStateClass.MEASUREMENT,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._handle_coordinator_update()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        hourly_data = self.coordinator.data.get(self._account, {}).get("hourly_consumption", [])

        if hourly_data:
            # Get the most recent measurement
            latest = hourly_data[-1]
            self._state = latest.get("value")
            self._attrs = {
                "start_time": latest.get("startAt"),
                "end_time": latest.get("endAt"),
                "unit": latest.get("unit"),
                "measurement_count": len(hourly_data),
            }
        else:
            self._state = None
            self._attrs = {}

        self.async_write_ha_state()

    @property
    def native_value(self) -> StateType:
        return self._state

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        return self._attrs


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
        await self._async_process_update()
        self._remove_listener = self._coordinator.async_add_listener(self._schedule_update)

    def close(self) -> None:
        """Unsubscribe from coordinator updates."""
        if self._remove_listener:
            self._remove_listener()
            self._remove_listener = None

    def _schedule_update(self) -> None:
        """Schedule processing for the latest coordinator data."""
        self._hass.async_create_task(self._async_process_update())

    async def _async_process_update(self) -> None:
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
