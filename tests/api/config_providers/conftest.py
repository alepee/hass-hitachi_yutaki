"""Fixtures for the gateway configuration provider tests."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import pytest

PROVIDERS = "custom_components.hitachi_yutaki.api.config_providers"


@asynccontextmanager
async def _temporary_transport(*_args, **_kwargs) -> AsyncIterator[MagicMock]:
    """Hand out a mock transport instead of holding a shared Modbus link."""
    yield MagicMock()


@pytest.fixture(autouse=True)
def mock_temporary_transport():
    """Keep the providers' probe clients off Home Assistant's Modbus links.

    The tests hand the providers mocked clients (``GATEWAY_INFO`` patched);
    the transport they would be built on is never used.
    """
    with (
        patch(
            f"{PROVIDERS}.atw_mbs_02.async_temporary_transport", _temporary_transport
        ),
        patch(f"{PROVIDERS}.hc_a_mb.async_temporary_transport", _temporary_transport),
    ):
        yield
