from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from typing import Any, TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from octopy.aio import AsyncKrakenGraphQLClient
from octopy.exceptions import AuthenticationError, OctopyException

from .auth import LoginFailure, login_failure
from .const import (
    CONSUMPTION_WINDOW_DAYS,
    COUNTRY,
    HOURLY_CONSUMPTION_DAYS,
    UPDATE_INTERVAL,
)
from .lib.consumption import split_by_utc_day
from .lib.transform import parse_account_summary

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")


class OctopusCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """DataUpdateCoordinator for Octopus Spain accounts (backed by octopy)."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        email: str | None,
        password: str | None,
        api_key: str | None,
    ) -> None:
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name="Octopus Spain",
            update_interval=UPDATE_INTERVAL,
        )
        self._email = email
        self._password = password
        self._api_key = api_key
        self._client: AsyncKrakenGraphQLClient | None = None

    # ------------------------------------------------------------------ #
    # Auth — reuse HA's shared aiohttp session; octopy sends the token
    # per-request, so the session is never mutated with our credential.
    # ------------------------------------------------------------------ #
    async def _client_or_login(self, relogin: bool = False) -> AsyncKrakenGraphQLClient:
        if relogin or self._client is None:
            session = async_get_clientsession(self.hass)
            self._client = await AsyncKrakenGraphQLClient.login(
                country=COUNTRY,
                api_key=self._api_key or None,
                email=self._email or None,
                password=self._password or None,
                session=session,
                # The credentials stay with the config entry. octopy would keep
                # a copy for its refresh(), which is not used here: every
                # update starts with a login of its own.
                keep_credentials=False,
            )
            _LOGGER.debug(
                "Signed in to Octopus; the token expires at %s",
                self._client.expires_at,
            )
        return self._client

    async def _query(
        self, call: Callable[[AsyncKrakenGraphQLClient], Awaitable[_T]]
    ) -> _T:
        """Run a GraphQL call, logging in again once if the token is not accepted.

        octopy raises AuthenticationError when Octopus says that the token is
        invalid or has expired: the only failure that a new login and a second
        try can fix. Everything else is raised as it is, any other GraphQL
        error, an HTTP error (429 and 5xx included), a network error, a
        timeout and rate limiting: repeating the request would turn one failed
        request into three while Octopus is down or asking for fewer of them.
        """
        client = await self._client_or_login()
        try:
            return await call(client)
        except AuthenticationError:
            client = await self._client_or_login(relogin=True)
            return await call(client)

    # ------------------------------------------------------------------ #
    # Data
    # ------------------------------------------------------------------ #
    async def _async_update_data(self) -> dict[str, Any]:
        _LOGGER.debug("OctopusCoordinator: starting data update")
        try:
            await self._client_or_login(relogin=True)
        except OctopyException as err:
            self._client = None
            if login_failure(err) is LoginFailure.INVALID_AUTH:
                # Trying again with the same credentials cannot work. HA stops
                # retrying and starts the reauth flow, on the first refresh
                # (the entry is then not set up) and on later ones alike.
                raise ConfigEntryAuthFailed(
                    f"Octopus Energy did not accept the sign-in details: {err}"
                ) from err
            # Surface as UpdateFailed so HA marks entities unavailable and retries.
            # On the first refresh, which runs in the integration's
            # async_setup_entry, this becomes ConfigEntryNotReady and HA retries
            # the whole setup.
            raise UpdateFailed(
                f"Could not sign in to Octopus Energy: {str(err) or type(err).__name__}"
            ) from err

        new_data: dict[str, Any] = {}
        try:
            accounts = await self._query(lambda c: c.account_numbers())
        except OctopyException as err:
            raise UpdateFailed(f"Could not list accounts: {err}") from err
        _LOGGER.debug(
            "OctopusCoordinator: found %d account(s): %s", len(accounts), accounts
        )
        if not accounts:
            _LOGGER.warning("OctopusCoordinator: no accounts returned by API")

        # Last known values per account; self.data is None until the first
        # successful update.
        previous: dict[str, Any] = self.data or {}
        summaries: dict[str, dict[str, Any]] = {}
        updated = 0
        last_error: Exception | None = None
        for account in accounts:
            try:
                raw = await self._query(lambda c, a=account: c.account_summary(a))
                acc = parse_account_summary(raw)
            except (
                # Everything octopy raises, a timeout included.
                OctopyException,
                # A payload of an unexpected shape, from octopy or the parser.
                # One odd account must not abort the update for the others.
                KeyError,
                TypeError,
                ValueError,
                AttributeError,
            ) as err:
                last_error = err
                # Keep the last known values rather than blanking the sensors.
                # The consumption is left out so that it is fetched again below
                # like on any other update, and not frozen at its old value.
                # On the first update there is nothing to keep: the account is
                # still listed, so that its entities are created.
                acc = {
                    key: value
                    for key, value in (previous.get(account) or {}).items()
                    if key not in ("hourly_consumption", HOURLY_CONSUMPTION_DAYS)
                }
                _LOGGER.warning(
                    "Could not update account %s (%r); %s",
                    account,
                    err,
                    "keeping its previous values"
                    if acc
                    else "it has no previous values yet",
                )
            else:
                updated += 1
            _LOGGER.debug(
                "OctopusCoordinator: account %s data keys=%s",
                account,
                list(acc.keys()) if acc else "(empty)",
            )
            summaries[account] = acc

        if summaries and not updated:
            # Nothing new was learnt. Failing the update keeps self.data as it
            # is and marks the entities unavailable until an update works.
            raise UpdateFailed(
                f"Could not update any of {len(summaries)} account(s); "
                f"last error: {last_error!r}"
            ) from last_error

        # The consumption is fetched on every update, also for an account that
        # kept its previous values above: the UTC days up to today, in one
        # call (octopy fetches the pages). Meter data arrives days late, which
        # is why the window is as long as it is.
        today = dt_util.utcnow().date()
        window = [
            today - timedelta(days=back)
            for back in reversed(range(CONSUMPTION_WINDOW_DAYS))
        ]
        window_start = datetime.combine(window[0], time.min, dt_util.UTC)
        window_end = datetime.combine(today, time.min, dt_util.UTC) + timedelta(days=1)
        for account in accounts:
            acc = summaries[account]
            fetched = await self.async_fetch_hourly_consumption(
                account, window_start, window_end
            )
            # The answer is kept per day as well, so that the statistics
            # importer can use it instead of asking again. A request that
            # failed is None for every day of it, which the importer tells
            # from a day without readings ([]).
            days: dict[date, list[dict[str, Any]] | None]
            if fetched is None:
                days = dict.fromkeys(window)
            else:
                days, unplaced = split_by_utc_day(fetched, window)
                if unplaced:
                    _LOGGER.warning(
                        "Account %s: %d of %d consumption reading(s) have no "
                        "usable start or lie outside %s to %s; they are left "
                        "out of the statistics",
                        account,
                        unplaced,
                        len(fetched),
                        window[0],
                        today,
                    )
                _LOGGER.debug(
                    "OctopusCoordinator: account %s, %s to %s → %d measurements",
                    account,
                    window[0],
                    today,
                    len(fetched),
                )
            acc["hourly_consumption"] = fetched or []
            acc[HOURLY_CONSUMPTION_DAYS] = days

            new_data[account] = acc

        _LOGGER.debug(
            "OctopusCoordinator: update complete, data keys=%s", list(new_data.keys())
        )
        return new_data

    async def async_fetch_hourly_consumption(
        self,
        account: str,
        start: datetime,
        end: datetime,
    ) -> list[dict[str, Any]] | None:
        """Fetch hourly electricity consumption for a specific range.

        Returns ``None`` when the request failed, so that callers can tell a
        failed request from a range that simply has no data (``[]``).
        """
        try:
            # octopy fetches the whole range, page by page, and raises if it
            # cannot get to the end of it, so this is never a partial list.
            # Its result also holds the other properties of the account; the
            # plain list is the first property's rows, as before.
            return list(
                await self._query(lambda c: c.hourly_consumption(account, start, end))
            )
        except OctopyException as err:
            _LOGGER.warning(
                "Failed to fetch hourly consumption for %s (%s to %s): %s",
                account,
                start,
                end,
                err or type(err).__name__,
            )
            return None
