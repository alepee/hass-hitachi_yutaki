"""Modbus transport for the Hitachi gateways.

Only knows Modbus: the link, its recovery, and the three register operations
the gateways need. Register maps, sentinels and every gateway rule live in
:class:`ModbusApiClient`, which receives a transport.

The link belongs to Home Assistant. Every transport holds a unit on the shared
connection of Home Assistant's ``modbus`` integration (``modbus-connection``):
all the entries on one gateway endpoint use one TCP connection, whose requests
are queued (#419, #579). A setup takes a unit bound to its config entry
(:func:`async_get_entry_transport`), released when the entry unloads; a config
flow takes a temporary one (:func:`async_temporary_transport`). Requests
connect lazily, and the library drops the link by itself when the socket is
lost or the replies desynchronize.

One operation at a time: register operations, connection, reconnection and
close share one lock. The poll and the commands from Home Assistant share the
transport, so without it a reconnection started by a failed read could drop
the link under a write still waiting for its acknowledgement.

Closing is final. Requests reopen a dropped link on their own, so a poll still
in flight when the entry unloads would bring the link back. Once
:meth:`ModbusTransport.close` is called, every later operation fails without
reaching the library: register operations raise
:class:`GatewayCommunicationError`, connect and reconnect return False. Closing
never drops the shared link, which other entries may be using: Home Assistant
closes it behind the last holder. A transport is never reopened: a new setup
builds a new client.

Register operations return plain values. A Modbus exception response from the
gateway is returned as ``None`` (reads) or ``False`` (writes); a communication
failure raises :class:`GatewayCommunicationError`, chained to the library or
socket exception, so the caller decides whether to reconnect and retry. No
library exception leaves this module.

Exception responses are logged with their detail (exception code): at WARNING
for input-register reads and writes, which callers do not expect to fail, and
at DEBUG for holding-register reads, where a refused read is routine (absent
sensor, fallback register).

Connection epoch (#476): readings taken on two different links may come from a
gateway that rebooted in between, so :attr:`ModbusTransport.connection_epoch`
advances whenever a new link may have been opened:

- when the library reports the link lost (``on_connection_lost``);
- when a request starts while the link is down, since it opens a new one;
- when a transport of this integration sees the link go down, by dropping it
  itself or through a failed request that left it down: every transport of the
  integration on the same endpoint advances, because the library does not
  report a link dropped by one of its holders (``disconnect()``, or its own
  drop on a desynchronized reply) to the others.

Residual gap: a link dropped by another integration holding the same endpoint,
or by the library on that integration's request, and reopened by it before any
request of ours, goes unnoticed until the periodic unit check. Gateways are
rarely shared with another integration.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, MutableSet
from contextlib import asynccontextmanager
import logging
from typing import TYPE_CHECKING, Any
import weakref

from modbus_connection import (
    ModbusError,
    ModbusExceptionError,
    ModbusTcpParams,
    ModbusUnit,
)

from homeassistant.components.modbus import async_get_temporary_unit, async_get_unit
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from ...const import DOMAIN
from ..base import GatewayCommunicationError, GatewayEndpointInUseError

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

DEFAULT_CONNECT_ATTEMPTS = 3

# Read by connect() to open the link: requests connect lazily and the library
# has no other way to open one. Any answer proves the link, an exception
# response included, so the register needs no meaning on either gateway.
PROBE_ADDRESS = 0

# The transports of this integration, per gateway endpoint (see the module
# docstring, connection epoch).
_TRANSPORTS = f"{DOMAIN}_modbus_transports"


def _peers(hass: HomeAssistant, params: ModbusTcpParams) -> MutableSet[ModbusTransport]:
    """Return the transports of this integration on the endpoint of ``params``."""
    registry: dict[Any, MutableSet[ModbusTransport]] = hass.data.setdefault(
        _TRANSPORTS, {}
    )
    return registry.setdefault(params.endpoint, weakref.WeakSet())


@callback
def async_get_entry_transport(
    hass: HomeAssistant,
    entry: ConfigEntry,
    host: str,
    port: int,
    device_id: int,
) -> ModbusTransport:
    """Return a transport on the shared link to ``host:port``, held by ``entry``.

    The transport is closed, then the hold released, when the entry unloads;
    Home Assistant closes the link behind the last holder. Raises
    :class:`GatewayEndpointInUseError` when the endpoint is already in use
    with other link settings.
    """
    params = ModbusTcpParams(host=host, port=port)
    try:
        unit = async_get_unit(hass, entry, params, device_id)
    except HomeAssistantError as exc:
        raise GatewayEndpointInUseError(str(exc)) from exc
    transport = ModbusTransport(unit, peers=_peers(hass, params))
    # Registered after the hold, so it runs first (unload callbacks run last
    # registered first).
    entry.async_on_unload(transport.close)
    return transport


@asynccontextmanager
async def async_temporary_transport(
    hass: HomeAssistant, host: str, port: int, device_id: int
) -> AsyncIterator[ModbusTransport]:
    """Hold a transport on the shared link to ``host:port`` for the context.

    For config flows, which have no entry to tie a hold to. A link already
    held by an entry is shared and stays up; one opened here is closed on
    exit. Raises :class:`GatewayEndpointInUseError` when the endpoint is
    already in use with other link settings.
    """
    params = ModbusTcpParams(host=host, port=port)
    hold = async_get_temporary_unit(hass, params, device_id)
    try:
        unit = await hold.__aenter__()
    except HomeAssistantError as exc:
        raise GatewayEndpointInUseError(str(exc)) from exc
    transport = ModbusTransport(unit, peers=_peers(hass, params))
    try:
        yield transport
    finally:
        await transport.close()
        try:
            await hold.__aexit__(None, None, None)
        except (ModbusError, OSError) as exc:
            # Closing behind the last holder; the link is dropped regardless.
            _LOGGER.debug("Error closing the temporary Modbus link: %s", exc)


def _describe(exc: BaseException) -> str:
    """Return the exception type, with its message when it has one."""
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


class ModbusTransport:
    """Modbus connection to one gateway device, over a shared link."""

    def __init__(
        self,
        unit: ModbusUnit,
        *,
        peers: MutableSet[ModbusTransport] | None = None,
        connect_attempts: int = DEFAULT_CONNECT_ATTEMPTS,
    ) -> None:
        """Initialize the transport on ``unit``; no I/O until a request.

        ``peers`` are the transports of this integration on the same endpoint,
        this one included once constructed (see the module docstring).
        """
        self._unit = unit
        self._connect_attempts = connect_attempts
        # Held for the whole of each operation, so a reconnect or a close
        # never drops the link under one in flight.
        self._lock = asyncio.Lock()
        self._epoch = 0
        # Epoch on which a request failed and left the link up: the link may
        # be up but unusable (a gateway that stopped answering), and only a
        # reconnection on that same epoch drops it.
        self._suspect_epoch: int | None = None
        # Set by close(), for good: nothing reaches the library afterwards.
        self._closed = False
        self._peers: MutableSet[ModbusTransport] = (
            peers if peers is not None else weakref.WeakSet()
        )
        self._peers.add(self)
        self._unsubscribe: Callable[[], None] | None = unit.on_connection_lost(
            self._advance_epoch
        )

    @property
    def connected(self) -> bool:
        """Return True if the shared link is up and the transport open."""
        return not self._closed and self._unit.connected

    @property
    def connection_epoch(self) -> int:
        """Return a number that changes whenever a new link may have been opened.

        Readings taken under different epochs may come from a gateway that
        rebooted in between. See the module docstring for what advances it.
        """
        return self._epoch

    def _advance_epoch(self) -> None:
        """Count a new link (also the ``on_connection_lost`` callback)."""
        self._epoch += 1

    def _link_went_down(self) -> None:
        """Advance the epoch of every transport of the integration on the endpoint."""
        for peer in list(self._peers):
            peer._advance_epoch()

    async def connect(self) -> bool:
        """Make sure the link is up, retrying with exponential backoff.

        A link already up, opened by this transport or another holder, is
        kept. Waits for the operation in flight, if any. Returns False once
        the transport is closed.
        """
        async with self._lock:
            return await self._connect()

    async def _connect(self) -> bool:
        """Bring the link up; the caller holds the lock.

        Requests connect lazily, so the link is opened by a probe read. The
        transport is checked before every attempt: a close requested during
        the backoff ends the retries, so the unload does not wait for them and
        no new link is opened.
        """
        for attempt in range(self._connect_attempts):
            if self._closed:
                _LOGGER.debug("Modbus transport closed, not reconnecting")
                return False
            if self._unit.connected:
                return True
            try:
                await self._send(
                    lambda: self._unit.read_holding_registers(PROBE_ADDRESS, 1)
                )
            except ModbusExceptionError:
                pass  # The gateway answered: the link is up.
            except GatewayCommunicationError as exc:
                _LOGGER.warning(
                    "Connection attempt %d/%d failed: %s",
                    attempt + 1,
                    self._connect_attempts,
                    exc,
                )
            if self._unit.connected:
                _LOGGER.debug("Connected to the Modbus gateway")
                return True

            if attempt < self._connect_attempts - 1:
                await asyncio.sleep(2**attempt)  # 1s, 2s, 4s

        _LOGGER.error(
            "Failed to establish Modbus connection after %d attempts",
            self._connect_attempts,
        )
        return False

    async def reconnect(self) -> bool:
        """Recover from a link failure, then make sure the link is up.

        The library drops a lost or desynchronized link by itself, and another
        holder may have opened a new one since: that link is kept, so one
        entry's failure does not cut the requests of the others. A link is
        dropped only when a request of this transport failed and left it up
        (a gateway that keeps the socket open but stopped answering), and no
        new link was counted since. Waits for the operation in flight, if any:
        it is never cut off. Returns False once the transport is closed.
        """
        async with self._lock:
            if self._closed:
                return False
            if self._unit.connected and self._suspect_epoch == self._epoch:
                await self._drop_link()
            return await self._connect()

    async def _drop_link(self) -> None:
        """Drop the shared link; the caller holds the lock."""
        _LOGGER.debug("Dropping the unresponsive Modbus link")
        self._suspect_epoch = None
        try:
            await self._unit.disconnect()
        except (ModbusError, OSError) as exc:
            # The library drops the link regardless.
            _LOGGER.debug("Error dropping the Modbus link: %s", exc)
        self._link_went_down()

    async def close(self) -> None:
        """Close the transport for good, once the operation in flight is over.

        Operations queued behind it fail instead of reopening the link. The
        shared link itself stays up for the other holders. Never raises.
        """
        if self._closed:
            return
        _LOGGER.debug("Closing the Modbus transport")
        self._closed = True
        async with self._lock:
            if self._unsubscribe is not None:
                self._unsubscribe()
                self._unsubscribe = None
            self._peers.discard(self)

    async def _send[T](self, call: Callable[[], Awaitable[T]]) -> T:
        """Send one request; the caller holds the lock.

        A Modbus exception response propagates as is, for the public methods
        to turn into ``None`` or ``False``. Every other library failure, and
        the socket's ``OSError`` (``TimeoutError`` included), becomes
        GatewayCommunicationError.
        """
        if not self._unit.connected:
            # The library opens a new link for this request.
            self._advance_epoch()
        try:
            result = await call()
        except ModbusExceptionError:
            self._suspect_epoch = None
            raise
        except (ModbusError, OSError) as exc:
            if self._unit.connected:
                self._suspect_epoch = self._epoch
            else:
                self._link_went_down()
            raise GatewayCommunicationError(_describe(exc)) from exc
        self._suspect_epoch = None
        return result

    async def _request[T](self, call: Callable[[], Awaitable[T]]) -> T:
        """Run one request under the lock, unless the transport is closed."""
        async with self._lock:
            if self._closed:
                raise GatewayCommunicationError("Modbus transport closed")
            return await self._send(call)

    async def read_holding_registers(
        self, address: int, count: int = 1
    ) -> list[int] | None:
        """Read holding registers (function code 03).

        Returns the registers, or None on a Modbus exception response.
        """
        try:
            return list(
                await self._request(
                    lambda: self._unit.read_holding_registers(address, count)
                )
            )
        except ModbusExceptionError as exc:
            _LOGGER.debug("Error reading holding register %d: %s", address, exc)
            return None

    async def read_input_registers(
        self, address: int, count: int = 1
    ) -> list[int] | None:
        """Read input registers (function code 04).

        Returns the registers, or None on a Modbus exception response.
        """
        try:
            return list(
                await self._request(
                    lambda: self._unit.read_input_registers(address, count)
                )
            )
        except ModbusExceptionError as exc:
            _LOGGER.warning(
                "Gateway refused input registers %d-%d: %s",
                address,
                address + count - 1,
                exc,
            )
            return None

    async def write_register(self, address: int, value: int) -> bool:
        """Write a single holding register (function code 06).

        Returns False on a Modbus exception response.
        """
        try:
            await self._request(lambda: self._unit.write_register(address, value))
        except ModbusExceptionError as exc:
            _LOGGER.warning("Gateway refused write to register %d: %s", address, exc)
            return False
        return True
