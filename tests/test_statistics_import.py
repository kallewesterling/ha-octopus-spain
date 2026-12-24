"""The consumption statistics importer, run against a real recorder database.

Needs ``pytest-homeassistant-custom-component`` (see requirements-test-ha.txt);
skipped when it is not installed.

Every hour in the fake API is worth 1 kWh unless a test says otherwise, so the
expected ``sum`` of a row is simply its position in the series.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.components.recorder import get_instance  # noqa: E402
from homeassistant.components.recorder.statistics import (  # noqa: E402
    statistics_during_period,
)
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from octopy.exceptions import OctopyException  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
)
from pytest_homeassistant_custom_component.components.recorder.common import (  # noqa: E402
    async_wait_recording_done,
)

from custom_components.octopus_spain.const import DOMAIN  # noqa: E402
from custom_components.octopus_spain.coordinator import (  # noqa: E402
    OctopusCoordinator,
)
from custom_components.octopus_spain.sensor import (  # noqa: E402
    OctopusConsumptionStatisticsImporter,
)

ACCOUNT = "A-12345678"
STATISTIC_ID = "octopus_spain:energy_consumption_a_12345678"
NOW = "2026-03-20 12:00:00+00:00"
MONTH_START = datetime(2026, 3, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)

pytestmark = pytest.mark.freeze_time(NOW)


def at(day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=UTC)


class FakeClient:
    """Stands in for octopy's client: serves hourly rows from a dict."""

    def __init__(self) -> None:
        # 1 March 00:00 up to and including 18 March 23:00: 432 hours.
        self.rows: dict[datetime, str] = {
            MONTH_START + i * HOUR: "1.0" for i in range(18 * 24)
        }
        self.fail_days: set[int] = set()
        self.calls = 0

    async def hourly_consumption(self, account, start, end, **kwargs):
        self.calls += 1
        await asyncio.sleep(0)
        if start.day in self.fail_days:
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
    await importer._async_process_update()
    await async_wait_recording_done(hass)


async def stored(hass) -> dict[datetime, float]:
    """Every stored row of the statistic: hour start -> cumulative sum."""
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2026, 1, 1, tzinfo=UTC),
        None,
        {STATISTIC_ID},
        "hour",
        None,
        {"sum"},
    )
    return {
        dt_util.utc_from_timestamp(row["start"]): round(row["sum"], 6)
        for row in result.get(STATISTIC_ID, [])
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

    await asyncio.gather(
        importer._async_process_update(), importer._async_process_update()
    )
    await async_wait_recording_done(hass)

    assert client.calls == 20, "one run fetches 1 to 20 March; the other must not"
    assert_gapless(await stored(hass), 432)
