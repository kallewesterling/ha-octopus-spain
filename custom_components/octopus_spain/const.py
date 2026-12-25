"""Constants for Octopus Energy Spain."""

from datetime import timedelta
from typing import Final

DOMAIN = "octopus_spain"
# Octopus deployment this integration targets. octopy puts the UK, Spain and
# the others behind a country code; "ES" selects the Spanish (oees-kraken)
# GraphQL endpoint.
COUNTRY: Final = "ES"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_APIKEY = "apikey"
CONF_AUTH_TYPE: Final = "auth_type"
UPDATE_INTERVAL: Final = timedelta(hours=2)
# Key in the coordinator's data for an account: the hourly consumption of its
# last update, kept per UTC day as ``{date: measurements}``. A day whose
# request failed is ``None``; a day without data is ``[]``.
HOURLY_CONSUMPTION_DAYS: Final = "hourly_consumption_days"
# How many UTC days of hourly consumption each update asks for, today included.
# Meter data arrives late: on a real account the newest reading was more than
# three days old, so a shorter window finds nothing.
CONSUMPTION_WINDOW_DAYS: Final = 7
# Values of the sign-in method selector. They double as translation keys
# (selector.auth_type.options in translations/*.json), so they must be slugs.
AUTH_OPTIONS: Final = ["credentials", "api_key"]
AUTH_TYPE_CREDENTIALS: Final = AUTH_OPTIONS[0]
AUTH_TYPE_APIKEY: Final = AUTH_OPTIONS[1]
# Values stored by releases that used the option labels as values. Only read
# when migrating a version 1 config entry (async_migrate_entry).
LEGACY_AUTH_TYPES: Final = {
    "username/password": "credentials",
    "apikey": "api_key",
}
