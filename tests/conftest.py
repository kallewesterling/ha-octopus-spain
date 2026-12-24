import os

import pytest
from dotenv import load_dotenv

load_dotenv(".env.test")


def _live_config():
    """Return octopy login kwargs from the environment, or None if unset."""
    apikey = os.getenv("OCTOPUS_APIKEY")
    email = os.getenv("OCTOPUS_EMAIL")
    password = os.getenv("OCTOPUS_PASSWORD")
    if not apikey and not (email and password):
        return None
    return {"api_key": apikey, "email": email, "password": password}


def pytest_collection_modifyitems(config, items):
    """Skip live tests automatically when credentials are not available."""
    if _live_config() is not None:
        return
    skip = pytest.mark.skip(
        reason="No credentials found in .env.test — skipping live tests"
    )
    for item in items:
        if item.get_closest_marker("live"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def live_config():
    """octopy login kwargs from .env.test (skips the test if none present)."""
    cfg = _live_config()
    if cfg is None:
        pytest.skip("No credentials found in .env.test")
    return cfg
