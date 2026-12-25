"""Config flow (new account, reconfigure, reauth), run in Home Assistant's harness.

Needs ``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed.

The harness does not check that the forms a flow shows have texts in the
translation files, so the checks at the bottom of this file do that.
"""

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant import config_entries  # noqa: E402
from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.helpers import translation  # noqa: E402
from octopy.exceptions import (  # noqa: E402
    GraphQLError,
    HTTPException,
    OctopyException,
    OctopyTimeout,
    exception_for_response,
)
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
)

from custom_components.octopus_spain.config_flow import (  # noqa: E402
    AUTH_SELECTOR,
    ConfigFlow,
    _api_key_schema,
    _auth_schema,
    _credentials_schema,
)
from custom_components.octopus_spain.const import (  # noqa: E402
    AUTH_OPTIONS,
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
    octopy_error,
)

LOGIN = "custom_components.octopus_spain.config_flow.AsyncKrakenGraphQLClient.login"
FLOW_LOGGER = "custom_components.octopus_spain.config_flow"
SETUP_ENTRY = "custom_components.octopus_spain.async_setup_entry"
UNLOAD_ENTRY = "custom_components.octopus_spain.async_unload_entry"

ACCOUNT = "A-11111111"
OTHER = "A-22222222"
THIRD = "A-33333333"

API_KEY_INPUT = {CONF_APIKEY: "test-key"}
CREDENTIALS_INPUT = {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "hunter2"}

# (selector value, step it leads to, what the user types there)
SIGN_IN_METHODS = [
    pytest.param("api_key", "apikey", API_KEY_INPUT, id="api_key"),
    pytest.param("credentials", "credentials", CREDENTIALS_INPUT, id="credentials"),
]

# What a user types when changing the sign-in of an entry set up with the
# inputs above, by step.
NEW_INPUT = {
    "apikey": {CONF_APIKEY: "new-key"},
    "credentials": {CONF_EMAIL: "new@example.com", CONF_PASSWORD: "new-password"},
}
SECRETS = {"test-key", "hunter2", "new-key", "new-password"}

# Applied to the tests that need a Home Assistant instance, not to the
# translation file checks at the bottom, which only read the JSON files.
uses_custom_integrations = pytest.mark.usefixtures("enable_custom_integrations")


def _data(auth_type: str, **given: str) -> dict[str, str | None]:
    """The data a flow stores: all four keys, the unused ones set to None."""
    return {
        CONF_AUTH_TYPE: auth_type,
        CONF_EMAIL: None,
        CONF_PASSWORD: None,
        CONF_APIKEY: None,
        **given,
    }


def _entry(
    auth_type: str, accounts: tuple[str, ...] = (ACCOUNT,), **given: str
) -> MockConfigEntry:
    """An entry as the flow creates it; ``accounts=()`` for one without unique ID."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Octopus Spain",
        data=_data(auth_type, **given),
        unique_id=",".join(accounts) or None,
        version=2,
    )


def _login(*accounts: str) -> AsyncMock:
    """A login that succeeds, for details that can see ``accounts``."""
    client = AsyncMock()
    client.account_numbers.return_value = list(accounts)
    return AsyncMock(return_value=client)


def _rejected_login() -> AsyncMock:
    """A login that Octopus refuses, as it refused made-up credentials."""
    return AsyncMock(side_effect=octopy_error(REFUSED_EMAIL_AND_PASSWORD))


def _http_error(status: int, reason: str) -> HTTPException:
    """The error octopy raises for an HTTP status of 400 or above."""
    return exception_for_response(
        SimpleNamespace(status_code=status, reason=reason, json=lambda: {})
    )


def _timeout() -> OctopyTimeout:
    """The error octopy raises when a request runs into its timeout."""
    return OctopyTimeout("Timed out after 30.0s calling https://example.invalid")


@contextmanager
def _mocked_setup() -> Iterator[tuple[AsyncMock, AsyncMock]]:
    """Replace the integration's setup and unload, to count how often they run."""
    with (
        patch(SETUP_ENTRY, AsyncMock(return_value=True)) as setup_entry,
        patch(UNLOAD_ENTRY, AsyncMock(return_value=True)) as unload_entry,
    ):
        yield setup_entry, unload_entry


def _prefilled(result: dict) -> dict[str, object]:
    """What the form in ``result`` shows filled in, by field.

    Both ways a schema can fill a field in: a default and a suggested value.
    """
    values: dict[str, object] = {}
    for field in result["data_schema"].schema:
        if field.default is not vol.UNDEFINED:
            values[str(field)] = field.default()
        suggested = (field.description or {}).get("suggested_value")
        if suggested is not None:
            values[str(field)] = suggested
    return values


async def _start_user_flow(hass: HomeAssistant, auth_type: str, step_id: str) -> str:
    """Start the user flow, choose a sign-in method and return the flow ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_AUTH_TYPE: auth_type}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert not result["errors"]
    return result["flow_id"]


async def _start_reconfigure_flow(
    hass: HomeAssistant, entry: MockConfigEntry, auth_type: str, step_id: str
) -> str:
    """Start reconfiguring ``entry``, choose a sign-in method, return the flow ID."""
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_AUTH_TYPE: auth_type}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert not result["errors"]
    return result["flow_id"]


async def _set_up(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add ``entry`` and set it up. Use inside ``_mocked_setup()``."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


def _assert_aborted(result: dict, reason: str) -> None:
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert reason in ABORTS, f"add {reason!r} to ABORTS, and to the translations"


# --- New account -------------------------------------------------------------


@uses_custom_integrations
async def test_user_flow_preselects_email_and_password(hass: HomeAssistant) -> None:
    """The first step offers both sign-in methods, email and password first."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["data_schema"]({}) == {CONF_AUTH_TYPE: "credentials"}


@uses_custom_integrations
async def test_user_flow_with_api_key(hass: HomeAssistant) -> None:
    """Signing in with an API key creates an entry that stores the key."""
    flow_id = await _start_user_flow(hass, "api_key", "apikey")

    with (
        patch(LOGIN, _login(ACCOUNT)) as login,
        patch(SETUP_ENTRY, AsyncMock(return_value=True)) as setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, API_KEY_INPUT)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Octopus Spain"
    assert result["data"] == {
        CONF_AUTH_TYPE: "api_key",
        CONF_APIKEY: "test-key",
        CONF_EMAIL: None,
        CONF_PASSWORD: None,
    }
    assert result["result"].unique_id == ACCOUNT
    assert result["result"].version == 2
    assert dict(result["result"].options) == {}
    login.assert_awaited_once()
    assert login.await_args.kwargs["api_key"] == "test-key"
    assert login.await_args.kwargs["email"] is None
    assert login.await_args.kwargs["password"] is None
    assert len(setup_entry.mock_calls) == 1


@uses_custom_integrations
async def test_user_flow_with_email_and_password(hass: HomeAssistant) -> None:
    """Signing in with email and password creates an entry that stores both.

    The unique ID lists every account the sign-in can see, in sorted order.
    """
    flow_id = await _start_user_flow(hass, "credentials", "credentials")

    with (
        patch(LOGIN, _login(OTHER, ACCOUNT)) as login,
        patch(SETUP_ENTRY, AsyncMock(return_value=True)) as setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            flow_id, CREDENTIALS_INPUT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Octopus Spain"
    assert result["data"] == {
        CONF_AUTH_TYPE: "credentials",
        CONF_EMAIL: "user@example.com",
        CONF_PASSWORD: "hunter2",
        CONF_APIKEY: None,
    }
    assert result["result"].unique_id == f"{ACCOUNT},{OTHER}"
    login.assert_awaited_once()
    assert login.await_args.kwargs["email"] == "user@example.com"
    assert login.await_args.kwargs["password"] == "hunter2"
    assert login.await_args.kwargs["api_key"] is None
    assert len(setup_entry.mock_calls) == 1


@uses_custom_integrations
@pytest.mark.parametrize(("auth_type", "step_id", "user_input"), SIGN_IN_METHODS)
async def test_user_flow_invalid_auth_then_success(
    hass: HomeAssistant, auth_type: str, step_id: str, user_input: dict[str, str]
) -> None:
    """A rejected sign-in shows the same form with an error; a retry can succeed."""
    flow_id = await _start_user_flow(hass, auth_type, step_id)

    with (
        patch(LOGIN, _rejected_login()),
        patch(SETUP_ENTRY, AsyncMock(return_value=True)) as setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, user_input)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == {"base": "invalid_auth"}
    assert len(setup_entry.mock_calls) == 0
    assert hass.config_entries.async_entries(DOMAIN) == []

    with (
        patch(LOGIN, _login(ACCOUNT)),
        patch(SETUP_ENTRY, AsyncMock(return_value=True)) as setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, user_input)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == _data(auth_type, **user_input)
    assert len(setup_entry.mock_calls) == 1


@uses_custom_integrations
@pytest.mark.parametrize(
    ("configured", "signed_in"),
    [
        pytest.param((ACCOUNT,), (ACCOUNT,), id="same-account"),
        pytest.param((ACCOUNT, OTHER), (OTHER, ACCOUNT), id="same-accounts"),
        pytest.param((ACCOUNT, OTHER), (OTHER, THIRD), id="one-account-in-common"),
        pytest.param((ACCOUNT,), (ACCOUNT, OTHER), id="more-accounts"),
        pytest.param((ACCOUNT, OTHER), (OTHER,), id="fewer-accounts"),
    ],
)
async def test_user_flow_aborts_for_an_account_that_is_configured(
    hass: HomeAssistant, configured: tuple[str, ...], signed_in: tuple[str, ...]
) -> None:
    """An account can be in one entry only, whichever way each entry signs in."""
    existing = _entry("credentials", accounts=configured, **CREDENTIALS_INPUT)
    existing.add_to_hass(hass)
    flow_id = await _start_user_flow(hass, "api_key", "apikey")

    with (
        patch(LOGIN, _login(*signed_in)),
        patch(SETUP_ENTRY, AsyncMock(return_value=True)) as setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, API_KEY_INPUT)
        await hass.async_block_till_done()

    _assert_aborted(result, "already_configured")
    assert hass.config_entries.async_entries(DOMAIN) == [existing]
    assert len(setup_entry.mock_calls) == 0


@uses_custom_integrations
async def test_user_flow_adds_a_second_entry_for_another_account(
    hass: HomeAssistant,
) -> None:
    """A sign-in that shares no account with an existing entry is added."""
    _entry("credentials", **CREDENTIALS_INPUT).add_to_hass(hass)
    flow_id = await _start_user_flow(hass, "api_key", "apikey")

    with (
        patch(LOGIN, _login(OTHER)),
        patch(SETUP_ENTRY, AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, API_KEY_INPUT)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == OTHER
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


@uses_custom_integrations
async def test_user_flow_aborts_without_accounts(hass: HomeAssistant) -> None:
    """A sign-in that works but lists no accounts creates no entry."""
    flow_id = await _start_user_flow(hass, "api_key", "apikey")

    with (
        patch(LOGIN, _login()),
        patch(SETUP_ENTRY, AsyncMock(return_value=True)) as setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, API_KEY_INPUT)
        await hass.async_block_till_done()

    _assert_aborted(result, "no_accounts")
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert len(setup_entry.mock_calls) == 0


@uses_custom_integrations
@pytest.mark.parametrize(("auth_type", "step_id", "user_input"), SIGN_IN_METHODS)
async def test_user_flow_does_not_send_a_rejected_secret_back(
    hass: HomeAssistant, auth_type: str, step_id: str, user_input: dict[str, str]
) -> None:
    """After a rejected sign-in the form comes back with at most the email.

    Checked twice, as a flow could also remember the input for the next time
    it shows the form.
    """
    flow_id = await _start_user_flow(hass, auth_type, step_id)
    expected = {k: v for k, v in user_input.items() if k == CONF_EMAIL}

    for _ in range(2):
        with patch(LOGIN, _rejected_login()):
            result = await hass.config_entries.flow.async_configure(flow_id, user_input)

        assert result["errors"] == {"base": "invalid_auth"}
        assert _prefilled(result) == expected


@uses_custom_integrations
@pytest.mark.parametrize(
    ("failure", "error"),
    [
        pytest.param(
            octopy_error(REFUSED_EMAIL_AND_PASSWORD),
            "invalid_auth",
            id="refused-email-and-password",
        ),
        pytest.param(
            octopy_error(REFUSED_API_KEY), "invalid_auth", id="refused-api-key"
        ),
        pytest.param(
            OctopyException("Network error to https://example.invalid: down"),
            "cannot_connect",
            id="network-error",
        ),
        pytest.param(_timeout(), "cannot_connect", id="timeout"),
        pytest.param(
            _http_error(429, "Too Many Requests"), "cannot_connect", id="http-429"
        ),
        pytest.param(
            _http_error(503, "Service Unavailable"), "cannot_connect", id="http-503"
        ),
        # A GraphQL error without one of the codes octopy knows as a refusal
        # says nothing about the credentials, whatever its text: rate limiting
        # (see tests/kraken_responses.py), and two with made-up messages.
        pytest.param(octopy_error(RATE_LIMITED), "cannot_connect", id="rate-limited"),
        pytest.param(
            GraphQLError("Internal server error."),
            "cannot_connect",
            id="other-graphql-error",
        ),
        pytest.param(
            GraphQLError("Invalid data."),
            "cannot_connect",
            id="refusal-text-without-a-code",
        ),
        pytest.param(RuntimeError("boom"), "unknown", id="unexpected"),
    ],
)
@pytest.mark.parametrize(("auth_type", "step_id", "user_input"), SIGN_IN_METHODS)
async def test_user_flow_tells_failures_apart(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    auth_type: str,
    step_id: str,
    user_input: dict[str, str],
    failure: Exception,
    error: str,
) -> None:
    """Only refused credentials are reported as such; a retry can succeed."""
    flow_id = await _start_user_flow(hass, auth_type, step_id)

    with patch(LOGIN, AsyncMock(side_effect=failure)):
        result = await hass.config_entries.flow.async_configure(flow_id, user_input)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == {"base": error}
    assert error in ERRORS
    assert hass.config_entries.async_entries(DOMAIN) == []
    # Only the failure nobody expected is logged as an error, with its traceback.
    logged = [
        record
        for record in caplog.records
        if record.name == FLOW_LOGGER and record.levelno >= logging.WARNING
    ]
    if error == "unknown":
        assert len(logged) == 1
        assert logged[0].exc_info is not None
        assert logged[0].exc_info[1] is failure
    else:
        assert logged == []

    with (
        patch(LOGIN, _login(ACCOUNT)),
        patch(SETUP_ENTRY, AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, user_input)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@uses_custom_integrations
@pytest.mark.parametrize(
    ("failure", "error"),
    [
        # The login worked, so this is not about the credentials.
        pytest.param(GraphQLError("Unknown field."), "cannot_connect", id="graphql"),
        pytest.param(_timeout(), "cannot_connect", id="timeout"),
        pytest.param(
            _http_error(503, "Service Unavailable"), "cannot_connect", id="http-503"
        ),
        pytest.param(RuntimeError("boom"), "unknown", id="unexpected"),
    ],
)
async def test_user_flow_reports_a_failed_account_list(
    hass: HomeAssistant, failure: Exception, error: str
) -> None:
    """A failure after the login is never reported as refused credentials."""
    flow_id = await _start_user_flow(hass, "api_key", "apikey")
    login = _login()
    login.return_value.account_numbers.side_effect = failure

    with patch(LOGIN, login):
        result = await hass.config_entries.flow.async_configure(flow_id, API_KEY_INPUT)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "apikey"
    assert result["errors"] == {"base": error}
    assert hass.config_entries.async_entries(DOMAIN) == []


# --- Reconfigure -------------------------------------------------------------


def test_there_is_no_options_flow() -> None:
    """The sign-in is changed by reconfiguring; there are no options to set."""
    entry = _entry("api_key", **API_KEY_INPUT)

    assert not ConfigFlow.async_supports_options_flow(entry)


@uses_custom_integrations
@pytest.mark.parametrize(("auth_type", "step_id", "stored"), SIGN_IN_METHODS)
async def test_reconfigure_preselects_the_stored_method(
    hass: HomeAssistant, auth_type: str, step_id: str, stored: dict[str, str]
) -> None:
    """Reconfiguring starts from the sign-in method the entry uses now."""
    entry = _entry(auth_type, **stored)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["data_schema"]({}) == {CONF_AUTH_TYPE: auth_type}


@uses_custom_integrations
@pytest.mark.parametrize(("auth_type", "step_id", "stored"), SIGN_IN_METHODS)
@pytest.mark.parametrize("new_step_id", ["apikey", "credentials"])
async def test_reconfigure_forms_do_not_contain_a_secret(
    hass: HomeAssistant,
    auth_type: str,
    step_id: str,
    stored: dict[str, str],
    new_step_id: str,
) -> None:
    """No form of the flow is filled in with a stored or a typed secret.

    The stored email is filled in, and after a rejected sign-in the typed one.
    """
    new_auth_type = {"apikey": "api_key", "credentials": "credentials"}[new_step_id]
    entry = _entry(auth_type, **stored)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert _prefilled(result) == {CONF_AUTH_TYPE: auth_type}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_AUTH_TYPE: new_auth_type}
    )
    assert result["step_id"] == new_step_id
    stored_email = (
        {CONF_EMAIL: stored[CONF_EMAIL]}
        if new_step_id == "credentials" and CONF_EMAIL in stored
        else {}
    )
    assert _prefilled(result) == stored_email

    with patch(LOGIN, _rejected_login()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], NEW_INPUT[new_step_id]
        )
    assert result["step_id"] == new_step_id
    assert result["errors"] == {"base": "invalid_auth"}
    typed_email = {k: v for k, v in NEW_INPUT[new_step_id].items() if k == CONF_EMAIL}
    assert _prefilled(result) == typed_email
    assert not SECRETS & set(_prefilled(result).values())


@uses_custom_integrations
@pytest.mark.parametrize(("auth_type", "step_id", "stored"), SIGN_IN_METHODS)
@pytest.mark.parametrize("new_step_id", ["apikey", "credentials"])
async def test_reconfigure_saves_the_sign_in_and_reloads_once(
    hass: HomeAssistant,
    auth_type: str,
    step_id: str,
    stored: dict[str, str],
    new_step_id: str,
) -> None:
    """A new sign-in for the same account replaces the data; one reload follows."""
    new_auth_type = {"apikey": "api_key", "credentials": "credentials"}[new_step_id]
    new_input = NEW_INPUT[new_step_id]
    entry = _entry(auth_type, **stored)

    with _mocked_setup() as (setup_entry, unload_entry):
        await _set_up(hass, entry)
        assert setup_entry.await_count == 1

        flow_id = await _start_reconfigure_flow(hass, entry, new_auth_type, new_step_id)
        with patch(LOGIN, _login(ACCOUNT)) as login:
            result = await hass.config_entries.flow.async_configure(flow_id, new_input)
            await hass.async_block_till_done()

        _assert_aborted(result, "reconfigure_successful")
        login.assert_awaited_once()
        assert login.await_args.kwargs["api_key"] == new_input.get(CONF_APIKEY)
        assert login.await_args.kwargs["email"] == new_input.get(CONF_EMAIL)
        assert login.await_args.kwargs["password"] == new_input.get(CONF_PASSWORD)

        assert dict(entry.data) == _data(new_auth_type, **new_input)
        assert dict(entry.options) == {}
        assert entry.unique_id == ACCOUNT
        assert entry.state is ConfigEntryState.LOADED
        assert unload_entry.await_count == 1
        assert setup_entry.await_count == 2
        assert hass.config_entries.async_entries(DOMAIN) == [entry]


@uses_custom_integrations
async def test_reconfigure_refuses_a_different_account(hass: HomeAssistant) -> None:
    """A sign-in for another account changes nothing and reloads nothing."""
    entry = _entry("api_key", **API_KEY_INPUT)

    with _mocked_setup() as (setup_entry, unload_entry):
        await _set_up(hass, entry)

        flow_id = await _start_reconfigure_flow(
            hass, entry, "credentials", "credentials"
        )
        with patch(LOGIN, _login(OTHER)):
            result = await hass.config_entries.flow.async_configure(
                flow_id, NEW_INPUT["credentials"]
            )
            await hass.async_block_till_done()

        _assert_aborted(result, "wrong_account")
        assert dict(entry.data) == _data("api_key", **API_KEY_INPUT)
        assert entry.unique_id == ACCOUNT
        assert unload_entry.await_count == 0
        assert setup_entry.await_count == 1


@uses_custom_integrations
async def test_reconfigure_aborts_without_accounts(hass: HomeAssistant) -> None:
    """A sign-in that lists no accounts changes nothing."""
    entry = _entry("api_key", **API_KEY_INPUT)
    entry.add_to_hass(hass)

    flow_id = await _start_reconfigure_flow(hass, entry, "api_key", "apikey")
    with patch(LOGIN, _login()):
        result = await hass.config_entries.flow.async_configure(
            flow_id, NEW_INPUT["apikey"]
        )
        await hass.async_block_till_done()

    _assert_aborted(result, "no_accounts")
    assert dict(entry.data) == _data("api_key", **API_KEY_INPUT)
    assert entry.unique_id == ACCOUNT


@uses_custom_integrations
@pytest.mark.parametrize(
    ("configured", "signed_in"),
    [
        pytest.param((ACCOUNT,), (OTHER, ACCOUNT), id="more-accounts"),
        pytest.param((ACCOUNT, OTHER), (OTHER,), id="fewer-accounts"),
        pytest.param((ACCOUNT, OTHER), (OTHER, THIRD), id="one-account-in-common"),
        # An entry from before unique IDs, which has not been set up since.
        pytest.param((), (OTHER, ACCOUNT), id="no-unique-id-yet"),
    ],
)
async def test_reconfigure_follows_the_accounts_of_the_sign_in(
    hass: HomeAssistant, configured: tuple[str, ...], signed_in: tuple[str, ...]
) -> None:
    """One shared account is enough; the unique ID then lists the new accounts."""
    entry = _entry("api_key", accounts=configured, **API_KEY_INPUT)

    with _mocked_setup():
        await _set_up(hass, entry)

        flow_id = await _start_reconfigure_flow(hass, entry, "api_key", "apikey")
        with patch(LOGIN, _login(*signed_in)):
            result = await hass.config_entries.flow.async_configure(
                flow_id, NEW_INPUT["apikey"]
            )
            await hass.async_block_till_done()

        _assert_aborted(result, "reconfigure_successful")
        assert dict(entry.data) == _data("api_key", **NEW_INPUT["apikey"])
        assert entry.unique_id == ",".join(sorted(signed_in))


@uses_custom_integrations
async def test_reconfigure_refuses_an_account_of_another_entry(
    hass: HomeAssistant,
) -> None:
    """A sign-in that also sees another entry's account is not taken over."""
    entry = _entry("api_key", accounts=(ACCOUNT,), **API_KEY_INPUT)
    entry.add_to_hass(hass)
    other = _entry("credentials", accounts=(OTHER,), **CREDENTIALS_INPUT)
    other.add_to_hass(hass)

    flow_id = await _start_reconfigure_flow(hass, entry, "api_key", "apikey")
    with patch(LOGIN, _login(ACCOUNT, OTHER)):
        result = await hass.config_entries.flow.async_configure(
            flow_id, NEW_INPUT["apikey"]
        )
        await hass.async_block_till_done()

    _assert_aborted(result, "already_configured")
    assert dict(entry.data) == _data("api_key", **API_KEY_INPUT)
    assert entry.unique_id == ACCOUNT
    assert other.unique_id == OTHER


@uses_custom_integrations
async def test_reconfigure_invalid_auth(hass: HomeAssistant) -> None:
    """A rejected sign-in shows the error and saves nothing."""
    entry = _entry("api_key", **API_KEY_INPUT)
    entry.add_to_hass(hass)

    flow_id = await _start_reconfigure_flow(hass, entry, "credentials", "credentials")
    with patch(LOGIN, _rejected_login()):
        result = await hass.config_entries.flow.async_configure(
            flow_id, NEW_INPUT["credentials"]
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}
    assert dict(entry.data) == _data("api_key", **API_KEY_INPUT)


# --- Reauth ------------------------------------------------------------------
#
# Home Assistant starts this flow when a login is refused (test_auth_failures.py).
# It asks for the secret of the sign-in method the entry uses.


@uses_custom_integrations
@pytest.mark.parametrize(("auth_type", "step_id", "stored"), SIGN_IN_METHODS)
async def test_reauth_asks_for_the_stored_method_without_secrets(
    hass: HomeAssistant, auth_type: str, step_id: str, stored: dict[str, str]
) -> None:
    """The form has the fields of the stored method, and only the email filled in."""
    entry = _entry(auth_type, **stored)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert not result["errors"]
    assert {str(field) for field in result["data_schema"].schema} == set(stored)
    stored_email = {k: v for k, v in stored.items() if k == CONF_EMAIL}
    assert _prefilled(result) == stored_email

    # A rejected sign-in shows the form again, still without a secret.
    new_input = NEW_INPUT[step_id]
    with patch(LOGIN, _rejected_login()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], new_input
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    typed_email = {k: v for k, v in new_input.items() if k == CONF_EMAIL}
    assert _prefilled(result) == typed_email
    assert dict(entry.data) == _data(auth_type, **stored)


@uses_custom_integrations
@pytest.mark.parametrize(("auth_type", "step_id", "stored"), SIGN_IN_METHODS)
async def test_reauth_saves_the_secret_and_reloads_once(
    hass: HomeAssistant, auth_type: str, step_id: str, stored: dict[str, str]
) -> None:
    """A sign-in that works again replaces the data; one reload follows."""
    new_input = NEW_INPUT[step_id]
    entry = _entry(auth_type, **stored)

    with _mocked_setup() as (setup_entry, unload_entry):
        await _set_up(hass, entry)

        result = await entry.start_reauth_flow(hass)
        with patch(LOGIN, _login(ACCOUNT)) as login:
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], new_input
            )
            await hass.async_block_till_done()

        _assert_aborted(result, "reauth_successful")
        login.assert_awaited_once()
        assert login.await_args.kwargs["api_key"] == new_input.get(CONF_APIKEY)
        assert login.await_args.kwargs["email"] == new_input.get(CONF_EMAIL)
        assert login.await_args.kwargs["password"] == new_input.get(CONF_PASSWORD)

        assert dict(entry.data) == _data(auth_type, **new_input)
        assert entry.unique_id == ACCOUNT
        assert entry.state is ConfigEntryState.LOADED
        assert unload_entry.await_count == 1
        assert setup_entry.await_count == 2


@uses_custom_integrations
async def test_reauth_refuses_a_different_account(hass: HomeAssistant) -> None:
    """A sign-in for another account changes nothing and reloads nothing."""
    entry = _entry("credentials", **CREDENTIALS_INPUT)

    with _mocked_setup() as (setup_entry, unload_entry):
        await _set_up(hass, entry)

        result = await entry.start_reauth_flow(hass)
        with patch(LOGIN, _login(OTHER)):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], NEW_INPUT["credentials"]
            )
            await hass.async_block_till_done()

        _assert_aborted(result, "wrong_account")
        assert dict(entry.data) == _data("credentials", **CREDENTIALS_INPUT)
        assert entry.unique_id == ACCOUNT
        assert unload_entry.await_count == 0
        assert setup_entry.await_count == 1


@uses_custom_integrations
async def test_reauth_reports_a_connection_problem(hass: HomeAssistant) -> None:
    """A failure that is not about the credentials is not reported as one."""
    entry = _entry("api_key", **API_KEY_INPUT)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    with patch(LOGIN, AsyncMock(side_effect=_timeout())):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], NEW_INPUT["apikey"]
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}
    assert dict(entry.data) == _data("api_key", **API_KEY_INPUT)


# --- Translation files -------------------------------------------------------
#
# These keep the two languages, and the flow code, from drifting apart again.
# All but the last read the JSON files directly and use no Home Assistant
# fixtures.

TRANSLATIONS = (
    Path(__file__).parent.parent / "custom_components" / DOMAIN / "translations"
)
LANGUAGES = ["en", "es"]

# Step ID -> the function that builds the form shown in that step. A step
# added to the flow must be added here, which the test below enforces.
STEP_SCHEMAS = {
    "user": _auth_schema,
    "reconfigure": _auth_schema,
    "apikey": _api_key_schema,
    "credentials": _credentials_schema,
    # Shows one form or the other, depending on the entry.
    "reauth_confirm": lambda: _api_key_schema().extend(_credentials_schema().schema),
}

# Steps that show no form of their own and so need no texts.
STEPS_WITHOUT_FORM = {"reauth"}

ERRORS = ["invalid_auth", "cannot_connect", "unknown"]

# Every reason the flow can end with instead of an entry. The flow tests above
# check each reason they see against this list. The last three are raised by
# Home Assistant; releases before it had its own texts for them take them from
# the integration.
ABORTS = [
    "already_configured",
    "no_accounts",
    "wrong_account",
    "already_in_progress",
    "reconfigure_successful",
    "reauth_successful",
]


def _load(language: str) -> dict:
    return json.loads((TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8"))


def _step_ids(flow_class: type) -> set[str]:
    """Step IDs a flow class defines itself (not the ones it inherits)."""
    prefix = "async_step_"
    return {
        name.removeprefix(prefix)
        for name in vars(flow_class)
        if name.startswith(prefix)
    }


def _texts(node: dict, prefix: str = "") -> dict[str, str]:
    """Every text in a translation file, by dotted path."""
    texts: dict[str, str] = {}
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            texts |= _texts(value, path)
        else:
            texts[path] = value
    return texts


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def test_flow_class_defines_the_expected_steps() -> None:
    """The step lookup used by the tests below finds the real steps."""
    assert _step_ids(ConfigFlow) == {
        "user",
        "reconfigure",
        "apikey",
        "credentials",
        "reauth",
        "reauth_confirm",
    }


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_step_and_field_has_a_text(language: str) -> None:
    """Every step has a title, every field a label, every error and abort a text."""
    config = _load(language)["config"]

    steps = config["step"]
    step_ids = _step_ids(ConfigFlow) - STEPS_WITHOUT_FORM
    for step_id in step_ids:
        assert step_id in STEP_SCHEMAS, f"add step {step_id!r} to STEP_SCHEMAS"
        where = f"{language}.json: config.step.{step_id}"
        assert step_id in steps, f"{where} is missing"
        assert _is_text(steps[step_id].get("title")), f"{where}.title is missing"

        labels = steps[step_id].get("data", {})
        for field in STEP_SCHEMAS[step_id]().schema:
            assert _is_text(labels.get(str(field))), f"{where}.data.{field} is missing"
    assert set(steps) == step_ids, "texts for steps that do not exist"

    for error in ERRORS:
        assert _is_text(config["error"].get(error)), (
            f"{language}.json: config.error.{error} is missing"
        )

    for reason in ABORTS:
        assert _is_text(config["abort"].get(reason)), (
            f"{language}.json: config.abort.{reason} is missing"
        )
    assert set(config["abort"]) == set(ABORTS), "texts for aborts that do not exist"


@pytest.mark.parametrize("language", LANGUAGES)
def test_there_are_no_options_texts(language: str) -> None:
    """The options flow is gone, and so are its texts."""
    assert "options" not in _load(language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_sign_in_methods_have_a_text(language: str) -> None:
    """Every value of the sign-in method selector has a translated label."""
    translation_key = AUTH_SELECTOR.config["translation_key"]
    options = _load(language)["selector"][translation_key]["options"]

    assert set(options) == set(AUTH_OPTIONS)
    assert set(AUTH_SELECTOR.config["options"]) == set(AUTH_OPTIONS)
    assert all(_is_text(label) for label in options.values())


def test_languages_have_the_same_keys() -> None:
    """en.json and es.json translate exactly the same set of keys."""
    english, spanish = (set(_texts(_load(language))) for language in LANGUAGES)

    assert english - spanish == set(), "keys only in en.json"
    assert spanish - english == set(), "keys only in es.json"


@uses_custom_integrations
@pytest.mark.parametrize("language", LANGUAGES)
async def test_home_assistant_serves_the_texts(
    hass: HomeAssistant, language: str
) -> None:
    """Home Assistant loads each file and serves every text in it.

    The frontend asks for ``component.<domain>.<path>``, for example
    ``component.octopus_spain.config.step.apikey.data.apikey`` for a field
    label and ``component.octopus_spain.selector.auth_type.options.api_key``
    for a sign-in method.
    """
    strings = _load(language)

    served: dict[str, str] = {}
    for category in strings:
        served |= await translation.async_get_translations(
            hass, language, category, [DOMAIN]
        )

    expected = {
        f"component.{DOMAIN}.{path}": text for path, text in _texts(strings).items()
    }
    assert {key: served.get(key) for key in expected} == expected
