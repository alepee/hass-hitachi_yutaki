"""API for Hitachi heat pumps."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback

from ..const import (
    CONF_MODBUS_DEVICE_ID,
    CONF_MODBUS_HOST,
    CONF_MODBUS_PORT,
    CONF_OUTDOOR_CYCLE,
    CONF_UNIT_ID,
    DEFAULT_UNIT_ID,
)
from .base import (
    GatewayCommunicationError,
    GatewayEndpointInUseError,
    HitachiApiClient,
)
from .modbus import ModbusApiClient
from .modbus.hc_a_mb import HcAMbApiClient
from .modbus.registers import GATEWAY_VARIANTS, HitachiRegisterMap
from .modbus.registers.hc_a_mb import HcAMbRegisterMap
from .modbus.transport import (
    ModbusTransport,
    async_get_entry_transport,
    async_temporary_transport,
)


@dataclass(frozen=True)
class GatewayInfo:
    """Gateway information."""

    manufacturer: str
    model: str
    client_class: type[HitachiApiClient]


DEFAULT_GATEWAY_TYPE = "modbus_atw_mbs_02"

GATEWAY_INFO = {
    "modbus_atw_mbs_02": GatewayInfo(
        manufacturer="Hitachi",
        model="ATW-MBS-02",
        client_class=ModbusApiClient,
    ),
    "modbus_hc_a_mb": GatewayInfo(
        manufacturer="Hitachi",
        model="HC-A(16/64)MB",
        client_class=HcAMbApiClient,
    ),
}


def create_register_map(
    gateway_type: str,
    unit_id: int = DEFAULT_UNIT_ID,
    gateway_variant: str | None = None,
    outdoor_cycle: int | None = None,
) -> HitachiRegisterMap | None:
    """Create the appropriate register map for the gateway type and variant.

    The ``outdoor_cycle`` argument only applies to the HC-A(16/64)MB gateway,
    where the outdoor register block is keyed on the outdoor refrigerant cycle
    (#353). It is ignored for other gateways.

    Returns None for ATW-MBS-02 gen2 (uses built-in default).
    """
    if gateway_type == "modbus_hc_a_mb":
        return HcAMbRegisterMap(unit_id=unit_id, outdoor_cycle=outdoor_cycle)

    # Check for variant-specific register map
    variants = GATEWAY_VARIANTS.get(gateway_type)
    if variants and gateway_variant and gateway_variant in variants:
        return variants[gateway_variant]()

    return None


def build_api_client(
    hass: HomeAssistant, config: Mapping[str, Any], transport: ModbusTransport
) -> HitachiApiClient:
    """Build the gateway client described by config entry (or flow) data.

    Callers stay gateway-agnostic: the client class and its register map are
    chosen from ``gateway_type`` and the gateway-specific keys stored with it.
    """
    gateway_type = config["gateway_type"]
    return GATEWAY_INFO[gateway_type].client_class(
        hass,
        name=config[CONF_NAME],
        transport=transport,
        register_map=create_register_map(
            gateway_type,
            config.get(CONF_UNIT_ID, DEFAULT_UNIT_ID),
            gateway_variant=config.get("gateway_variant"),
            outdoor_cycle=config.get(CONF_OUTDOOR_CYCLE),
        ),
    )


@callback
def create_api_client(
    hass: HomeAssistant, config: Mapping[str, Any], entry: ConfigEntry
) -> HitachiApiClient:
    """Create the client of a config entry, on its gateway's shared connection.

    The entry holds the connection until it unloads. Raises
    :class:`GatewayEndpointInUseError` when the gateway endpoint is already in
    use with incompatible link settings.
    """
    transport = async_get_entry_transport(
        hass,
        entry,
        config[CONF_MODBUS_HOST],
        config[CONF_MODBUS_PORT],
        config[CONF_MODBUS_DEVICE_ID],
    )
    return build_api_client(hass, config, transport)


@asynccontextmanager
async def async_temporary_api_client(
    hass: HomeAssistant, config: Mapping[str, Any]
) -> AsyncIterator[HitachiApiClient]:
    """Hold a client on the gateway's shared connection for the context.

    For flows and one-off probes; the client is closed on exit. Raises
    :class:`GatewayEndpointInUseError` when the gateway endpoint is already in
    use with incompatible link settings.
    """
    async with async_temporary_transport(
        hass,
        config[CONF_MODBUS_HOST],
        config[CONF_MODBUS_PORT],
        config[CONF_MODBUS_DEVICE_ID],
    ) as transport:
        client = build_api_client(hass, config, transport)
        try:
            yield client
        finally:
            await client.close()


__all__ = [
    "DEFAULT_GATEWAY_TYPE",
    "GATEWAY_INFO",
    "GatewayCommunicationError",
    "GatewayEndpointInUseError",
    "HitachiApiClient",
    "async_temporary_api_client",
    "build_api_client",
    "create_api_client",
    "create_register_map",
]
