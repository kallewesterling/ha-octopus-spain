"""The consumption statistics importer, run against a real recorder database.

Needs ``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed.

Every hour in the fake API is worth 1 kWh unless a test says otherwise, so the
expected ``sum`` of a row is simply its position in the series.

The first half of the file runs one importer by hand. The second half sets the
config entry up, so that the coordinator and the importers run as they do in
Home Assistant, and counts the requests the fake API receives.
"""

import asyncio
import time
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.components.recorder import get_instance  # noqa: E402
from homeassistant.components.recorder.statistics import (  # noqa: E402
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from octopy.exceptions import OctopyException  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
)
from pytest_homeassistant_custom_component.components.recorder.common import (  # noqa: E402
    async_wait_recording_done,
)

from custom_components.octopus_spain.const import (  # noqa: E402
    CONF_APIKEY,
    CONF_AUTH_TYPE,
    CONF_EMAIL,
    CONF_PASSWORD,
    DOMAIN,
)
from custom_components.octopus_spain.coordinator import (  # noqa: E402
    OctopusCoordinator,
)
from custom_components.octopus_spain.statistics import (  # noqa: E402
    OctopusConsumptionStatisticsImporter,
)

ACCOUNT = "A-12345678"
STATISTIC_ID = "octopus_spain:energy_consumption_a_12345678"
OTHER = "A-87654321"
OTHER_STATISTIC_ID = "octopus_spain:energy_consumption_a_87654321"
LOGIN = "custom_components.octopus_spain.coordinator.AsyncKrakenGraphQLClient.login"
NOW = "2026-03-20 12:00:00+00:00"
MONTH_START = datetime(2026, 3, 1, tzinfo=UTC)
# Midnight on 1 March in Spain, which is on winter time (UTC+1) until the 29th.
LOCAL_MONTH_START = datetime(2026, 2, 28, 23, tzinfo=UTC)
HOUR = timedelta(hours=1)
# The key of the coordinator's per-day results, spelled out on purpose: it is
# part of what the coordinator promises the importer.
DAYS_KEY = "hourly_consumption_days"
# What one coordinator update requests at NOW: the seven UTC days up to today,
# in one request.
COORDINATOR_DAYS = [(ACCOUNT, date(2026, 3, day)) for day in range(14, 21)]

pytestmark = pytest.mark.freeze_time(NOW)


def at(day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=UTC)


class FakeClient:
    """Stands in for octopy's client: serves hourly rows from a dict.

    Every account gets the same rows.
    """

    def __init__(self) -> None:
        self.accounts = [ACCOUNT]
        # When the token runs out, which the coordinator logs after a login.
        self.expires_at: datetime | None = None
        # 1 March 00:00 up to and including 18 March 23:00: 432 hours.
        self.rows: dict[datetime, str] = {
            MONTH_START + i * HOUR: "1.0" for i in range(18 * 24)
        }
        self.fail_days: set[int] = set()
        self.fail_summary = False
        self.fail_summary_accounts: set[str] = set()
        self.calls = 0
        # (account, UTC day) for every day of every consumption request, in
        # order: a request for a week is recorded like seven for a day each.
        self.requests: list[tuple[str, date]] = []
        # How many days each request covered, which tells those two apart.
        self.call_days: list[int] = []
        # A request covering this day of the month waits until ``release`` is set.
        self.hold_day: int | None = None
        self.release = asyncio.Event()
        self.holding = 0
        self.cancelled = 0

    async def account_numbers(self):
        return list(self.accounts)

    async def account_summary(self, account):
        if self.fail_summary or account in self.fail_summary_accounts:
            raise OctopyException("simulated API failure")
        return {}

    async def hourly_consumption(self, account, start, end, **kwargs):
        self.calls += 1
        covered = []
        day_start = start
        while day_start < end:
            covered.append(day_start.day)
            self.requests.append((account, day_start.date()))
            day_start += timedelta(days=1)
        self.call_days.append(len(covered))
        await asyncio.sleep(0)
        if self.hold_day in covered:
            self.holding += 1
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        if self.fail_days.intersection(covered):
            raise OctopyException("simulated API failure")
        return [
            {
                "value": value,
                "unit": "kwh",
                "startAt": begin.isoformat(),
                "endAt": (begin + HOUR).isoformat(),
            }
            for begin, value in sorted(self.rows.items())
            if start <= begin < end
        ]


@pytest.fixture(autouse=True)
def _recorder_before_hass(recorder_mock):
    """Home Assistant's test recorder has to be set up before ``hass``."""


@pytest.fixture
def client() -> FakeClient:
    return FakeClient()


@pytest.fixture
def coordinator(hass: HomeAssistant, client: FakeClient):
    """A real coordinator talking to the fake client."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    coordinator = OctopusCoordinator(
        hass, entry, email=None, password=None, api_key="test-key"
    )
    coordinator._client = client
    coordinator.data = {ACCOUNT: {"hourly_consumption": []}}
    return coordinator


def new_importer(hass, coordinator) -> OctopusConsumptionStatisticsImporter:
    return OctopusConsumptionStatisticsImporter(
        hass=hass, coordinator=coordinator, account=ACCOUNT, single=True
    )


async def run(hass, importer) -> None:
    await importer.async_import()
    await async_wait_recording_done(hass)


async def settle(hass) -> None:
    """Wait for the imports that are running, then for the recorder to store them."""
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)


async def wait_until(hass, condition, what: str) -> None:
    """Wait up to five seconds of real time for ``condition()`` to hold.

    The event loop's clock is frozen along with the test's time, so a timeout
    counted by asyncio would never run out. A sleep in a worker thread does.
    """
    for _ in range(500):
        if condition():
            return
        await hass.async_add_executor_job(time.sleep, 0.01)
    pytest.fail(f"gave up waiting for {what}")


async def stored(hass, statistic_id: str = STATISTIC_ID) -> dict[datetime, float]:
    """Every stored row of the statistic: hour start -> cumulative sum."""
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2026, 1, 1, tzinfo=UTC),
        None,
        {statistic_id},
        "hour",
        None,
        {"sum"},
    )
    return {
        dt_util.utc_from_timestamp(row["start"]): round(row["sum"], 6)
        for row in result.get(statistic_id, [])
    }


def assert_gapless(rows: dict[datetime, float], hours: int) -> None:
    """All of the first ``hours`` hours of March are there, each adding 1 kWh."""
    assert len(rows) == hours
    for i in range(hours):
        assert rows[MONTH_START + i * HOUR] == float(i + 1), MONTH_START + i * HOUR


async def test_first_import(hass, coordinator) -> None:
    await run(hass, new_importer(hass, coordinator))

    assert_gapless(await stored(hass), 432)


async def test_failed_day_is_not_skipped(hass, coordinator, client) -> None:
    """A failed request must not let later days be imported past it."""
    importer = new_importer(hass, coordinator)

    client.fail_days = {12}
    await run(hass, importer)

    rows = await stored(hass)
    assert max(rows) == at(11, 23), "nothing may be imported after the failed day"
    assert_gapless(rows, 11 * 24)

    client.fail_days = set()
    await run(hass, importer)

    assert_gapless(await stored(hass), 432)


async def test_hour_arriving_days_later_is_imported(
    hass, coordinator, client, freezer
) -> None:
    """An hour published late is picked up by the daily look-back."""
    importer = new_importer(hass, coordinator)
    del client.rows[at(17, 10)]
    await run(hass, importer)
    assert len(await stored(hass)) == 431

    client.rows[at(17, 10)] = "1.0"
    freezer.tick(timedelta(days=1))
    await run(hass, importer)

    assert_gapless(await stored(hass), 432)


async def test_hour_arriving_same_day_is_imported(hass, coordinator, client) -> None:
    """A hole in the newest day is filled on the very next run."""
    importer = new_importer(hass, coordinator)
    del client.rows[at(18, 10)]
    await run(hass, importer)
    assert len(await stored(hass)) == 431

    client.rows[at(18, 10)] = "1.0"
    await run(hass, importer)

    assert_gapless(await stored(hass), 432)


async def test_corrected_value_replaces_the_old_one(hass, coordinator, client) -> None:
    """A revised reading updates its row and every sum after it."""
    await run(hass, new_importer(hass, coordinator))

    client.rows[at(18, 5)] = "3.0"
    # A new importer, as after a restart of Home Assistant.
    await run(hass, new_importer(hass, coordinator))

    rows = await stored(hass)
    assert len(rows) == 432
    assert rows[at(18, 4)] == 17 * 24 + 5
    assert rows[at(18, 5)] == 17 * 24 + 5 + 3
    assert rows[at(18, 23)] == 432 + 2


async def test_rows_the_api_no_longer_returns_are_kept(
    hass, coordinator, client
) -> None:
    """A day that comes back empty later does not disturb what is stored."""
    await run(hass, new_importer(hass, coordinator))

    for hour in range(24):
        del client.rows[at(15, hour)]
    await run(hass, new_importer(hass, coordinator))

    assert_gapless(await stored(hass), 432)


async def test_misaligned_timestamp_does_not_block_the_import(
    hass, coordinator, client
) -> None:
    """One reading that is not on the hour is skipped; the rest is imported."""
    client.rows[at(18, 10, 30)] = "9.0"

    await run(hass, new_importer(hass, coordinator))

    assert_gapless(await stored(hass), 432)


async def test_overlapping_runs_do_not_both_import(hass, coordinator, client) -> None:
    importer = new_importer(hass, coordinator)

    await asyncio.gather(importer.async_import(), importer.async_import())
    await async_wait_recording_done(hass)

    assert client.calls == 21, "one run fetches 28 Feb to 20 March; the other must not"
    assert_gapless(await stored(hass), 432)


async def test_first_import_starts_at_local_midnight_on_the_first(
    hass, coordinator, client
) -> None:
    """The month starts at midnight in Spain, an hour before it does in UTC."""
    for hour in range(24):
        client.rows[datetime(2026, 2, 28, hour, tzinfo=UTC)] = "5.0"

    await run(hass, new_importer(hass, coordinator))

    rows = await stored(hass)
    assert min(rows) == LOCAL_MONTH_START, "the first local hour of the month"
    assert rows[LOCAL_MONTH_START] == 5.0
    assert rows[at(1, 0)] == 6.0
    assert rows[at(18, 23)] == 5.0 + 432
    assert len(rows) == 433


@pytest.mark.freeze_time("2026-07-10 12:00:00+00:00")
async def test_first_import_starts_at_local_midnight_in_summer(
    hass, coordinator, client
) -> None:
    """On summer time (UTC+2) the month starts at 22:00 UTC the day before."""
    client.rows = {
        datetime(2026, 6, 30, 20, tzinfo=UTC) + i * HOUR: "1.0" for i in range(6)
    }

    await run(hass, new_importer(hass, coordinator))

    assert await stored(hass) == {
        datetime(2026, 6, 30, 22, tzinfo=UTC): 1.0,
        datetime(2026, 6, 30, 23, tzinfo=UTC): 2.0,
        datetime(2026, 7, 1, 0, tzinfo=UTC): 3.0,
        datetime(2026, 7, 1, 1, tzinfo=UTC): 4.0,
    }


async def test_cancelled_import_frees_the_importer_and_writes_nothing(
    hass, coordinator, client
) -> None:
    """Cancelled half-way, an import stores nothing and the next one runs."""
    importer = new_importer(hass, coordinator)
    client.hold_day = 10
    task = asyncio.ensure_future(importer.async_import())
    await wait_until(hass, lambda: client.holding, "the import to reach 10 March")

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await async_wait_recording_done(hass)
    assert await stored(hass) == {}, "the days read before the cancellation"

    client.hold_day = None
    # Skipped as "already running" if the cancelled run had kept its lock.
    await run(hass, importer)

    assert_gapless(await stored(hass), 432)


# --- With the config entry set up --------------------------------------------


@pytest.fixture
def entry(hass: HomeAssistant, client: FakeClient, enable_custom_integrations):
    """A config entry, not set up yet, whose sign-ins return the fake client."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Octopus Spain",
        data={
            CONF_AUTH_TYPE: "apikey",
            CONF_APIKEY: "test-key",
            CONF_EMAIL: None,
            CONF_PASSWORD: None,
        },
    )
    entry.add_to_hass(hass)
    with patch(LOGIN, AsyncMock(return_value=client)):
        yield entry


async def set_up(hass, entry) -> OctopusCoordinator:
    """Set the entry up, let the first import finish, return the coordinator."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)
    assert entry.state is ConfigEntryState.LOADED
    return entry.runtime_data.coordinator


async def refresh(hass, coordinator) -> None:
    """One coordinator update, and the imports it starts."""
    await coordinator.async_refresh()
    await settle(hass)


async def unload(hass, entry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_does_not_wait_for_the_first_import(hass, entry, client) -> None:
    """Setup returns while the first import is still waiting for the API."""
    client.hold_day = 10
    setup = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
    try:
        await wait_until(
            hass, setup.done, "setup to return while an import request is pending"
        )
        assert setup.result() is True
        assert entry.state is ConfigEntryState.LOADED
        await wait_until(hass, lambda: client.holding, "the import to reach 10 March")
        await async_wait_recording_done(hass)
        assert await stored(hass) == {}
    finally:
        client.release.set()
        await setup

    await settle(hass)
    assert_gapless(await stored(hass), 432)
    await unload(hass, entry)


async def test_unload_cancels_the_import_and_a_reload_imports(
    hass, entry, client
) -> None:
    """Unloading stops a running import; nothing of it is stored."""
    client.hold_day = 10
    setup = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
    try:
        await wait_until(
            hass, setup.done, "setup to return while an import request is pending"
        )
        await wait_until(hass, lambda: client.holding, "the import to reach 10 March")
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        client.release.set()
        await setup

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert client.cancelled == 1
    calls = client.calls
    await settle(hass)
    assert client.calls == calls, "the cancelled import went on making requests"
    assert await stored(hass) == {}, "the days read before the cancellation"

    client.hold_day = None
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert_gapless(await stored(hass), 432)
    await unload(hass, entry)


async def test_first_import_only_requests_days_the_coordinator_did_not(
    hass, entry, client
) -> None:
    """The backfill takes the coordinator's week and asks for the rest."""
    await set_up(hass, entry)

    backfill = [(ACCOUNT, date(2026, 2, 28))]
    backfill += [(ACCOUNT, date(2026, 3, day)) for day in range(1, 14)]
    assert client.requests == COORDINATOR_DAYS + backfill
    # The coordinator's week is one request; the importer asks day by day.
    assert client.call_days == [7] + [1] * 14
    assert_gapless(await stored(hass), 432)
    await unload(hass, entry)


async def test_normal_cycle_makes_no_requests_beyond_the_coordinators(
    hass, entry, client
) -> None:
    """The importer needs the last few days; the coordinator just read them."""
    coordinator = await set_up(hass, entry)
    for hour in range(6):
        client.rows[at(19, hour)] = "1.0"
    client.requests.clear()
    client.call_days.clear()

    await refresh(hass, coordinator)

    assert client.requests == COORDINATOR_DAYS
    assert client.call_days == [7]
    assert_gapless(await stored(hass), 432 + 6)
    await unload(hass, entry)


async def test_daily_look_back_only_requests_days_the_coordinator_did_not(
    hass, entry, client, freezer
) -> None:
    """The look-back asks for the days before the coordinator's week."""
    coordinator = await set_up(hass, entry)
    del client.rows[at(12, 10)]
    client.requests.clear()
    client.call_days.clear()
    await refresh(hass, coordinator)
    assert client.requests == COORDINATOR_DAYS, "no look-back twice in a day"

    client.rows[at(12, 10)] = "3.0"
    client.requests.clear()
    client.call_days.clear()
    freezer.tick(timedelta(days=1))
    await refresh(hass, coordinator)

    # Ten days back from the newest stored hour, 18 March, up to today.
    looked_back = [(ACCOUNT, date(2026, 3, day)) for day in range(8, 15)]
    updated = [(ACCOUNT, date(2026, 3, day)) for day in range(15, 22)]
    assert client.requests == updated + looked_back
    assert client.call_days == [7] + [1] * 7
    rows = await stored(hass)
    assert rows[at(12, 10)] == 11 * 24 + 10 + 3
    assert rows[at(18, 23)] == 432 + 2
    await unload(hass, entry)


async def test_coordinator_keeps_the_week_by_day(hass, entry, client) -> None:
    """One answer, kept per UTC day for the importer; a day without rows is []."""
    coordinator = await set_up(hass, entry)

    data = coordinator.data[ACCOUNT]
    days = data[DAYS_KEY]
    assert list(days) == [date(2026, 3, day) for day in range(14, 21)]
    for day in range(14, 19):
        assert [m["startAt"] for m in days[date(2026, 3, day)]] == [
            at(day, hour).isoformat() for hour in range(24)
        ]
    # The API has nothing for the last two days yet: empty, not failed.
    assert days[date(2026, 3, 19)] == []
    assert days[date(2026, 3, 20)] == []
    # The flat list is the whole answer, in the API's order.
    assert [m["startAt"] for m in data["hourly_consumption"]] == [
        at(day, hour).isoformat() for day in range(14, 19) for hour in range(24)
    ]
    assert set(data["hourly_consumption"][-1]) == {"startAt", "endAt", "value", "unit"}
    await unload(hass, entry)


async def test_coordinator_marks_every_day_failed_when_the_request_fails(
    hass, entry, client
) -> None:
    """The week is one request, so its days fail together: None, never []."""
    client.fail_days = {19}

    coordinator = await set_up(hass, entry)

    data = coordinator.data[ACCOUNT]
    assert list(data[DAYS_KEY]) == [date(2026, 3, day) for day in range(14, 21)]
    assert set(data[DAYS_KEY].values()) == {None}
    assert data["hourly_consumption"] == []
    await unload(hass, entry)


async def test_days_are_fetched_again_not_kept_when_the_summary_fails(
    hass, entry, client, caplog
) -> None:
    """Like the flat list, the days are not among an account's kept values."""
    client.accounts.append(OTHER)
    client.fail_summary_accounts = {OTHER}
    coordinator = await set_up(hass, entry)
    assert set(coordinator.data[OTHER]) == {"hourly_consumption", DAYS_KEY}
    for hour in range(6):
        client.rows[at(19, hour)] = "1.0"
    caplog.clear()

    await refresh(hass, coordinator)

    # The summary of this account has never worked, so there is nothing to
    # keep; the days of the first update must not count as kept values.
    assert f"Could not update account {OTHER}" in caplog.text
    assert "it has no previous values yet" in caplog.text
    assert "keeping its previous values" not in caplog.text
    assert set(coordinator.data[OTHER]) == {"hourly_consumption", DAYS_KEY}
    assert len(coordinator.data[OTHER][DAYS_KEY][date(2026, 3, 19)]) == 6
    assert_gapless(await stored(hass, OTHER_STATISTIC_ID), 432 + 6)
    await unload(hass, entry)


async def test_days_the_coordinator_failed_to_fetch_stop_the_import(
    hass, entry, client
) -> None:
    """Like a failed request of the importer's own: nothing past a failed day."""
    coordinator = await set_up(hass, entry)
    for hour in range(24):
        client.rows[at(19, hour)] = "1.0"
    for hour in range(6):
        client.rows[at(20, hour)] = "1.0"
    client.fail_days = {19}
    client.requests.clear()

    await refresh(hass, coordinator)

    assert client.requests == COORDINATOR_DAYS, "the importer must not ask again"
    rows = await stored(hass)
    assert max(rows) == at(18, 23), "nothing may be imported from a failed request"
    assert_gapless(rows, 432)

    client.fail_days = set()
    await refresh(hass, coordinator)

    assert_gapless(await stored(hass), 432 + 24 + 6)
    await unload(hass, entry)


async def test_failed_update_starts_no_import(hass, entry, client) -> None:
    """After an update that failed there is nothing new to import."""
    coordinator = await set_up(hass, entry)
    client.fail_summary = True
    client.requests.clear()

    await refresh(hass, coordinator)

    assert coordinator.last_update_success is False
    assert client.requests == []
    await unload(hass, entry)


async def test_account_that_appears_later_is_imported(hass, entry, client) -> None:
    """An account first listed in a later update gets its statistics too."""
    coordinator = await set_up(hass, entry)
    assert await stored(hass, OTHER_STATISTIC_ID) == {}

    client.accounts.append(OTHER)
    await refresh(hass, coordinator)

    assert_gapless(await stored(hass, OTHER_STATISTIC_ID), 432)
    assert_gapless(await stored(hass), 432)
    await unload(hass, entry)
