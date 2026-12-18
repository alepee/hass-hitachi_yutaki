"""Entries on one gateway share Home Assistant's Modbus connection (#419, #579).

Through the real ``homeassistant.components.modbus`` connection registry, with
modbus-connection's in-memory connection standing in for the socket.
"""

from __future__ import annotations

from unittest.mock import patch

from modbus_connection import ModbusTlsParams
from modbus_connection.mock import MockModbusConnection
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hitachi_yutaki.api import (
    GatewayEndpointInUseError,
    async_temporary_api_client,
    create_api_client,
)
from custom_components.hitachi_yutaki.api.config_providers.modbus import (
    ModbusConfigProvider,
)
from custom_components.hitachi_yutaki.const import (
    CONF_MODBUS_DEVICE_ID,
    CONF_MODBUS_HOST,
    CONF_MODBUS_PORT,
    CONF_UNIT_ID,
    DOMAIN,
)
from homeassistant.components.modbus import async_get_temporary_unit
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

HOST = "192.0.2.10"
PORT = 502


@pytest.fixture(autouse=True)
def connections() -> list[MockModbusConnection]:
    """Build in-memory connections instead of tmodbus ones; return them."""
    built: list[MockModbusConnection] = []

    def _build(_params):
        connection = MockModbusConnection()
        built.append(connection)
        return connection

    with patch(
        "homeassistant.components.modbus.connection.ModbusConnection",
        side_effect=_build,
    ):
        yield built


def _data(unit_id: int, **overrides) -> dict:
    """Return the data of an HC-A(16/64)MB entry on the shared gateway."""
    return {
        "gateway_type": "modbus_hc_a_mb",
        "name": f"Unit {unit_id}",
        CONF_MODBUS_HOST: HOST,
        CONF_MODBUS_PORT: PORT,
        CONF_MODBUS_DEVICE_ID: 1,
        CONF_UNIT_ID: unit_id,
        **overrides,
    }


def _entry(hass: HomeAssistant, unit_id: int, **overrides) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, title=f"Unit {unit_id}", data=_data(unit_id, **overrides)
    )
    entry.add_to_hass(hass)
    return entry


async def test_entries_on_one_gateway_share_one_connection(hass, connections):
    """Several units on one gateway, same Modbus device id: one connection."""
    first, second = _entry(hass, 0), _entry(hass, 1)
    first_client = create_api_client(hass, first.data, first)
    second_client = create_api_client(hass, second.data, second)

    assert len(connections) == 1

    # Both clients read through the one connection.
    connections[0].for_unit(1).input[0] = [3846, 103, 56]
    assert await first_client.async_get_unique_id() == "3846-103-56"
    assert await second_client.async_get_unique_id() == "3846-103-56"
    assert first_client.connected and second_client.connected


async def test_connection_closes_behind_the_last_entry(hass, connections):
    """An unloading entry leaves the link up for the others."""
    first, second = _entry(hass, 0), _entry(hass, 1)
    first_client = create_api_client(hass, first.data, first)
    second_client = create_api_client(hass, second.data, second)
    connections[0].for_unit(1).input[0] = [1, 2, 3]
    await first_client.async_get_unique_id()

    await first._async_process_on_unload(hass)

    assert first_client.connected is False  # its transport is closed
    assert connections[0].connected is True
    assert await second_client.async_get_unique_id() == "1-2-3"

    await second._async_process_on_unload(hass)

    assert connections[0].connected is False
    # Closed for good: the next entry gets a new connection.
    third = _entry(hass, 2)
    create_api_client(hass, third.data, third)
    assert len(connections) == 2


async def test_flow_probe_shares_the_connection_of_the_entries(hass, connections):
    """A config flow's temporary client rides on the entries' connection."""
    entry = _entry(hass, 0)
    client = create_api_client(hass, entry.data, entry)
    connections[0].for_unit(1).input[0] = [1, 2, 3]
    await client.async_get_unique_id()

    async with async_temporary_api_client(hass, _data(2)) as probe:
        assert await probe.async_get_unique_id() == "1-2-3"
    assert probe.connected is False

    assert len(connections) == 1
    assert connections[0].connected is True
    assert client.connected is True


async def test_lost_link_advances_every_entry_epoch(hass, connections):
    """The library reports a lost link to all the entries on the gateway."""
    first, second = _entry(hass, 0), _entry(hass, 1)
    clients = [
        create_api_client(hass, first.data, first),
        create_api_client(hass, second.data, second),
    ]
    epochs = [client.connection_epoch for client in clients]

    connections[0].simulate_connection_lost()

    assert all(
        client.connection_epoch > epoch
        for client, epoch in zip(clients, epochs, strict=True)
    )


async def test_endpoint_in_use_with_other_settings(hass):
    """A gateway endpoint held over incompatible settings is a clean error."""
    tls = ModbusTlsParams(host=HOST, port=PORT)
    async with async_get_temporary_unit(hass, tls, 1):
        entry = _entry(hass, 0)
        with pytest.raises(GatewayEndpointInUseError):
            create_api_client(hass, entry.data, entry)

        validation = await ModbusConfigProvider().async_validate_connection(
            hass, _data(0)
        )
        assert validation.error == "endpoint_in_use"


async def test_setup_retries_while_the_endpoint_is_in_use(hass):
    """Setup reports the conflict as not ready, and retries later."""
    entry = _entry(hass, 0, profile="yutaki_s")
    hass.config_entries.async_update_entry(entry, unique_id="hitachi_yutaki_x_0")
    tls = ModbusTlsParams(host=HOST, port=PORT)
    async with async_get_temporary_unit(hass, tls, 1):
        raised: list[Exception] = []

        def _factory(*args):
            try:
                return create_api_client(*args)
            except Exception as exc:
                raised.append(exc)
                raise

        with patch(
            "custom_components.hitachi_yutaki.create_api_client", side_effect=_factory
        ):
            assert not await hass.config_entries.async_setup(entry.entry_id)
        # The retry comes from the endpoint conflict, whatever its message
        # (translated since HA 2026.12).
        assert [type(exc) for exc in raised] == [GatewayEndpointInUseError]
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    # The modbus dependency sets up without any YAML configuration.
    assert "modbus" in hass.config.components
