"""Which Octopus accounts a config entry stands for.

An entry's unique ID lists the account numbers its sign-in can see, sorted and
joined with a comma (account numbers look like ``A-12345678``, so a hyphen
cannot separate them). Entity unique IDs and statistic IDs are built from the
account number alone, so an account must not be in two entries: entries are
compared account by account, not only by their whole unique ID.
"""

from __future__ import annotations

from collections.abc import Iterable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN

_SEPARATOR = ","


def accounts_unique_id(accounts: Iterable[str]) -> str:
    """Return the config entry unique ID for a sign-in that sees ``accounts``."""
    return _SEPARATOR.join(sorted(set(accounts)))


def entry_accounts(entry: ConfigEntry) -> set[str]:
    """Return the accounts in an entry's unique ID; none if it has no unique ID."""
    return set(entry.unique_id.split(_SEPARATOR)) if entry.unique_id else set()


@callback
def async_entry_sharing_accounts(
    hass: HomeAssistant,
    accounts: Iterable[str],
    *,
    other_than: ConfigEntry | None = None,
) -> ConfigEntry | None:
    """Return an entry, other than ``other_than``, that has one of ``accounts``."""
    wanted = set(accounts)
    for entry in hass.config_entries.async_entries(DOMAIN):
        if other_than is not None and entry.entry_id == other_than.entry_id:
            continue
        if wanted & entry_accounts(entry):
            return entry
    return None
