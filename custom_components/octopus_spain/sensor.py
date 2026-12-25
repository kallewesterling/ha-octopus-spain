import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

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
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import OctopusCoordinator
from .runtime import OctopusSpainConfigEntry

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OctopusSpainConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    # The first refresh has already run in the integration's async_setup_entry.
    coordinator = entry.runtime_data.coordinator

    registry = er.async_get(hass)
    # (account, sensor key) of every sensor that exists.
    known: set[tuple[str, str]] = set()

    @callback
    def _async_sync_sensors() -> None:
        """Bring the sensors in line with the accounts and their ledgers.

        Runs once here and again after each coordinator update, so an account
        or a ledger that shows up later gets its sensors without a reload.

        A sensor that depends on a ledger is removed again when the account's
        summary shows that the ledger is gone, and so is one that an older
        release registered for an account without the ledger. Nothing is
        removed on the strength of a summary that could not be read. The
        sensors of an account that is no longer listed are left alone: they
        report themselves unavailable and keep their place in the registry.
        """
        new: list[OctopusSensor] = []
        for account, data in coordinator.data.items():
            data = data or {}
            for description in SENSORS:
                sensor = (account, description.key)
                if description.exists_fn(data):
                    if sensor not in known:
                        known.add(sensor)
                        new.append(OctopusSensor(coordinator, account, description))
                elif _summary_is_known(data):
                    known.discard(sensor)
                    entity_id = registry.async_get_entity_id(
                        "sensor", DOMAIN, _unique_id(description, account)
                    )
                    if entity_id is not None:
                        _LOGGER.debug(
                            "Removing %s: account %s has no ledger for it",
                            entity_id,
                            account,
                        )
                        registry.async_remove(entity_id)
        if new:
            _LOGGER.debug("Adding sensors %s", [sensor.unique_id for sensor in new])
            async_add_entities(new)

    _async_sync_sensors()
    entry.async_on_unload(coordinator.async_add_listener(_async_sync_sensors))


def _summary_is_known(data: Mapping[str, Any]) -> bool:
    """Return True if ``data`` holds an account summary that was read.

    ``octopus_credit`` is in every parsed summary, also as ``None``. It is
    missing for an account whose summary has never been read, and for one
    without any of the ledgers the sensors are built from.
    """
    return "octopus_credit" in data


@dataclass(frozen=True, kw_only=True)
class OctopusSensorDescription(SensorEntityDescription):
    """One sensor of an account, and how to read it from the account's data.

    Both functions get the account's entry in ``coordinator.data``: the output
    of ``parse_account_summary`` plus ``hourly_consumption``, or ``{}``.
    """

    value_fn: Callable[[Mapping[str, Any]], StateType]
    attributes_fn: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None
    # Whether the account has what this sensor shows. The default is a sensor
    # every account gets; one that depends on a ledger says so here.
    exists_fn: Callable[[Mapping[str, Any]], bool] = lambda data: True


def _unique_id(description: SensorEntityDescription, account: str) -> str:
    """The unique ID of an account's sensor.

    The entity registry finds an entity by this ID, so its format must stay as
    it is: changing it would give every user a new entity and orphan the old
    one together with its history.
    """
    return f"{description.key}_{account}"


def _invoice_amount(key: str) -> Callable[[Mapping[str, Any]], StateType]:
    """Return the value function for the bill stored under ``key``."""
    return lambda data: (data.get(key) or {}).get("amount")


def _invoice_attributes(
    key: str,
) -> Callable[[Mapping[str, Any]], Mapping[str, Any]]:
    """Return the attributes function for the bill stored under ``key``."""

    def attributes(data: Mapping[str, Any]) -> Mapping[str, Any]:
        invoice = data.get(key) or {}
        # Spanish names on purpose: users' cards and automations read them.
        return {
            "Inicio": invoice.get("start"),
            "Fin": invoice.get("end"),
            "Emitida": invoice.get("issued"),
            # In euros. The state is the gross total (see _last_bill).
            "Importe neto": invoice.get("net"),
            "Impuestos": invoice.get("tax"),
            "Importe bruto": invoice.get("gross"),
        }

    return attributes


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
        # Only for an account with a solar wallet ledger.
        exists_fn=lambda data: "solar_wallet" in data,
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
        value_fn=_invoice_amount("last_invoice"),
        attributes_fn=_invoice_attributes("last_invoice"),
    ),
    # The two gas sensors mirror the two above, for an account with a gas
    # ledger.
    OctopusSensorDescription(
        key="gas_credit",
        translation_key="gas_credit",
        icon="mdi:piggy-bank-outline",
        native_unit_of_measurement=CURRENCY_EURO,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda data: data.get("gas_credit"),
        exists_fn=lambda data: "gas_credit" in data,
    ),
    OctopusSensorDescription(
        key="last_gas_invoice",
        translation_key="last_gas_invoice",
        icon="mdi:currency-eur",
        native_unit_of_measurement=CURRENCY_EURO,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_invoice_amount("last_gas_invoice"),
        attributes_fn=_invoice_attributes("last_gas_invoice"),
        exists_fn=lambda data: "last_gas_invoice" in data,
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
        self._attr_unique_id = _unique_id(description, account)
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
