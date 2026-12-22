"""Othex tests never reach the network.

Every lookup (search, news, scores, prices, Wikipedia, pages) goes through a
fake HTTP transport that refuses the call, and DNS answers nothing, unless a
test installs its own fakes on ``engine.lookups``. Under that is the barrier of
tests/conftest.py, for the whole suite.
"""

import httpx
import pytest

import app.safe_log  # noqa: F401  (its log filters, as in the running app)
from app.othex.bot import lookup


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("network is off in tests", request=request)


async def _no_dns(host: str, port: int) -> list[str]:
    raise OSError("DNS is off in tests")


@pytest.fixture(autouse=True)
def _no_lookup_network(monkeypatch):
    monkeypatch.setattr(lookup, "default_transport", lambda: httpx.MockTransport(_refuse))
    monkeypatch.setattr(
        lookup,
        "pinned_page_transport",
        lambda resolve=None, inner=None: httpx.MockTransport(_refuse),
    )
    monkeypatch.setattr(lookup, "system_resolve", _no_dns)


@pytest.fixture(autouse=True)
def _fresh_radio_keys():
    """Which radio holds which key is remembered for one run: every test starts empty."""
    from app.othex import radio_store

    radio_store._key_now.clear()
    yield
    radio_store._key_now.clear()


@pytest.fixture(autouse=True)
def _fresh_keyword_cache():
    """Ask keyword replies are cached for minutes: every test starts empty."""
    from app.othex.bot import keywords

    keywords.clear_cache()
    yield
    keywords.clear_cache()
