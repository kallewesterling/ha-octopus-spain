import logging
from typing import Any, Mapping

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

from .coordinator import OctopusCoordinator
from .runtime import OctopusSpainConfigEntry
from .statistics import OctopusConsumptionStatisticsImporter

_LOGGER = logging.getLogger(__name__)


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
