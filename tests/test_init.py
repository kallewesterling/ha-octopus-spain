"""Config entry setup, run through Home Assistant's own test harness.

Needs ``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed.
"""

from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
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

ACCOUNT = "A-12345678"
LOGIN = "custom_components.octopus_spain.coordinator.AsyncKrakenGraphQLClient.login"
# Patched to keep the statistics importer, which needs the recorder, out of
# these tests: every import the integration starts then does nothing.
IMPORTER_SETUP = (
    "custom_components.octopus_spain.statistics."
    "OctopusConsumptionStatisticsImporter.async_import"
)


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load integrations from custom_components/."""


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


def _client() -> AsyncMock:
    client = AsyncMock()
    client.account_numbers.return_value = [ACCOUNT]
    client.account_summary.return_value = {
        "ledgers": [
            {
                "ledgerType": "SPAIN_ELECTRICITY_LEDGER",
                "balance": 500,
                "statements": {
                    "edges": [
                        {
                            "node": {
                                "firstIssuedAt": "2026-02-01T10:00:00+00:00",
                                "startAt": "2026-01-01T00:00:00+00:00",
                                "endAt": "2026-01-31T23:59:59+00:00",
                                "totalCharges": {"grossTotal": 4500},
                            }
                        }
                    ]
                },
            },
            {"ledgerType": "SOLAR_WALLET_LEDGER", "balance": 200},
        ]
    }
    client.hourly_consumption.return_value = []
    return client


async def test_failed_first_refresh_is_retried(hass: HomeAssistant) -> None:
    """A failing first fetch leaves the entry in SETUP_RETRY, not loaded and empty."""
    entry = _entry()
    entry.add_to_hass(hass)

    with patch(LOGIN, AsyncMock(side_effect=OctopyException("API down"))):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.async_entity_ids("sensor") == []


async def test_setup_recovers_on_retry(hass: HomeAssistant) -> None:
    """Once the API answers again, reloading the retrying entry creates the sensors."""
    entry = _entry()
    entry.add_to_hass(hass)

    with patch(LOGIN, AsyncMock(side_effect=OctopyException("API down"))):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY

    with (
        patch(LOGIN, AsyncMock(return_value=_client())),
        patch(IMPORTER_SETUP, AsyncMock()),
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    wallet = registry.async_get_entity_id("sensor", DOMAIN, f"solar_wallet_{ACCOUNT}")
    credit = registry.async_get_entity_id("sensor", DOMAIN, f"octopus_credit_{ACCOUNT}")
    assert hass.states.get(wallet).state == "2.0"
    assert hass.states.get(credit).state == "5.0"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_creates_sensors(hass: HomeAssistant) -> None:
    """A successful first fetch loads the entry and creates four sensors."""
    entry = _entry()
    entry.add_to_hass(hass)

    with (
        patch(LOGIN, AsyncMock(return_value=_client())),
        patch(IMPORTER_SETUP, AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.states.async_entity_ids("sensor")) == 4

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
