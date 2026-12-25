"""Coordinator updates when the request for an account fails.

Run through Home Assistant's own test harness. Needs
``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed.
"""

import logging
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN  # noqa: E402
from homeassistant.core import HomeAssistant, State  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from octopy.exceptions import OctopyException, OctopyTimeout  # noqa: E402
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
# Patched to keep the statistics importer, which needs the recorder, out of
# these tests: every import the integration starts then does nothing.
IMPORTER_SETUP = (
    "custom_components.octopus_spain.statistics."
    "OctopusConsumptionStatisticsImporter.async_import"
)
COORDINATOR_LOGGER = "custom_components.octopus_spain.coordinator"

# What the API can answer for an account that goes wrong: an error from
# octopy, a timeout among them, and a payload that is not the object the
# parser expects.
FAILURES = [
    pytest.param(OctopyException("API down"), id="OctopyException"),
    pytest.param(OctopyTimeout("Timed out after 30.0s"), id="OctopyTimeout"),
    pytest.param(["not", "an", "account"], id="malformed-payload"),
]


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


def _summary(
    credit: int = 500,
    wallet: int = 200,
    gross_total: int = 4500,
    month: int = 1,
) -> dict:
    """A raw account summary whose latest invoice covers ``month`` of 2026.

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
                                "firstIssuedAt": f"2026-{month + 1:02d}-01T10:00:00+01:00",
                                "startAt": f"2026-{month:02d}-01T12:00:00+01:00",
                                "endAt": f"2026-{month:02d}-28T12:00:00+01:00",
                                "totalCharges": {"grossTotal": gross_total},
                            }
                        }
                    ]
                },
            },
            {"ledgerType": "SOLAR_WALLET_LEDGER", "balance": wallet},
        ]
    }


# The values the sensors show for _summary() and for _NEW_SUMMARY.
FIRST = {"solar_wallet": "2.0", "octopus_credit": "5.0", "last_invoice": "45.0"}
FIRST_INVOICE_DATES = {
    "Inicio": date(2026, 1, 1),
    "Fin": date(2026, 1, 28),
    "Emitida": date(2026, 2, 1),
}
_NEW_SUMMARY = {"credit": 600, "wallet": 300, "gross_total": 5000, "month": 2}
NEW = {"solar_wallet": "3.0", "octopus_credit": "6.0", "last_invoice": "50.0"}
NEW_INVOICE_DATES = {
    "Inicio": date(2026, 2, 1),
    "Fin": date(2026, 2, 28),
    "Emitida": date(2026, 3, 1),
}


def _client(responses: dict) -> AsyncMock:
    """An octopy client answering ``account_summary`` from ``responses``.

    ``responses`` maps account number to a raw summary, or to an exception to
    raise for that account. Change it between refreshes to change the answers.
    """

    def _account_summary(account: str):
        response = responses[account]
        if isinstance(response, BaseException):
            raise response
        return response

    client = AsyncMock()
    client.account_numbers.side_effect = lambda: list(responses)
    client.account_summary.side_effect = _account_summary
    client.hourly_consumption.return_value = []
    return client


@asynccontextmanager
async def _loaded(hass: HomeAssistant, client: AsyncMock):
    """Set the entry up, yield its coordinator, and unload the entry afterwards.

    The login patch stays active throughout: every refresh logs in again.
    """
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
            yield entry.runtime_data.coordinator
        finally:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()


async def _refresh(hass: HomeAssistant, coordinator) -> None:
    await coordinator.async_refresh()
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, key: str, account: str) -> State:
    """State of the sensor with unique id ``<key>_<account>``."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{key}_{account}"
    )
    assert entity_id is not None, f"no sensor {key}_{account}"
    state = hass.states.get(entity_id)
    assert state is not None, f"no state for {entity_id}"
    return state


def _values(hass: HomeAssistant, account: str) -> dict[str, str]:
    return {key: _state(hass, key, account).state for key in FIRST}


def _invoice_dates(hass: HomeAssistant, account: str) -> dict[str, date | None]:
    attributes = _state(hass, "last_invoice", account).attributes
    return {name: attributes.get(name) for name in FIRST_INVOICE_DATES}


@pytest.mark.parametrize("failure", FAILURES)
async def test_failed_account_keeps_its_values_while_the_other_updates(
    hass: HomeAssistant, failure
) -> None:
    """One of two accounts fails: it keeps its values, the other one updates."""
    responses = {ACCOUNT: _summary(), OTHER: _summary()}
    async with _loaded(hass, _client(responses)) as coordinator:
        assert _values(hass, ACCOUNT) == FIRST
        assert _invoice_dates(hass, ACCOUNT) == FIRST_INVOICE_DATES
        assert _values(hass, OTHER) == FIRST

        responses[ACCOUNT] = failure
        responses[OTHER] = _summary(**_NEW_SUMMARY)
        await _refresh(hass, coordinator)

        assert coordinator.last_update_success is True
        assert _values(hass, ACCOUNT) == FIRST
        assert _invoice_dates(hass, ACCOUNT) == FIRST_INVOICE_DATES
        assert _values(hass, OTHER) == NEW
        assert _invoice_dates(hass, OTHER) == NEW_INVOICE_DATES

        # Once the request works again the account catches up.
        responses[ACCOUNT] = _summary(**_NEW_SUMMARY)
        await _refresh(hass, coordinator)

        assert coordinator.last_update_success is True
        assert _values(hass, ACCOUNT) == NEW
        assert _invoice_dates(hass, ACCOUNT) == NEW_INVOICE_DATES


async def test_failed_account_logs_one_warning_without_traceback(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """An expected network error is one warning line, not a traceback."""
    responses = {ACCOUNT: _summary(), OTHER: _summary()}
    async with _loaded(hass, _client(responses)) as coordinator:
        responses[ACCOUNT] = OctopyException("API down")
        caplog.clear()
        await _refresh(hass, coordinator)

    records = [
        record
        for record in caplog.records
        if record.name == COORDINATOR_LOGGER and record.levelno >= logging.WARNING
    ]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is None
    assert ACCOUNT in records[0].getMessage()
    assert "API down" in records[0].getMessage()


async def test_consumption_is_asked_for_the_last_week_in_one_request(
    hass: HomeAssistant,
) -> None:
    """Meter data arrives days late: the last three days were found empty.

    Seven UTC days up to and including today, in one call; octopy fetches the
    pages.
    """
    client = _client({ACCOUNT: _summary()})
    async with _loaded(hass, client):
        calls = client.hourly_consumption.await_args_list
        assert len(calls) == 1
        account, start, end = calls[0].args
        assert account == ACCOUNT
        tomorrow = dt_util.utcnow().date() + timedelta(days=1)
        assert end == datetime.combine(tomorrow, time.min, UTC)
        assert end - start == timedelta(days=7)


async def test_failed_account_still_gets_fresh_consumption(
    hass: HomeAssistant,
) -> None:
    """Kept values do not include the consumption: that is fetched again."""
    responses = {ACCOUNT: _summary(), OTHER: _summary()}
    client = _client(responses)
    async with _loaded(hass, client) as coordinator:
        assert coordinator.data[ACCOUNT]["hourly_consumption"] == []

        measurement = {
            "startAt": "2026-03-01T10:00:00+00:00",
            "endAt": "2026-03-01T11:00:00+00:00",
            "value": 0.5,
            "unit": "kwh",
        }
        client.hourly_consumption.return_value = [measurement]
        responses[ACCOUNT] = OctopyException("API down")
        await _refresh(hass, coordinator)

        data = coordinator.data[ACCOUNT]
        assert data["solar_wallet"] == 2.0
        assert data["octopus_credit"] == 5.0
        assert data["last_invoice"]["amount"] == 45.0
        assert data["hourly_consumption"] == [measurement]


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(OctopyException("API down"), id="OctopyException"),
        pytest.param(OctopyTimeout("Timed out after 30.0s"), id="OctopyTimeout"),
    ],
)
async def test_only_account_failing_fails_the_update_and_keeps_the_data(
    hass: HomeAssistant, failure
) -> None:
    """The only account fails: unavailable, never unknown, and back afterwards.

    With one account, a failed account is every account, so the update fails.
    The sensors are unavailable until the next update that works; the data is
    kept, so they come back with their values instead of going through unknown
    and null invoice dates.
    """
    responses = {ACCOUNT: _summary()}
    async with _loaded(hass, _client(responses)) as coordinator:
        registry = er.async_get(hass)
        ids = {
            key: registry.async_get_entity_id("sensor", DOMAIN, f"{key}_{ACCOUNT}")
            for key in FIRST
        }
        assert {key: hass.states.get(ids[key]).state for key in ids} == FIRST
        assert _invoice_dates(hass, ACCOUNT) == FIRST_INVOICE_DATES
        first_data = coordinator.data

        responses[ACCOUNT] = failure
        await _refresh(hass, coordinator)

        assert coordinator.last_update_success is False
        assert coordinator.data == first_data
        assert coordinator.data[ACCOUNT]["solar_wallet"] == 2.0
        for entity_id in ids.values():
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

        responses[ACCOUNT] = _summary()
        await _refresh(hass, coordinator)

        assert coordinator.last_update_success is True
        assert {key: hass.states.get(ids[key]).state for key in ids} == FIRST
        assert _invoice_dates(hass, ACCOUNT) == FIRST_INVOICE_DATES


async def test_every_account_failing_fails_the_update(hass: HomeAssistant) -> None:
    """All accounts fail: the update fails and the data stays as it was."""
    responses = {ACCOUNT: _summary(), OTHER: _summary()}
    async with _loaded(hass, _client(responses)) as coordinator:
        first_data = coordinator.data

        responses[ACCOUNT] = OctopyException("API down")
        responses[OTHER] = OctopyException("API down")
        await _refresh(hass, coordinator)

        assert coordinator.last_update_success is False
        assert coordinator.data == first_data
        assert coordinator.data[ACCOUNT]["solar_wallet"] == 2.0
        assert coordinator.data[OTHER]["last_invoice"]["amount"] == 45.0
        assert _state(hass, "solar_wallet", ACCOUNT).state == STATE_UNAVAILABLE
        assert _state(hass, "solar_wallet", OTHER).state == STATE_UNAVAILABLE


@pytest.mark.parametrize("failure", FAILURES)
async def test_account_failing_on_first_update_still_gets_entities(
    hass: HomeAssistant, failure
) -> None:
    """An account with no data yet still gets its sensors, which fill in later.

    All but Solar Wallet: whether the account has that ledger is not known
    until its summary has been read once.
    """
    responses = {ACCOUNT: failure, OTHER: _summary()}
    async with _loaded(hass, _client(responses)) as coordinator:
        assert len(hass.states.async_entity_ids("sensor")) == 7
        registry = er.async_get(hass)
        assert (
            registry.async_get_entity_id("sensor", DOMAIN, f"solar_wallet_{ACCOUNT}")
            is None
        )
        for key in ("octopus_credit", "last_invoice"):
            assert _state(hass, key, ACCOUNT).state == STATE_UNKNOWN
        assert _values(hass, OTHER) == FIRST

        responses[ACCOUNT] = _summary()
        await _refresh(hass, coordinator)

        assert _values(hass, ACCOUNT) == FIRST
        assert _invoice_dates(hass, ACCOUNT) == FIRST_INVOICE_DATES


async def test_every_account_failing_on_first_update_retries_setup(
    hass: HomeAssistant,
) -> None:
    """Nothing could be fetched at setup: retry it, do not load empty sensors."""
    entry = _entry()
    entry.add_to_hass(hass)

    client = _client({ACCOUNT: OctopyException("API down")})
    with (
        patch(LOGIN, AsyncMock(return_value=client)),
        patch(IMPORTER_SETUP, AsyncMock()),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.async_entity_ids("sensor") == []
