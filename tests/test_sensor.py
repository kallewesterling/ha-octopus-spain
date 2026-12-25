"""The sensor entities: identity, device, names, values and accounts over time.

Run through Home Assistant's own test harness. Needs
``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed. The two checks of the translation files at
the bottom only read the JSON files.
"""

import json
import logging
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN  # noqa: E402
from homeassistant.core import HomeAssistant, State  # noqa: E402
from homeassistant.helpers import device_registry as dr  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from octopy.exceptions import OctopyException  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
)

from custom_components.octopus_spain.const import (  # noqa: E402
    CONF_APIKEY,
    CONF_AUTH_TYPE,
    CONF_EMAIL,
    CONF_PASSWORD,
    DOMAIN,
)

ACCOUNT = "A-11111111"
OTHER = "A-22222222"
LOGIN = "custom_components.octopus_spain.coordinator.AsyncKrakenGraphQLClient.login"
# The statistics importer is kept out of these tests. This is the only place
# in this file that says where it lives.
IMPORTER_SETUP = (
    "custom_components.octopus_spain.statistics."
    "OctopusConsumptionStatisticsImporter.async_import"
)

# The sensors of an account. The unique ID of each is "<key>_<account>".
KEYS = ["solar_wallet", "octopus_credit", "last_invoice", "hourly_consumption"]

# entity.sensor.<key>.name in translations/<language>.json.
NAMES = {
    "en": {
        "solar_wallet": "Solar Wallet",
        "octopus_credit": "Octopus Credit",
        "last_invoice": "Last invoice",
        "hourly_consumption": "Latest hourly consumption",
    },
    "es": {
        # A product name, the same in both languages.
        "solar_wallet": "Solar Wallet",
        "octopus_credit": "Crédito Octopus",
        "last_invoice": "Última factura",
        "hourly_consumption": "Último consumo horario",
    },
}

TRANSLATIONS = (
    Path(__file__).parent.parent / "custom_components" / DOMAIN / "translations"
)

uses_home_assistant = pytest.mark.usefixtures("enable_custom_integrations")


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Octopus Spain",
        data={
            CONF_AUTH_TYPE: "apikey",
            CONF_APIKEY: "test-key",
            CONF_EMAIL: None,
            CONF_PASSWORD: None,
        },
    )


def _summary(credit: int = 500, wallet: int = 200, gross_total: int = 4500) -> dict:
    """A raw account summary with one invoice, for January 2026.

    Timestamps carry the Spanish winter offset and stay clear of midnight, so
    the dates do not depend on how the parser treats time zones.
    """
    return {
        "ledgers": [
            {
                "ledgerType": "SPAIN_ELECTRICITY_LEDGER",
                "balance": credit,
                "statements": {
                    "edges": [
                        {
                            "node": {
                                "firstIssuedAt": "2026-02-01T10:00:00+01:00",
                                "startAt": "2026-01-01T12:00:00+01:00",
                                "endAt": "2026-01-28T12:00:00+01:00",
                                "totalCharges": {
                                    "netTotal": gross_total - 1000,
                                    "taxTotal": 1000,
                                    "grossTotal": gross_total,
                                },
                            }
                        }
                    ]
                },
            },
            {"ledgerType": "SOLAR_WALLET_LEDGER", "balance": wallet},
        ]
    }


# The states for _summary() and for _summary(**_OTHER_SUMMARY).
VALUES = {"solar_wallet": "2.0", "octopus_credit": "5.0", "last_invoice": "45.0"}
_OTHER_SUMMARY = {"credit": 600, "wallet": 300, "gross_total": 5000}
OTHER_VALUES = {"solar_wallet": "3.0", "octopus_credit": "6.0", "last_invoice": "50.0"}


def _client(responses: dict) -> AsyncMock:
    """An octopy client whose accounts and their summaries are ``responses``.

    Add or remove an account between refreshes to make it appear or disappear.
    """
    client = AsyncMock()
    client.account_numbers.side_effect = lambda: list(responses)
    client.account_summary.side_effect = lambda account: responses[account]
    client.hourly_consumption.return_value = []
    return client


@asynccontextmanager
async def _loaded(
    hass: HomeAssistant, client: AsyncMock, entry: MockConfigEntry | None = None
):
    """Set the entry up, yield it, and unload it afterwards.

    The login patch stays active throughout: every refresh logs in again.
    """
    if entry is None:
        entry = _entry()
        entry.add_to_hass(hass)
    with (
        patch(LOGIN, AsyncMock(return_value=client)),
        patch(IMPORTER_SETUP, AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        try:
            yield entry
        finally:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


def _unique_ids(hass: HomeAssistant, entry: MockConfigEntry) -> set[str]:
    """Unique IDs of the entities registered for the entry."""
    return {
        registered.unique_id
        for registered in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }


def _registered(hass: HomeAssistant, key: str, account: str) -> er.RegistryEntry:
    """Registry entry of the sensor with unique ID ``<key>_<account>``."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{key}_{account}")
    assert entity_id is not None, f"no sensor {key}_{account}"
    return registry.async_get(entity_id)


def _state(hass: HomeAssistant, key: str, account: str) -> State:
    """State of the sensor with unique ID ``<key>_<account>``."""
    entity_id = _registered(hass, key, account).entity_id
    state = hass.states.get(entity_id)
    assert state is not None, f"no state for {entity_id}"
    return state


def _values(hass: HomeAssistant, account: str) -> dict[str, str]:
    return {key: _state(hass, key, account).state for key in VALUES}


def _device(
    hass: HomeAssistant, entry: MockConfigEntry, account: str
) -> dr.DeviceEntry:
    """The entry's device for the account, identified by ``(DOMAIN, account)``."""
    devices = [
        device
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        if device.identifiers == {(DOMAIN, account)}
    ]
    assert len(devices) == 1, f"{len(devices)} devices for {account}"
    return devices[0]


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
    ]


# --- Identity ----------------------------------------------------------------


@uses_home_assistant
async def test_unique_ids_keep_their_format(hass: HomeAssistant) -> None:
    """The four unique IDs are what every release so far has registered.

    The entity registry finds an entity by its unique ID. Changing one of these
    gives every user a new entity and orphans the old one with its history.
    """
    async with _loaded(hass, _client({ACCOUNT: _summary()})) as entry:
        assert _unique_ids(hass, entry) == {
            "solar_wallet_A-11111111",
            "octopus_credit_A-11111111",
            "last_invoice_A-11111111",
            "hourly_consumption_A-11111111",
        }


@uses_home_assistant
async def test_entities_of_an_existing_install_keep_their_entity_ids(
    hass: HomeAssistant,
) -> None:
    """Entities registered by an older release keep their IDs and join the device.

    Their displayed name changes to "<device> <sensor>", unless the user gave
    the entity a name of their own.
    """
    entry = _entry()
    entry.add_to_hass(hass)
    # What a release without devices left in the registry for one account.
    old_entity_ids = {
        "solar_wallet": "sensor.solar_wallet",
        "octopus_credit": "sensor.octopus_credit",
        "last_invoice": "sensor.ultima_factura_octopus",
        "hourly_consumption": "sensor.consumo_por_hora",
    }
    registry = er.async_get(hass)
    for key, entity_id in old_entity_ids.items():
        registered = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{key}_{ACCOUNT}",
            config_entry=entry,
            suggested_object_id=entity_id.removeprefix("sensor."),
        )
        assert registered.entity_id == entity_id
    registry.async_update_entity("sensor.octopus_credit", name="Mi crédito")

    async with _loaded(hass, _client({ACCOUNT: _summary()}), entry):
        device = _device(hass, entry, ACCOUNT)
        assert len(hass.states.async_entity_ids("sensor")) == 4
        for key, entity_id in old_entity_ids.items():
            assert _registered(hass, key, ACCOUNT).entity_id == entity_id
            assert hass.states.get(entity_id) is not None
            assert registry.async_get(entity_id).device_id == device.id

        assert hass.states.get("sensor.solar_wallet").state == "2.0"
        assert (
            hass.states.get("sensor.solar_wallet").name
            == "Octopus Energy A-11111111 Solar Wallet"
        )
        assert hass.states.get("sensor.octopus_credit").name == "Mi crédito"


# --- Sensors that depend on a ledger ------------------------------------------
#
# Solar Wallet needs a solar wallet ledger, and the two gas sensors a gas
# ledger. An account without the ledger does not get the sensor.

BASE_IDS = {
    "octopus_credit_A-11111111",
    "last_invoice_A-11111111",
    "hourly_consumption_A-11111111",
}
SOLAR_IDS = {"solar_wallet_A-11111111"}
GAS_IDS = {"gas_credit_A-11111111", "last_gas_invoice_A-11111111"}
GAS_NAMES = {
    "en": {"gas_credit": "Gas credit", "last_gas_invoice": "Last gas invoice"},
    "es": {"gas_credit": "Crédito de gas", "last_gas_invoice": "Última factura de gas"},
}


def _without_solar() -> dict:
    """A summary whose account has no solar wallet ledger."""
    summary = _summary()
    del summary["ledgers"][1]
    return summary


def _with_gas(summary: dict | None = None) -> dict:
    """A summary with a gas ledger: 7 € of credit and one invoice of 36,30 €."""
    summary = _summary() if summary is None else summary
    summary["ledgers"].append(
        {
            "ledgerType": "SPAIN_GAS_LEDGER",
            "balance": 700,
            "statements": {"edges": []},
            "invoices": {
                "edges": [
                    {
                        "node": {
                            "id": 2001,
                            "firstIssued": "2026-02-11T21:14:00.654321+00:00",
                            "invoicedAmount": -3630,
                            "earliestChargeAt": "2025-12-09T23:00:00+00:00",
                            "latestChargeAt": "2026-02-08T23:00:00+00:00",
                            "totalCharges": {
                                "netTotal": 3000,
                                "taxTotal": 630,
                                "grossTotal": 3630,
                            },
                        }
                    }
                ]
            },
        }
    )
    return summary


@uses_home_assistant
async def test_account_with_a_gas_ledger_gets_gas_sensors(hass: HomeAssistant) -> None:
    async with _loaded(hass, _client({ACCOUNT: _with_gas()})) as entry:
        assert _unique_ids(hass, entry) == BASE_IDS | SOLAR_IDS | GAS_IDS
        device = _device(hass, entry, ACCOUNT)
        for key in ("gas_credit", "last_gas_invoice"):
            assert _registered(hass, key, ACCOUNT).device_id == device.id

        credit = _state(hass, "gas_credit", ACCOUNT)
        assert credit.state == "7.0"
        assert credit.attributes["device_class"] == "monetary"
        assert credit.attributes["state_class"] == "total"
        assert credit.attributes["unit_of_measurement"] == "€"

        invoice = _state(hass, "last_gas_invoice", ACCOUNT)
        assert invoice.state == "36.3"
        assert "device_class" not in invoice.attributes
        assert invoice.attributes["state_class"] == "measurement"
        assert invoice.attributes["unit_of_measurement"] == "€"
        assert invoice.attributes["Inicio"] == date(2025, 12, 10)
        assert invoice.attributes["Fin"] == date(2026, 2, 8)
        assert invoice.attributes["Emitida"] == date(2026, 2, 11)
        assert invoice.attributes["Importe neto"] == 30.0
        assert invoice.attributes["Impuestos"] == 6.3
        assert invoice.attributes["Importe bruto"] == 36.3

        # The electricity sensors are not affected by the gas ledger.
        assert _values(hass, ACCOUNT) == VALUES


@uses_home_assistant
@pytest.mark.parametrize("language", ["en", "es"])
async def test_gas_sensor_names_come_from_the_translation_files(
    hass: HomeAssistant, language: str
) -> None:
    hass.config.language = language
    async with _loaded(hass, _client({ACCOUNT: _with_gas()})):
        for key, name in GAS_NAMES[language].items():
            assert _registered(hass, key, ACCOUNT).original_name == name
            assert _state(hass, key, ACCOUNT).name == f"Octopus Energy {ACCOUNT} {name}"


@uses_home_assistant
async def test_account_without_solar_or_gas_ledger_has_no_such_sensors(
    hass: HomeAssistant,
) -> None:
    async with _loaded(hass, _client({ACCOUNT: _without_solar()})) as entry:
        assert _unique_ids(hass, entry) == BASE_IDS
        assert len(hass.states.async_entity_ids("sensor")) == 3


@uses_home_assistant
async def test_sensors_of_a_ledger_that_appears_later_are_added(
    hass: HomeAssistant,
) -> None:
    responses = {ACCOUNT: _without_solar()}
    async with _loaded(hass, _client(responses)) as entry:
        assert _unique_ids(hass, entry) == BASE_IDS

        responses[ACCOUNT] = _with_gas()
        await _refresh(hass, entry)

        assert _unique_ids(hass, entry) == BASE_IDS | SOLAR_IDS | GAS_IDS
        assert _state(hass, "solar_wallet", ACCOUNT).state == "2.0"
        assert _state(hass, "gas_credit", ACCOUNT).state == "7.0"


@uses_home_assistant
async def test_sensors_of_a_ledger_that_is_gone_are_removed(
    hass: HomeAssistant,
) -> None:
    responses = {ACCOUNT: _with_gas()}
    async with _loaded(hass, _client(responses)) as entry:
        gone = [
            _registered(hass, key, ACCOUNT).entity_id
            for key in ("solar_wallet", "gas_credit", "last_gas_invoice")
        ]

        responses[ACCOUNT] = _without_solar()
        await _refresh(hass, entry)

        assert _unique_ids(hass, entry) == BASE_IDS
        assert [hass.states.get(entity_id) for entity_id in gone] == [None] * 3

        # And back again: the sensors return with the ledgers.
        responses[ACCOUNT] = _with_gas()
        await _refresh(hass, entry)

        assert _unique_ids(hass, entry) == BASE_IDS | SOLAR_IDS | GAS_IDS
        assert _state(hass, "solar_wallet", ACCOUNT).state == "2.0"


@uses_home_assistant
async def test_solar_wallet_left_by_an_older_release_is_removed(
    hass: HomeAssistant,
) -> None:
    """Older releases gave every account a Solar Wallet sensor that read 0."""
    entry = _entry()
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"solar_wallet_{ACCOUNT}",
        config_entry=entry,
        suggested_object_id="solar_wallet",
    )
    assert registry.async_get("sensor.solar_wallet") is not None

    async with _loaded(hass, _client({ACCOUNT: _without_solar()}), entry):
        assert registry.async_get("sensor.solar_wallet") is None
        assert _unique_ids(hass, entry) == BASE_IDS


@uses_home_assistant
async def test_ledger_sensors_are_kept_while_the_accounts_summary_fails(
    hass: HomeAssistant,
) -> None:
    """A failed request says nothing about which ledgers the account has."""
    responses = {ACCOUNT: _with_gas(), OTHER: _summary()}
    async with _loaded(hass, _client(responses)) as entry:
        responses[ACCOUNT] = OctopyException("API down")
        await _refresh(hass, entry)

        assert entry.runtime_data.coordinator.last_update_success is True
        assert _unique_ids(hass, entry) >= BASE_IDS | SOLAR_IDS | GAS_IDS
        assert _state(hass, "solar_wallet", ACCOUNT).state == "2.0"
        assert _state(hass, "gas_credit", ACCOUNT).state == "7.0"


@uses_home_assistant
async def test_registered_ledger_sensor_is_kept_when_the_first_summary_fails(
    hass: HomeAssistant,
) -> None:
    """Nothing is removed before the account's ledgers have been seen once."""
    entry = _entry()
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"solar_wallet_{ACCOUNT}",
        config_entry=entry,
        suggested_object_id="solar_wallet",
    )
    responses = {ACCOUNT: OctopyException("API down"), OTHER: _summary()}

    async with _loaded(hass, _client(responses), entry):
        assert registry.async_get("sensor.solar_wallet") is not None

        responses[ACCOUNT] = _summary()
        await _refresh(hass, entry)

        assert hass.states.get("sensor.solar_wallet").state == "2.0"


# --- Devices -----------------------------------------------------------------


@uses_home_assistant
async def test_one_device_per_account(hass: HomeAssistant) -> None:
    """Each account is a device, and its four sensors belong to it."""
    responses = {ACCOUNT: _summary(), OTHER: _summary()}
    async with _loaded(hass, _client(responses)) as entry:
        devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        assert {frozenset(device.identifiers) for device in devices} == {
            frozenset({(DOMAIN, ACCOUNT)}),
            frozenset({(DOMAIN, OTHER)}),
        }

        for account in (ACCOUNT, OTHER):
            device = _device(hass, entry, account)
            assert device.name == f"Octopus Energy {account}"
            assert device.manufacturer == "Octopus Energy España"
            assert device.entry_type is dr.DeviceEntryType.SERVICE
            for key in KEYS:
                assert _registered(hass, key, account).device_id == device.id

        registered = er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        assert len(registered) == 8
        assert all(entity.device_id is not None for entity in registered)


# --- Names -------------------------------------------------------------------


@uses_home_assistant
@pytest.mark.parametrize("language", ["en", "es"])
async def test_names_come_from_the_translation_files(
    hass: HomeAssistant, language: str
) -> None:
    """A sensor is named "<device> <translated name>" in the configured language."""
    hass.config.language = language
    async with _loaded(hass, _client({ACCOUNT: _summary()})):
        for key, name in NAMES[language].items():
            registered = _registered(hass, key, ACCOUNT)
            assert registered.has_entity_name is True
            assert registered.translation_key == key
            assert registered.original_name == name
            assert _state(hass, key, ACCOUNT).name == f"Octopus Energy {ACCOUNT} {name}"


@uses_home_assistant
@pytest.mark.parametrize("accounts", [[ACCOUNT], [ACCOUNT, OTHER]])
async def test_names_do_not_depend_on_the_number_of_accounts(
    hass: HomeAssistant, accounts: list[str]
) -> None:
    """An account's sensors are named the same with one account or with two."""
    async with _loaded(hass, _client({account: _summary() for account in accounts})):
        assert (
            _state(hass, "solar_wallet", ACCOUNT).name
            == "Octopus Energy A-11111111 Solar Wallet"
        )
        assert (
            _state(hass, "last_invoice", ACCOUNT).name
            == "Octopus Energy A-11111111 Last invoice"
        )


@uses_home_assistant
async def test_entity_ids_of_a_new_install(hass: HomeAssistant) -> None:
    """New entities get their entity ID from the device and the English name."""
    async with _loaded(hass, _client({ACCOUNT: _summary()})):
        assert sorted(hass.states.async_entity_ids("sensor")) == [
            "sensor.octopus_energy_a_11111111_last_invoice",
            "sensor.octopus_energy_a_11111111_latest_hourly_consumption",
            "sensor.octopus_energy_a_11111111_octopus_credit",
            "sensor.octopus_energy_a_11111111_solar_wallet",
        ]


# --- Values ------------------------------------------------------------------


@uses_home_assistant
async def test_last_invoice_is_read_from_the_ledgers_invoices(
    hass: HomeAssistant,
) -> None:
    """A ledger billed with invoices has no statements: the sensor shows the invoice."""
    summary = _summary()
    electricity = summary["ledgers"][0]
    electricity["statements"] = {"edges": []}
    electricity["invoices"] = {
        "edges": [
            {
                "node": {
                    "id": 1002,
                    "firstIssued": "2026-03-12T21:15:00.123456+00:00",
                    "invoicedAmount": -4840,
                    "earliestChargeAt": "2026-02-08T23:00:00+00:00",
                    "latestChargeAt": "2026-03-09T23:00:00+00:00",
                    "totalCharges": {
                        "netTotal": 4000,
                        "taxTotal": 840,
                        "grossTotal": 4840,
                    },
                }
            }
        ]
    }
    async with _loaded(hass, _client({ACCOUNT: summary})):
        state = _state(hass, "last_invoice", ACCOUNT)

        assert state.state == "48.4"
        assert state.attributes["Inicio"] == date(2026, 2, 9)
        assert state.attributes["Fin"] == date(2026, 3, 9)
        assert state.attributes["Emitida"] == date(2026, 3, 12)
        assert state.attributes["Importe neto"] == 40.0
        assert state.attributes["Impuestos"] == 8.4
        assert state.attributes["Importe bruto"] == 48.4


@uses_home_assistant
async def test_money_sensors_show_the_coordinator_data(hass: HomeAssistant) -> None:
    """Wallet, credit and invoice come through, the invoice with its dates."""
    async with _loaded(hass, _client({ACCOUNT: _summary()})):
        assert _values(hass, ACCOUNT) == VALUES

        attributes = _state(hass, "last_invoice", ACCOUNT).attributes
        # Users' cards and automations read these three by these names.
        assert attributes["Inicio"] == date(2026, 1, 1)
        assert attributes["Fin"] == date(2026, 1, 28)
        assert attributes["Emitida"] == date(2026, 2, 1)
        # The three totals of the invoice, in euros. The state is the gross
        # one: the amount that was billed.
        assert attributes["Importe neto"] == 35.0
        assert attributes["Impuestos"] == 10.0
        assert attributes["Importe bruto"] == 45.0


@uses_home_assistant
async def test_device_and_state_classes(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """The balances are monetary totals; the invoice stays a plain measurement."""
    async with _loaded(hass, _client({ACCOUNT: _summary()})):
        for key in ("solar_wallet", "octopus_credit"):
            attributes = _state(hass, key, ACCOUNT).attributes
            assert attributes["device_class"] == "monetary"
            # The only state class Home Assistant accepts for a monetary sensor.
            assert attributes["state_class"] == "total"
            assert attributes["unit_of_measurement"] == "€"
            assert attributes["icon"] == "mdi:piggy-bank-outline"

        # The amount of the latest invoice is not a running total, so it is
        # not monetary. It keeps the state class it always had, and with it
        # its long-term statistics.
        attributes = _state(hass, "last_invoice", ACCOUNT).attributes
        assert "device_class" not in attributes
        assert attributes["state_class"] == "measurement"
        assert attributes["unit_of_measurement"] == "€"
        assert attributes["icon"] == "mdi:currency-eur"

        # One reading, usually a day or more old: nothing to compile over time.
        attributes = _state(hass, "hourly_consumption", ACCOUNT).attributes
        assert "state_class" not in attributes
        assert "device_class" not in attributes
        assert attributes["unit_of_measurement"] == "kWh"
        assert attributes["icon"] == "mdi:lightning-bolt"

    # Home Assistant warns when a state class does not fit the device class.
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.name.startswith("homeassistant.components.sensor")
    ] == []


# --- Latest hourly consumption -----------------------------------------------


def _reading(start: str | None, value: float, **changes) -> dict:
    """A raw measurement as the API returns it; ``start=None`` leaves startAt out."""
    reading = {"endAt": "(end of this reading)", "value": value, "unit": "kwh"}
    if start is not None:
        reading["startAt"] = start
        reading["endAt"] = f"end of {start}"
    return reading | changes


async def _set_readings(
    hass: HomeAssistant, entry: MockConfigEntry, readings: list
) -> State:
    """Give the account these readings and return the consumption sensor's state."""
    coordinator = entry.runtime_data.coordinator
    coordinator.async_set_updated_data(
        {
            **coordinator.data,
            ACCOUNT: {**coordinator.data[ACCOUNT], "hourly_consumption": readings},
        }
    )
    await hass.async_block_till_done()
    return _state(hass, "hourly_consumption", ACCOUNT)


@uses_home_assistant
async def test_consumption_is_the_newest_reading_not_the_last_in_the_list(
    hass: HomeAssistant,
) -> None:
    """The reading with the latest startAt is shown, wherever it is in the list."""
    readings = [
        _reading("2026-03-02T09:00:00+00:00", 0.9),
        _reading("2026-03-02T11:00:00+00:00", 1.1),
        _reading("2026-03-02T10:00:00+00:00", 1.0),
        _reading("2026-03-01T10:00:00+00:00", 0.5),
    ]
    async with _loaded(hass, _client({ACCOUNT: _summary()})) as entry:
        state = await _set_readings(hass, entry, readings)

        assert state.state == "1.1"
        assert state.attributes["start_time"] == "2026-03-02T11:00:00+00:00"
        assert state.attributes["end_time"] == "end of 2026-03-02T11:00:00+00:00"
        assert state.attributes["unit"] == "kwh"
        assert state.attributes["measurement_count"] == 4


@uses_home_assistant
async def test_consumption_compares_instants_not_text(hass: HomeAssistant) -> None:
    """Starts with different UTC offsets are ordered by the instant they name."""
    readings = [
        # 11:00 UTC, the newest, though "12:30" sorts after it as text.
        _reading("2026-03-02T11:00:00+00:00", 1.1),
        # 10:30 UTC.
        _reading("2026-03-02T12:30:00+02:00", 0.7),
        # No offset: UTC, which is what the query asks the API for.
        _reading("2026-03-02T10:45:00", 0.8),
    ]
    async with _loaded(hass, _client({ACCOUNT: _summary()})) as entry:
        state = await _set_readings(hass, entry, readings)

        assert state.state == "1.1"
        assert state.attributes["start_time"] == "2026-03-02T11:00:00+00:00"


@uses_home_assistant
async def test_consumption_survives_readings_without_a_usable_start(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Readings that cannot be placed in time are passed over, not fatal."""
    undatable = [
        _reading(None, 7.7),
        _reading(None, 7.7, startAt=None),
        _reading("not a date", 7.7),
        _reading(None, 7.7, startAt=20260302),
    ]
    async with _loaded(hass, _client({ACCOUNT: _summary()})) as entry:
        state = await _set_readings(
            hass, entry, [_reading("2026-03-02T11:00:00+00:00", 1.1), *undatable]
        )
        assert state.state == "1.1"
        assert state.attributes["start_time"] == "2026-03-02T11:00:00+00:00"
        assert state.attributes["measurement_count"] == 5

        # Nothing that says when it was measured: no value, rather than a guess.
        state = await _set_readings(hass, entry, undatable)
        assert state.state == STATE_UNKNOWN
        assert "start_time" not in state.attributes

        state = await _set_readings(hass, entry, [])
        assert state.state == STATE_UNKNOWN
        assert "start_time" not in state.attributes

    assert _errors(caplog) == []


# --- Accounts over time ------------------------------------------------------


@uses_home_assistant
async def test_account_appearing_later_gets_its_sensors_without_a_reload(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """An account first seen in a later update gets a device and four sensors."""
    responses = {ACCOUNT: _summary()}
    async with _loaded(hass, _client(responses)) as entry:
        assert len(_unique_ids(hass, entry)) == 4

        responses[OTHER] = _summary(**_OTHER_SUMMARY)
        await _refresh(hass, entry)

        assert _unique_ids(hass, entry) == {
            f"{key}_{account}" for key in KEYS for account in (ACCOUNT, OTHER)
        }
        assert _values(hass, OTHER) == OTHER_VALUES
        assert _values(hass, ACCOUNT) == VALUES
        device = _device(hass, entry, OTHER)
        for key in KEYS:
            assert _registered(hass, key, OTHER).device_id == device.id

        # Later updates do not add the same sensors again.
        await _refresh(hass, entry)
        assert len(hass.states.async_entity_ids("sensor")) == 8
        assert entry.state is ConfigEntryState.LOADED

    assert _errors(caplog) == []


@uses_home_assistant
async def test_account_that_disappears_makes_its_sensors_unavailable(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Its sensors stay registered, unavailable, and come back with the account."""
    responses = {ACCOUNT: _summary(), OTHER: _summary()}
    async with _loaded(hass, _client(responses)) as entry:
        assert _values(hass, OTHER) == VALUES

        del responses[OTHER]
        await _refresh(hass, entry)

        assert entry.runtime_data.coordinator.last_update_success is True
        for key in KEYS:
            assert _state(hass, key, OTHER).state == STATE_UNAVAILABLE
        assert _values(hass, ACCOUNT) == VALUES
        assert len(_unique_ids(hass, entry)) == 8

        responses[OTHER] = _summary(**_OTHER_SUMMARY)
        await _refresh(hass, entry)

        assert _values(hass, OTHER) == OTHER_VALUES
        assert len(hass.states.async_entity_ids("sensor")) == 8

    assert _errors(caplog) == []


# --- Translation files -------------------------------------------------------


def _sensor_names(language: str) -> dict:
    strings = json.loads((TRANSLATIONS / f"{language}.json").read_text("utf-8"))
    return strings.get("entity", {}).get("sensor", {})


@pytest.mark.parametrize("language", ["en", "es"])
def test_translation_file_names_every_sensor(language: str) -> None:
    """Each file has exactly one name for each sensor, the gas ones included."""
    names = NAMES[language] | GAS_NAMES[language]
    assert _sensor_names(language) == {
        key: {"name": name} for key, name in names.items()
    }


def test_both_languages_name_the_same_sensors() -> None:
    every_key = {*KEYS, *GAS_NAMES["en"]}
    assert set(_sensor_names("en")) == set(_sensor_names("es")) == every_key
