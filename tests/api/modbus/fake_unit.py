"""A ``ModbusUnit`` test double for the transport and the clients above it.

The unit forwards every request to ``backend``, a ``MagicMock`` called with
keyword arguments (``address``, ``count``, ``value``). A backend method returns
either the registers (a list), or a result object with ``isError()`` and
``registers`` as the tests written against pymodbus responses do: an error
result becomes a Modbus exception response. Raising from the backend raises
from the unit. A ``ModbusConnectionError`` drops the link and fires the
``on_connection_lost`` callbacks, as the library does when the socket is lost;
a ``ModbusDesyncError`` drops it without them, as the library does on a
desynchronized reply; any other failure leaves the link up.

Like the shared connection, the unit connects lazily: a request on a dropped
link opens a new one, unless ``connect_error`` is set.
"""

from __future__ import annotations

from collections.abc import Callable
import inspect
from typing import Any
from unittest.mock import MagicMock

from modbus_connection import (
    IllegalDataAddressError,
    ModbusConnectionError,
    ModbusDesyncError,
)


def _check(result: Any) -> Any:
    """Raise the exception response a pymodbus-style error result stands for."""
    if result is None or isinstance(result, list):
        return result
    if result.isError():
        raise IllegalDataAddressError
    return result


class FakeUnit:
    """In-memory ``ModbusUnit`` driven by a mock backend."""

    def __init__(self, backend: MagicMock | None = None) -> None:
        """Start with the link up."""
        self.backend = backend if backend is not None else MagicMock()
        self.connected = True
        self.connect_error: BaseException | None = None
        self.links_opened = 0
        self.disconnects = 0
        self._callbacks: list[Callable[[], None]] = []

    def on_connection_lost(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register ``callback``; the returned callable removes it."""
        self._callbacks.append(callback)

        def unsubscribe() -> None:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

        return unsubscribe

    @property
    def subscribers(self) -> int:
        """Return how many connection-lost callbacks are registered."""
        return len(self._callbacks)

    def lose_connection(self) -> None:
        """Drop the link as the library does when the socket is lost."""
        self.connected = False
        for callback in list(self._callbacks):
            callback()

    async def disconnect(self) -> None:
        """Drop the link as its owner; callbacks do not fire."""
        self.disconnects += 1
        self.connected = False
        self.backend.disconnect()

    async def _call(self, name: str, **kwargs: Any) -> Any:
        if not self.connected:
            if self.connect_error is not None:
                raise self.connect_error
            self.connected = True
            self.links_opened += 1
        try:
            result = getattr(self.backend, name)(**kwargs)
            if inspect.isawaitable(result):
                result = await result
        except ModbusConnectionError:
            if self.connected:
                self.lose_connection()
            raise
        except ModbusDesyncError:
            # The library drops a desynchronized link as its owner: callbacks
            # do not fire.
            self.connected = False
            raise
        return _check(result)

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        """Read holding registers."""
        result = await self._call(
            "read_holding_registers", address=address, count=count
        )
        return result if isinstance(result, list) else list(result.registers or [])

    async def read_input_registers(self, address: int, count: int) -> list[int]:
        """Read input registers."""
        result = await self._call("read_input_registers", address=address, count=count)
        return result if isinstance(result, list) else list(result.registers or [])

    async def write_register(self, address: int, value: int) -> None:
        """Write one holding register."""
        await self._call("write_register", address=address, value=value)
