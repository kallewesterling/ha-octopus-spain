"""A refused sign-in asks the user to sign in again; other failures are retried.

Run through Home Assistant's own test harness. Needs
``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import (  # noqa: E402
    SOURCE_REAUTH,
    ConfigEntryState,
)
from homeassistant.const import STATE_UNAVAILABLE  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from octopy.exceptions import (  # noqa: E402
    AuthenticationError,
    GraphQLError,
    HTTPException,
    OctopusServerError,
    OctopyException,
    OctopyTimeout,
    TooManyRequests,
    exception_for_response,
)
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
)

from custom_components.octopus_spain.auth import (  # noqa: E402
    LoginFailure,
    login_failure,
)
from custom_components.octopus_spain.const import (  # noqa: E402
    CONF_APIKEY,
    CONF_AUTH_TYPE,
    CONF_EMAIL,
    CONF_PASSWORD,
    DOMAIN,
)
from tests.kraken_responses import (  # noqa: E402
    RATE_LIMITED,
    REFUSED_API_KEY,
    REFUSED_EMAIL_AND_PASSWORD,
    TOKEN_NOT_ACCEPTED,
    octopy_error,
)

ACCOUNT = "A-11111111"
LOGIN = "custom_components.octopus_spain.coordinator.AsyncKrakenGraphQLClient.login"
IMPORTER_SETUP = (
    "custom_components.octopus_spain.statistics."
    "OctopusConsumptionStatisticsImporter.async_import"
)


def _http_error(status: int, reason: str) -> HTTPException:
    """The error octopy raises for an HTTP status of 400 or above."""
    return exception_for_response(
        SimpleNamespace(status_code=status, reason=reason, json=lambda: {})
    )


# What octopy raises for the two answers Octopus gave to made-up credentials.
REFUSALS = [
    pytest.param(octopy_error(REFUSED_EMAIL_AND_PASSWORD), id="email-and-password"),
    pytest.param(octopy_error(REFUSED_API_KEY), id="api-key"),
]

# Failures that say nothing about the credentials or the token, at login and
# for any other request. Rate limiting comes as a GraphQL error (see
# tests/kraken_responses.py), and so do the last two, whose messages are made
# up: without one of the codes octopy knows as a refusal, a GraphQL error is
# not about the credentials, whatever its text says.
OTHER_PROBLEMS = [
    pytest.param(
        OctopyException("Network error to https://example.invalid: down"),
        id="network-error",
    ),
    pytest.param(
        OctopyTimeout("Timed out after 30.0s calling https://example.invalid"),
        id="timeout",
    ),
    pytest.param(_http_error(429, "Too Many Requests"), id="http-429"),
    pytest.param(_http_error(503, "Service Unavailable"), id="http-503"),
    pytest.param(OctopyException("obtainKrakenToken returned no token"), id="no-token"),
    pytest.param(octopy_error(RATE_LIMITED), id="rate-limited"),
    pytest.param(GraphQLError("Internal server error."), id="other-graphql-error"),
    pytest.param(GraphQLError("Invalid data."), id="refusal-text-without-a-code"),
]


# Applied to the tests that need a Home Assistant instance, not to the tests
# of the classification, which only call a function.
uses_custom_integrations = pytest.mark.usefixtures("enable_custom_integrations")


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Octopus Spain",
        data={
            CONF_AUTH_TYPE: "api_key",
            CONF_APIKEY: "test-key",
            CONF_EMAIL: None,
            CONF_PASSWORD: None,
        },
        unique_id=ACCOUNT,
        version=2,
    )


def _client() -> AsyncMock:
    client = AsyncMock()
    client.account_numbers.return_value = [ACCOUNT]
    client.account_summary.return_value = {
        "ledgers": [{"ledgerType": "SOLAR_WALLET_LEDGER", "balance": 200}]
    }
    client.hourly_consumption.return_value = []
    return client


def _wallet(hass: HomeAssistant) -> str:
    """State of the account's solar wallet sensor, found by its unique ID."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"solar_wallet_{ACCOUNT}"
    )
    assert entity_id is not None
    return hass.states.get(entity_id).state


def _reauth_flows(hass: HomeAssistant, entry: MockConfigEntry) -> list[dict]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
        and flow["context"]["entry_id"] == entry.entry_id
    ]


@asynccontextmanager
async def _loaded(hass: HomeAssistant):
    """Set an entry up; yield it, its coordinator and the patched login."""
    entry = _entry()
    entry.add_to_hass(hass)
    with (
        patch(LOGIN, AsyncMock(return_value=_client())) as login,
        patch(IMPORTER_SETUP, AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        try:
            yield entry, entry.runtime_data.coordinator, login
        finally:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()


# --- The classification ------------------------------------------------------


def test_octopy_raises_its_own_classes_for_these_answers() -> None:
    """What the tests below stand on: the class octopy gives each failure."""
    for payload, code in (
        (REFUSED_EMAIL_AND_PASSWORD, "KT-CT-1138"),
        (REFUSED_API_KEY, "KT-CT-1139"),
        (TOKEN_NOT_ACCEPTED, "KT-CT-1143"),
    ):
        error = octopy_error(payload)
        assert isinstance(error, AuthenticationError)
        assert error.codes == [code]

    rate_limited = octopy_error(RATE_LIMITED)
    assert not isinstance(rate_limited, AuthenticationError)
    assert rate_limited.codes == ["KT-CT-1199"]

    assert isinstance(_http_error(429, "Too Many Requests"), TooManyRequests)
    assert isinstance(_http_error(503, "Service Unavailable"), OctopusServerError)
    # A timeout is one of octopy's errors now, and still a TimeoutError.
    assert issubclass(OctopyTimeout, OctopyException)
    assert issubclass(OctopyTimeout, TimeoutError)


@pytest.mark.parametrize("refusal", REFUSALS)
def test_refusal_is_invalid_auth(refusal: GraphQLError) -> None:
    assert login_failure(refusal) is LoginFailure.INVALID_AUTH


@pytest.mark.parametrize("failure", OTHER_PROBLEMS)
def test_anything_else_is_a_connection_problem(failure: Exception) -> None:
    """When in doubt it is not the credentials: retrying costs less than asking."""
    assert login_failure(failure) is LoginFailure.CANNOT_CONNECT


# --- Setup -------------------------------------------------------------------


@uses_custom_integrations
@pytest.mark.parametrize("refusal", REFUSALS)
async def test_refused_login_on_setup_asks_to_sign_in_again(
    hass: HomeAssistant, refusal: GraphQLError
) -> None:
    """Refused credentials: no retries, a reauth flow instead."""
    entry = _entry()
    entry.add_to_hass(hass)

    with patch(LOGIN, AsyncMock(side_effect=refusal)) as login:
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    login.assert_awaited_once()
    flows = _reauth_flows(hass, entry)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    assert hass.states.async_entity_ids("sensor") == []


@uses_custom_integrations
@pytest.mark.parametrize("failure", OTHER_PROBLEMS)
async def test_connection_problem_on_setup_is_retried(
    hass: HomeAssistant, failure: Exception
) -> None:
    """Anything but refused credentials: set up again later, ask nothing."""
    entry = _entry()
    entry.add_to_hass(hass)

    with patch(LOGIN, AsyncMock(side_effect=failure)):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _reauth_flows(hass, entry) == []
    assert hass.config_entries.flow.async_progress() == []


# --- Later refreshes ---------------------------------------------------------


@uses_custom_integrations
@pytest.mark.parametrize("refusal", REFUSALS)
async def test_refused_login_on_refresh_asks_to_sign_in_again(
    hass: HomeAssistant, refusal: GraphQLError
) -> None:
    """Credentials refused later on: sensors unavailable, and a reauth flow."""
    async with _loaded(hass) as (entry, coordinator, login):
        assert _reauth_flows(hass, entry) == []

        login.side_effect = refusal
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert coordinator.last_update_success is False
        assert entry.state is ConfigEntryState.LOADED
        assert _wallet(hass) == STATE_UNAVAILABLE
        flows = _reauth_flows(hass, entry)
        assert len(flows) == 1
        assert flows[0]["step_id"] == "reauth_confirm"


@uses_custom_integrations
@pytest.mark.parametrize("failure", OTHER_PROBLEMS)
async def test_connection_problem_on_refresh_is_retried(
    hass: HomeAssistant, failure: Exception
) -> None:
    """A connection problem later on: sensors unavailable until an update works."""
    async with _loaded(hass) as (entry, coordinator, login):
        assert _wallet(hass) == "2.0"

        login.side_effect = failure
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert coordinator.last_update_success is False
        assert entry.state is ConfigEntryState.LOADED
        assert _wallet(hass) == STATE_UNAVAILABLE
        assert hass.config_entries.flow.async_progress() == []

        login.side_effect = None
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert coordinator.last_update_success is True
        assert _wallet(hass) == "2.0"


# --- A failing request between logins ----------------------------------------


@uses_custom_integrations
async def test_query_logs_in_again_once_when_the_token_is_not_accepted(
    hass: HomeAssistant,
) -> None:
    """An invalid or expired token: log in again and ask once more."""
    async with _loaded(hass) as (_, coordinator, login):
        login.reset_mock()
        call = AsyncMock(side_effect=[octopy_error(TOKEN_NOT_ACCEPTED), "answer"])

        assert await coordinator._query(call) == "answer"

        assert call.await_count == 2
        login.assert_awaited_once()


@uses_custom_integrations
async def test_query_gives_up_when_the_new_token_is_not_accepted_either(
    hass: HomeAssistant,
) -> None:
    """The request is repeated once, not until it works."""
    async with _loaded(hass) as (_, coordinator, login):
        login.reset_mock()
        call = AsyncMock(side_effect=octopy_error(TOKEN_NOT_ACCEPTED))

        with pytest.raises(AuthenticationError):
            await coordinator._query(call)

        assert call.await_count == 2
        login.assert_awaited_once()


@uses_custom_integrations
@pytest.mark.parametrize("failure", OTHER_PROBLEMS)
async def test_query_does_not_repeat_a_request_for_any_other_failure(
    hass: HomeAssistant, failure: Exception
) -> None:
    """HTTP and network errors, timeouts, rate limiting, other GraphQL errors.

    None of them is about the token, so a new login would not help: one
    request, no login.
    """
    async with _loaded(hass) as (_, coordinator, login):
        login.reset_mock()
        call = AsyncMock(side_effect=failure)

        with pytest.raises(type(failure)):
            await coordinator._query(call)

        assert call.await_count == 1
        login.assert_not_awaited()
