"""Constants for Octopus Energy Spain."""
from typing import Final

DOMAIN = "octopus_spain"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_APIKEY = "apikey"
CONF_AUTH_TYPE: Final = "auth_type"
UPDATE_INTERVAL = 2
# Values of the sign-in method selector. They double as translation keys
# (selector.auth_type.options in translations/*.json), so they must be slugs.
AUTH_OPTIONS: Final = ["credentials", "api_key"]
# Values stored by releases that used the option labels as values. Only read
# to preselect the method in the options flow.
LEGACY_AUTH_TYPES: Final = {
    "username/password": "credentials",
    "apikey": "api_key",
}
