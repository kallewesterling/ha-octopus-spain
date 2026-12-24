"""Config flow and options flow, run through Home Assistant's own test harness.

Needs ``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed.

The harness does not check that the forms a flow shows have texts in the
translation files, so the checks at the bottom of this file do that.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant import config_entries  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.helpers import translation  # noqa: E402
from octopy.exceptions import OctopyException  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
)

from custom_components.octopus_spain.config_flow import (  # noqa: E402
    AUTH_SELECTOR,
    ConfigFlow,
    OptionFlowHandler,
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

LOGIN = "custom_components.octopus_spain.config_flow.AsyncKrakenGraphQLClient.login"
SETUP_ENTRY = "custom_components.octopus_spain.async_setup_entry"

API_KEY_INPUT = {CONF_APIKEY: "test-key"}
CREDENTIALS_INPUT = {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "hunter2"}

# (selector value, step it leads to, what the user types there)
SIGN_IN_METHODS = [
    pytest.param("api_key", "apikey", API_KEY_INPUT, id="api_key"),
    pytest.param("credentials", "credentials", CREDENTIALS_INPUT, id="credentials"),
]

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


def _entry(auth_type: str, **given: str) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN, title="Octopus Spain", data=_data(auth_type, **given)
    )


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


# --- Config flow -------------------------------------------------------------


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
        patch(LOGIN, AsyncMock()) as login,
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
    login.assert_awaited_once()
    assert login.await_args.kwargs["api_key"] == "test-key"
    assert login.await_args.kwargs["email"] is None
    assert login.await_args.kwargs["password"] is None
    assert len(setup_entry.mock_calls) == 1


@uses_custom_integrations
async def test_user_flow_with_email_and_password(hass: HomeAssistant) -> None:
    """Signing in with email and password creates an entry that stores both."""
    flow_id = await _start_user_flow(hass, "credentials", "credentials")

    with (
        patch(LOGIN, AsyncMock()) as login,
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
        patch(LOGIN, AsyncMock(side_effect=OctopyException("rejected"))),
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
        patch(LOGIN, AsyncMock()),
        patch(SETUP_ENTRY, AsyncMock(return_value=True)) as setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, user_input)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == _data(auth_type, **user_input)
    assert len(setup_entry.mock_calls) == 1


# --- Options flow ------------------------------------------------------------


@uses_custom_integrations
@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        # Values stored by releases before the selector values became slugs.
        pytest.param("username/password", "credentials", id="legacy-credentials"),
        pytest.param("apikey", "api_key", id="legacy-api-key"),
        pytest.param("credentials", "credentials", id="credentials"),
        pytest.param("api_key", "api_key", id="api-key"),
    ],
)
async def test_options_flow_preselects_stored_method(
    hass: HomeAssistant, stored: str, expected: str
) -> None:
    """The options form opens for old and new stored values alike."""
    entry = _entry(stored, **API_KEY_INPUT)
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    # Calling the schema fills in the default and validates it against the
    # selector, so an old value left as the default would raise here.
    assert result["data_schema"]({}) == {CONF_AUTH_TYPE: expected}


@pytest.mark.parametrize("stored", ["username/password", "apikey"])
def test_old_stored_value_is_not_a_valid_default(stored: str) -> None:
    """Why the mapping exists: an old value as the default fails validation.

    This is the check the test above relies on, run against an unmapped value.
    """
    schema = vol.Schema({vol.Required(CONF_AUTH_TYPE, default=stored): AUTH_SELECTOR})

    with pytest.raises(vol.Invalid):
        schema({})


@uses_custom_integrations
async def test_options_flow_switches_to_api_key(hass: HomeAssistant) -> None:
    """Switching an email/password entry to an API key saves the new data."""
    entry = _entry("username/password", **CREDENTIALS_INPUT)
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AUTH_TYPE: "api_key"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "apikey"

    with patch(LOGIN, AsyncMock()) as login:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_APIKEY: "new-key"}
        )
        await hass.async_block_till_done()

    expected = {
        CONF_AUTH_TYPE: "api_key",
        CONF_APIKEY: "new-key",
        CONF_EMAIL: None,
        CONF_PASSWORD: None,
    }
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == expected
    assert dict(entry.options) == expected
    login.assert_awaited_once()
    assert login.await_args.kwargs["api_key"] == "new-key"
    assert login.await_args.kwargs["email"] is None
    assert login.await_args.kwargs["password"] is None


@uses_custom_integrations
async def test_options_flow_invalid_auth(hass: HomeAssistant) -> None:
    """A rejected sign-in in the options flow shows the error and saves nothing."""
    entry = _entry("apikey", **API_KEY_INPUT)
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AUTH_TYPE: "credentials"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"

    with patch(LOGIN, AsyncMock(side_effect=OctopyException("rejected"))):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], CREDENTIALS_INPUT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}
    assert dict(entry.options) == {}


# --- Translation files -------------------------------------------------------
#
# These keep the two languages, and the flow code, from drifting apart again.
# All but the last read the JSON files directly and use no Home Assistant
# fixtures.

TRANSLATIONS = (
    Path(__file__).parent.parent / "custom_components" / DOMAIN / "translations"
)
LANGUAGES = ["en", "es"]

# Translation section -> the flow class whose steps it describes.
FLOWS = {"config": ConfigFlow, "options": OptionFlowHandler}

# Step ID -> the function that builds the form shown in that step. A step
# added to either flow must be added here, which the test below enforces.
STEP_SCHEMAS = {
    "user": _auth_schema,
    "init": _auth_schema,
    "apikey": _api_key_schema,
    "credentials": _credentials_schema,
}

ERRORS = ["invalid_auth", "cannot_connect", "unknown"]


def _load(language: str) -> dict:
    return json.loads((TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8"))


def _step_ids(flow_class: type) -> set[str]:
    """Step IDs a flow class defines itself (not the ones it inherits)."""
    prefix = "async_step_"
    return {
        name.removeprefix(prefix) for name in vars(flow_class) if name.startswith(prefix)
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


def test_flow_classes_define_the_expected_steps() -> None:
    """The step lookup used by the tests below finds the real steps."""
    assert _step_ids(ConfigFlow) == {"user", "apikey", "credentials"}
    assert _step_ids(OptionFlowHandler) == {"init", "apikey", "credentials"}


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_step_and_field_has_a_text(language: str) -> None:
    """Every step of both flows has a title, and every field a label."""
    strings = _load(language)

    for section, flow_class in FLOWS.items():
        steps = strings[section]["step"]
        for step_id in _step_ids(flow_class):
            assert step_id in STEP_SCHEMAS, f"add step {step_id!r} to STEP_SCHEMAS"
            where = f"{language}.json: {section}.step.{step_id}"
            assert step_id in steps, f"{where} is missing"
            assert _is_text(steps[step_id].get("title")), f"{where}.title is missing"

            labels = steps[step_id].get("data", {})
            for field in STEP_SCHEMAS[step_id]().schema:
                assert _is_text(labels.get(str(field))), (
                    f"{where}.data.{field} is missing"
                )

        for error in ERRORS:
            assert _is_text(strings[section]["error"].get(error)), (
                f"{language}.json: {section}.error.{error} is missing"
            )

    assert _is_text(strings["config"]["abort"].get("already_configured"))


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
