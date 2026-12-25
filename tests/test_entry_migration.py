"""Config entries made by earlier releases, set up by this one.

Version 1 entries have no unique ID, may keep a changed sign-in in their
options, and may store the sign-in method under the label it had in the form.

Run through Home Assistant's own test harness. Needs
``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed.
"""

import logging
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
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
IMPORTER_SETUP = (
    "custom_components.octopus_spain.statistics."
    "OctopusConsumptionStatisticsImporter.async_import"
)
INTEGRATION_LOGGER = "custom_components.octopus_spain"

EMAIL = "user@example.com"
PASSWORD = "hunter2"
API_KEY = "test-key"


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load integrations from custom_components/."""


def _data(auth_type: str | None, **given: str) -> dict[str, str | None]:
    """Entry data: the four keys, the unused ones None, no method for ``None``."""
    data = {CONF_EMAIL: None, CONF_PASSWORD: None, CONF_APIKEY: None, **given}
    if auth_type is not None:
        data[CONF_AUTH_TYPE] = auth_type
    return data


def _by_email(auth_type: str | None) -> dict[str, str | None]:
    return _data(auth_type, email=EMAIL, password=PASSWORD)


def _by_api_key(auth_type: str | None) -> dict[str, str | None]:
    return _data(auth_type, apikey=API_KEY)


def _client(*accounts: str) -> AsyncMock:
    client = AsyncMock()
    client.account_numbers.return_value = list(accounts)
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


async def _set_up(
    hass: HomeAssistant, entry: MockConfigEntry, *accounts: str
) -> AsyncMock:
    """Set ``entry`` up for a sign-in that sees ``accounts``; return the login."""
    entry.add_to_hass(hass)
    with (
        patch(LOGIN, AsyncMock(return_value=_client(*accounts))) as login,
        patch(IMPORTER_SETUP, AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return login


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("data", "options", "migrated"),
    [
        # The method was stored under its label in the form.
        pytest.param(
            _by_email("username/password"),
            {},
            _by_email("credentials"),
            id="legacy-credentials",
        ),
        pytest.param(
            _by_api_key("apikey"), {}, _by_api_key("api_key"), id="legacy-api-key"
        ),
        pytest.param(
            _by_email("credentials"), {}, _by_email("credentials"), id="credentials"
        ),
        pytest.param(_by_api_key("api_key"), {}, _by_api_key("api_key"), id="api-key"),
        # The sign-in was changed in the options dialog, which kept the new
        # one in the options. The options win, as they did in version 1.
        pytest.param(
            _by_email("username/password"),
            _by_api_key("apikey"),
            _by_api_key("api_key"),
            id="options-switch-to-api-key",
        ),
        pytest.param(
            _by_api_key("apikey"),
            _by_email("credentials"),
            _by_email("credentials"),
            id="options-switch-to-credentials",
        ),
        pytest.param(
            _by_email("credentials"),
            _data("credentials", email="new@example.com", password="new-password"),
            _data("credentials", email="new@example.com", password="new-password"),
            id="options-new-password",
        ),
        # No method stored at all: it follows from what is stored.
        pytest.param(_by_email(None), {}, _by_email("credentials"), id="no-method"),
        pytest.param(
            _by_api_key(None), {}, _by_api_key("api_key"), id="no-method-api-key"
        ),
    ],
)
async def test_version_1_entry_is_migrated(
    hass: HomeAssistant,
    data: dict[str, str | None],
    options: dict[str, str | None],
    migrated: dict[str, str | None],
) -> None:
    """Options are folded into the data, and the method gets its current value."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="Octopus Spain", data=data, options=options, version=1
    )

    login = await _set_up(hass, entry, ACCOUNT)

    assert entry.version == 2
    assert dict(entry.data) == migrated
    assert dict(entry.options) == {}
    # The sign-in used is the migrated one.
    assert login.await_args.kwargs["email"] == migrated[CONF_EMAIL]
    assert login.await_args.kwargs["password"] == migrated[CONF_PASSWORD]
    assert login.await_args.kwargs["api_key"] == migrated[CONF_APIKEY]

    await _unload(hass, entry)


@pytest.mark.parametrize("version", [1, 2])
async def test_setup_sets_the_unique_id(hass: HomeAssistant, version: int) -> None:
    """An entry without a unique ID gets one from the accounts it fetched."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Octopus Spain",
        data=_by_api_key("api_key"),
        version=version,
    )
    assert entry.unique_id is None

    await _set_up(hass, entry, OTHER, ACCOUNT)

    assert entry.unique_id == f"{ACCOUNT},{OTHER}"

    await _unload(hass, entry)


async def test_setup_keeps_the_unique_id(hass: HomeAssistant) -> None:
    """A unique ID that is set is left alone, whatever accounts are fetched."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Octopus Spain",
        data=_by_api_key("api_key"),
        unique_id=ACCOUNT,
        version=2,
    )

    await _set_up(hass, entry, ACCOUNT, OTHER)

    assert entry.unique_id == ACCOUNT

    await _unload(hass, entry)


async def test_setup_does_not_take_the_account_of_another_entry(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Two old entries for one account: the second stays without a unique ID."""
    first = MockConfigEntry(
        domain=DOMAIN,
        title="First",
        data=_by_email("credentials"),
        unique_id=ACCOUNT,
        version=2,
    )
    first.add_to_hass(hass)
    second = MockConfigEntry(
        domain=DOMAIN, title="Second", data=_by_api_key("apikey"), version=1
    )

    with caplog.at_level(logging.WARNING, logger=INTEGRATION_LOGGER):
        await _set_up(hass, second, ACCOUNT, OTHER)

    assert second.unique_id is None
    assert first.unique_id == ACCOUNT
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == INTEGRATION_LOGGER
    ]
    assert len(warnings) == 1
    assert "Second" in warnings[0]
    assert "First" in warnings[0]

    await _unload(hass, second)
