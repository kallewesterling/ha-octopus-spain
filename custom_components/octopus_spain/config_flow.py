from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from octopy.aio import AsyncKrakenGraphQLClient
from octopy.exceptions import OctopyException

from .accounts import accounts_unique_id, async_entry_sharing_accounts, entry_accounts
from .auth import LoginFailure, login_failure
from .const import (
    AUTH_OPTIONS,
    AUTH_TYPE_APIKEY,
    AUTH_TYPE_CREDENTIALS,
    CONF_APIKEY,
    CONF_AUTH_TYPE,
    CONF_EMAIL,
    CONF_PASSWORD,
    COUNTRY,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class _SignInFailed(Exception):
    """The sign-in failed for a known reason; ``failure`` says which."""

    def __init__(self, failure: LoginFailure) -> None:
        super().__init__(failure.value)
        self.failure = failure


async def _async_account_numbers(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> list[str]:
    """Sign in with the details in ``data``; return the account numbers they see.

    Raises _SignInFailed when the login or the request for the accounts fails
    in one of the ways it is known to. Only a failed login can mean that the
    credentials were refused; once it worked, a failure is a connection problem.
    """
    try:
        client = await AsyncKrakenGraphQLClient.login(
            country=COUNTRY,
            api_key=data.get(CONF_APIKEY) or None,
            email=data.get(CONF_EMAIL) or None,
            password=data.get(CONF_PASSWORD) or None,
            session=async_get_clientsession(hass),
            # This client is only used for the request below.
            keep_credentials=False,
        )
    except OctopyException as err:
        raise _SignInFailed(login_failure(err)) from err
    try:
        return await client.account_numbers()
    except OctopyException as err:
        raise _SignInFailed(LoginFailure.CANNOT_CONNECT) from err


AUTH_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=AUTH_OPTIONS,
        mode=SelectSelectorMode.DROPDOWN,
        multiple=False,
        translation_key="auth_type",
    )
)
API_KEY_SELECTOR = TextSelector(
    TextSelectorConfig(multiline=False, type=TextSelectorType.PASSWORD)
)
EMAIL_SELECTOR = TextSelector(
    TextSelectorConfig(multiline=False, type=TextSelectorType.EMAIL)
)
PASSWORD_SELECTOR = TextSelector(
    TextSelectorConfig(multiline=False, type=TextSelectorType.PASSWORD)
)


# The forms. A schema's defaults and suggested values are sent to the browser,
# so none of them is ever an API key or a password, stored or just typed. The
# email is the only thing filled in.


def _auth_schema(default: str | None = None) -> vol.Schema:
    value = default if default in AUTH_OPTIONS else AUTH_TYPE_CREDENTIALS
    return vol.Schema({vol.Required(CONF_AUTH_TYPE, default=value): AUTH_SELECTOR})


def _api_key_schema() -> vol.Schema:
    return vol.Schema({vol.Required(CONF_APIKEY): API_KEY_SELECTOR})


def _credentials_schema(email: str | None = None) -> vol.Schema:
    email_key = (
        vol.Required(CONF_EMAIL, description={"suggested_value": email})
        if email
        else vol.Required(CONF_EMAIL)
    )
    return vol.Schema(
        {email_key: EMAIL_SELECTOR, vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}
    )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Sign in to a new account, or change the sign-in of a configured one.

    Both start by asking for the sign-in method ("user" for a new account,
    "reconfigure" for a configured one) and share the step that follows,
    "apikey" or "credentials".

    When Octopus refuses the stored sign-in, Home Assistant starts the flow at
    "reauth". That asks for the secret of the method the entry uses, in one
    step, "reauth_confirm".
    """

    VERSION = 2

    def __init__(self) -> None:
        # The email to fill in on the credentials form: the stored one when
        # reconfiguring, then the one last typed.
        self._email: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask how to sign in to a new account."""
        return await self._async_step_auth_type("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask how to sign in to a configured account from now on."""
        entry = self._get_reconfigure_entry()
        if user_input is None:
            self._email = entry.data.get(CONF_EMAIL)
        return await self._async_step_auth_type(
            "reconfigure", user_input, entry.data.get(CONF_AUTH_TYPE)
        )

    async def _async_step_auth_type(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        default: str | None = None,
    ) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id=step_id, data_schema=_auth_schema(default)
            )
        if user_input[CONF_AUTH_TYPE] == AUTH_TYPE_APIKEY:
            return await self.async_step_apikey()
        return await self.async_step_credentials()

    async def async_step_apikey(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for an API key and sign in with it."""
        return await self._async_step_sign_in("apikey", AUTH_TYPE_APIKEY, user_input)

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for an email and password and sign in with them."""
        return await self._async_step_sign_in(
            "credentials", AUTH_TYPE_CREDENTIALS, user_input
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Octopus refused the stored sign-in: ask for it again."""
        self._email = entry_data.get(CONF_EMAIL)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the secret of the entry's sign-in method and sign in with it."""
        auth_type = self._get_reauth_entry().data.get(CONF_AUTH_TYPE)
        if auth_type != AUTH_TYPE_APIKEY:
            auth_type = AUTH_TYPE_CREDENTIALS
        return await self._async_step_sign_in("reauth_confirm", auth_type, user_input)

    async def _async_step_sign_in(
        self, step_id: str, auth_type: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            # An entry stores all four keys; those of the other method are None.
            data = {
                CONF_AUTH_TYPE: auth_type,
                CONF_EMAIL: user_input.get(CONF_EMAIL),
                CONF_PASSWORD: user_input.get(CONF_PASSWORD),
                CONF_APIKEY: user_input.get(CONF_APIKEY),
            }
            self._email = data[CONF_EMAIL] or self._email
            try:
                accounts = await _async_account_numbers(self.hass, data)
            except _SignInFailed as err:
                _LOGGER.debug("Sign-in failed (%s): %r", err, err.__cause__)
                errors["base"] = err.failure.value
            except Exception:
                # Not one of the known failures: a bug here or in octopy.
                _LOGGER.exception("Unexpected error while signing in")
                errors["base"] = "unknown"
            else:
                return await self._async_finish(data, accounts)

        schema = (
            _api_key_schema()
            if auth_type == AUTH_TYPE_APIKEY
            else _credentials_schema(self._email)
        )
        return self.async_show_form(step_id=step_id, data_schema=schema, errors=errors)

    async def _async_finish(
        self, data: dict[str, Any], accounts: list[str]
    ) -> ConfigFlowResult:
        """Store a sign-in that worked, unless its accounts do not fit.

        A new account becomes an entry; reconfigure and reauth update theirs.
        """
        if not accounts:
            return self.async_abort(reason="no_accounts")

        entry: ConfigEntry | None = None
        if self.source == config_entries.SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
        elif self.source == config_entries.SOURCE_REAUTH:
            entry = self._get_reauth_entry()
        if entry is not None:
            # The sign-in may see more or fewer accounts than before, but it
            # has to be for the account this entry is about. An entry from
            # before unique IDs that has not been set up since has no accounts
            # to compare with.
            known = entry_accounts(entry)
            if known and known.isdisjoint(accounts):
                return self.async_abort(reason="wrong_account")

        unique_id = accounts_unique_id(accounts)
        if entry is None:
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()
        # An entry with another set of accounts that includes one of these.
        if async_entry_sharing_accounts(self.hass, accounts, other_than=entry):
            return self.async_abort(reason="already_configured")

        if entry is None:
            return self.async_create_entry(title="Octopus Spain", data=data)
        return self.async_update_reload_and_abort(
            entry, unique_id=unique_id, data_updates=data
        )
