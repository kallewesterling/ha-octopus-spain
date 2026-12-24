"""Live integration tests — hit the real Octopus Spain API via octopy.

Skipped automatically unless credentials are present in .env.test. Copy
.env.test.example to .env.test and fill in your API key (or email + password).

Run only live tests:    pytest -m live -v
Run only unit tests:    pytest -m "not live" -v

The live tests need network access, so run them in an environment without
pytest-homeassistant-custom-component (requirements-test.txt only): that
plugin blocks sockets for the whole test session.
"""

from datetime import UTC, datetime, timedelta

import aiohttp
import pytest

# Needs the octopy async client; skip cleanly if the [async] extra is absent.
pytest.importorskip("octopy.aio")
from octopy.aio import AsyncKrakenGraphQLClient  # noqa: E402

from custom_components.octopus_spain.const import COUNTRY  # noqa: E402
from custom_components.octopus_spain.lib.transform import (  # noqa: E402
    parse_account_summary,
)

pytestmark = pytest.mark.live


# The two fixtures below are made for each test, not once per session. Every
# test runs on an event loop of its own, and an aiohttp session only works on
# the loop it was made on: a client shared by the whole session fails, from the
# second test that sends a request, with "Timeout context manager should be
# used inside a task". A login per test is a handful of extra requests.


@pytest.fixture
async def authed_client(live_config):
    """A client logged in for this test, on this test's event loop."""
    # aiohttp picks aiodns when it is installed, and Home Assistant installs
    # it. The stdlib resolver avoids depending on that pairing working; it is
    # set on this session only, not on every connector in the test run.
    connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
    async with aiohttp.ClientSession(connector=connector) as session:
        client = await AsyncKrakenGraphQLClient.login(
            country=COUNTRY, session=session, **live_config
        )
        assert client.token, "Login failed — check credentials in .env.test"
        yield client


@pytest.fixture
async def accounts(authed_client):
    accs = await authed_client.account_numbers()
    assert accs, "No accounts returned from API"
    return accs


class TestLiveLogin:
    async def test_login_succeeds(self, authed_client):
        assert authed_client.token is not None


class TestLiveAccounts:
    async def test_returns_at_least_one_account(self, accounts):
        assert isinstance(accounts, list)
        assert len(accounts) > 0
        for acc in accounts:
            assert acc.startswith("A-"), f"Unexpected account format: {acc}"


class TestLiveAccount:
    async def test_account_data_shape(self, authed_client, accounts):
        data = parse_account_summary(await authed_client.account_summary(accounts[0]))
        assert isinstance(data, dict), f"Expected dict, got {type(data)}"
        assert "octopus_credit" in data, (
            "Missing octopus_credit — transform returned empty, check the ledgers"
        )
        assert isinstance(data["octopus_credit"], float)

    async def test_last_invoice_shape(self, authed_client, accounts):
        data = parse_account_summary(await authed_client.account_summary(accounts[0]))
        assert "last_invoice" in data
        inv = data["last_invoice"]
        assert "amount" in inv
        assert "start" in inv
        assert "end" in inv
        if inv["start"] is not None:
            assert hasattr(inv["start"], "year"), "start should be a date object"
        if inv["end"] is not None:
            assert hasattr(inv["end"], "year"), "end should be a date object"


class TestLiveHourlyConsumption:
    async def test_returns_list(self, authed_client, accounts):
        end = datetime.now(UTC)
        start = end - timedelta(days=2)
        result = await authed_client.hourly_consumption(accounts[0], start, end)

        assert isinstance(result, list)
        for m in result:
            assert {"value", "startAt", "endAt", "unit"} <= set(m)
