"""Octopus Energy Spain: account balances, last invoice and hourly consumption."""
from __future__ import annotations

import logging
from collections.abc import Iterable

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback

from .accounts import accounts_unique_id, async_entry_sharing_accounts
from .const import (
    AUTH_OPTIONS,
    AUTH_TYPE_APIKEY,
    AUTH_TYPE_CREDENTIALS,
    CONF_APIKEY,
    CONF_AUTH_TYPE,
    CONF_EMAIL,
    CONF_PASSWORD,
    LEGACY_AUTH_TYPES,
)
from .coordinator import OctopusCoordinator
from .runtime import OctopusSpainRuntimeData, OctopusSpainConfigEntry
from .statistics import async_setup_statistics

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_migrate_entry(
    hass: HomeAssistant, entry: OctopusSpainConfigEntry
) -> bool:
    """Bring a config entry made by an earlier release up to date.

    Version 1 kept a sign-in changed in the options dialog in the entry's
    options, on top of the original one in its data, and could store the
    sign-in method under the label it had in the form. Version 2 keeps the
    sign-in in the data only, with the method as one of AUTH_OPTIONS.

    Version 1 entries also have no unique ID. That needs the account numbers,
    so async_setup_entry sets it after the first fetch.
    """
    if entry.version == 1:
        data = {**entry.data, **entry.options}
        auth_type = data.get(CONF_AUTH_TYPE)
        auth_type = LEGACY_AUTH_TYPES.get(auth_type, auth_type)
        if auth_type not in AUTH_OPTIONS:
            auth_type = (
                AUTH_TYPE_APIKEY if data.get(CONF_APIKEY) else AUTH_TYPE_CREDENTIALS
            )
        data[CONF_AUTH_TYPE] = auth_type
        hass.config_entries.async_update_entry(
            entry, data=data, options={}, version=2
        )
        _LOGGER.debug("Migrated config entry '%s' to version 2", entry.title)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: OctopusSpainConfigEntry) -> bool:
    coordinator = OctopusCoordinator(
        hass,
        entry,
        email=entry.data.get(CONF_EMAIL),
        password=entry.data.get(CONF_PASSWORD),
        api_key=entry.data.get(CONF_APIKEY),
    )

    # Fetch once before forwarding to the platforms. A failure here raises
    # ConfigEntryNotReady from the integration's own setup, which is the only
    # place Home Assistant turns it into a retry with backoff. Raised from a
    # forwarded platform it is only logged, and the entry stays loaded with no
    # entities.
    await coordinator.async_config_entry_first_refresh()

    if entry.unique_id is None:
        _async_set_unique_id(hass, entry, coordinator.data)

    entry.runtime_data = OctopusSpainRuntimeData(coordinator=coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Starts the imports as background tasks; setup does not wait for them.
    async_setup_statistics(hass, entry)
    return True


@callback
def _async_set_unique_id(
    hass: HomeAssistant, entry: OctopusSpainConfigEntry, accounts: Iterable[str]
) -> None:
    """Give an entry made before unique IDs the one the config flow now sets."""
    accounts = list(accounts)
    if not accounts:
        return
    other = async_entry_sharing_accounts(hass, accounts, other_than=entry)
    if other is not None:
        # Earlier releases let the same account be added twice. Both entries
        # then make the same entities and write the same statistics.
        _LOGGER.warning(
            "Config entries '%s' and '%s' are for the same Octopus Energy "
            "account; delete one of them",
            entry.title,
            other.title,
        )
        return
    hass.config_entries.async_update_entry(
        entry, unique_id=accounts_unique_id(accounts)
    )


async def async_unload_entry(
    hass: HomeAssistant, config_entry: OctopusSpainConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(config_entry, PLATFORMS)
