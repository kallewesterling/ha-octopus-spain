import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import Any, Mapping, Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    CURRENCY_EURO,
    UnitOfEnergy,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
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
        importer = OctopusConsumptionStatisticsImporter(
            hass=hass,
            coordinator=coordinator,
            account=account,
            single=single_account,
        )
        await importer.async_setup()
        entry.async_on_unload(importer.close)

    known_accounts: set[str] = set()

    @callback
    def _async_add_new_accounts() -> None:
        """Create the sensors of every account that has none yet.

        Runs once here and again after each coordinator update, so an account
        that shows up later gets its sensors without a reload. The sensors of
        an account that is no longer listed are left alone: they report
        themselves unavailable and keep their place in the registry.
        """
        new_accounts = [
            account for account in coordinator.data if account not in known_accounts
        ]
        if not new_accounts:
            return
        known_accounts.update(new_accounts)
        async_add_entities(
            [
                OctopusSensor(coordinator, account, description)
                for account in new_accounts
                for description in SENSORS
            ]
        )

    _async_add_new_accounts()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_accounts))


@dataclass(frozen=True, kw_only=True)
class OctopusSensorDescription(SensorEntityDescription):
    """One sensor of an account, and how to read it from the account's data.

    Both functions get the account's entry in ``coordinator.data``: the output
    of ``parse_account_summary`` plus ``hourly_consumption``, or ``{}``.
    """

    value_fn: Callable[[Mapping[str, Any]], StateType]
    attributes_fn: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None


def _invoice_amount(data: Mapping[str, Any]) -> StateType:
    return (data.get("last_invoice") or {}).get("amount")


def _invoice_attributes(data: Mapping[str, Any]) -> Mapping[str, Any]:
    invoice = data.get("last_invoice") or {}
    # Spanish names on purpose: users' cards and automations read them.
    return {
        "Inicio": invoice.get("start"),
        "Fin": invoice.get("end"),
        "Emitida": invoice.get("issued"),
    }


def _reading_start(reading: Any) -> datetime | None:
    """When a raw measurement starts; ``None`` if it does not say."""
    start = reading.get("startAt") if isinstance(reading, Mapping) else None
    if not isinstance(start, str):
        return None
    try:
        parsed = datetime.fromisoformat(start)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # The query asks for timezone "Etc/GMT", so a naive value is UTC.
        parsed = parsed.replace(tzinfo=dt_util.UTC)
    return parsed


def _latest_reading(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The fetched measurement with the newest start, or ``None``.

    Chosen by ``startAt`` and not by position, because nothing promises that
    the list is in ascending order. A measurement without a usable start
    cannot be placed in time and is passed over.
    """
    latest: Mapping[str, Any] | None = None
    latest_start: datetime | None = None
    for reading in data.get("hourly_consumption") or []:
        start = _reading_start(reading)
        if start is not None and (latest_start is None or start >= latest_start):
            latest, latest_start = reading, start
    return latest


def _consumption_value(data: Mapping[str, Any]) -> StateType:
    latest = _latest_reading(data)
    if latest is None:
        return None
    try:
        return float(latest.get("value"))
    except (TypeError, ValueError):
        return None


def _consumption_attributes(data: Mapping[str, Any]) -> Mapping[str, Any]:
    latest = _latest_reading(data)
    if latest is None:
        return {}
    return {
        "start_time": latest.get("startAt"),
        "end_time": latest.get("endAt"),
        "unit": latest.get("unit"),
        "measurement_count": len(data.get("hourly_consumption") or []),
    }


# The key of each sensor is also the first part of its unique ID, so a key
# must never change: see OctopusSensor.
SENSORS: tuple[OctopusSensorDescription, ...] = (
    OctopusSensorDescription(
        key="solar_wallet",
        translation_key="solar_wallet",
        icon="mdi:piggy-bank-outline",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        # The only state class Home Assistant accepts for a monetary sensor.
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda data: data.get("solar_wallet"),
    ),
    OctopusSensorDescription(
        key="octopus_credit",
        translation_key="octopus_credit",
        icon="mdi:piggy-bank-outline",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda data: data.get("octopus_credit"),
    ),
    OctopusSensorDescription(
        key="last_invoice",
        translation_key="last_invoice",
        icon="mdi:currency-eur",
        native_unit_of_measurement=CURRENCY_EURO,
        # Not a monetary sensor: that device class only allows the state class
        # "total", and the amount of the latest invoice is not a balance that
        # runs on from one invoice to the next. "measurement" keeps Home
        # Assistant recording the amount over time, invoice after invoice, as
        # it did before, so an existing install keeps that history.
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_invoice_amount,
        attributes_fn=_invoice_attributes,
    ),
    OctopusSensorDescription(
        key="hourly_consumption",
        translation_key="hourly_consumption",
        icon="mdi:lightning-bolt",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        # No state class: this is the consumption of one hour that is usually
        # a day or more old by the time it is fetched, so a mean, minimum or
        # maximum over the time it was on show would describe nothing. The
        # hour-by-hour figures are in the imported statistic.
        value_fn=_consumption_value,
        attributes_fn=_consumption_attributes,
    ),
)


class OctopusSensor(CoordinatorEntity[OctopusCoordinator], SensorEntity):
    """A sensor of one account, read from the coordinator's data on demand."""

    entity_description: OctopusSensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: OctopusCoordinator,
        account: str,
        description: OctopusSensorDescription,
    ) -> None:
        super().__init__(coordinator=coordinator)
        self.entity_description = description
        self._account = account
        # The entity registry finds an entity by this ID, so its format must
        # stay as it is: changing it would give every user a new entity and
        # orphan the old one together with its history.
        self._attr_unique_id = f"{description.key}_{account}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, account)},
            name=f"Octopus Energy {account}",
            manufacturer="Octopus Energy España",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def _account_data(self) -> Mapping[str, Any]:
        return self.coordinator.data.get(self._account) or {}

    @property
    def available(self) -> bool:
        """Unavailable while the update fails or the account is not listed."""
        return super().available and self._account in self.coordinator.data

    @property
    def native_value(self) -> StateType:
        return self.entity_description.value_fn(self._account_data)

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self._account_data)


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
