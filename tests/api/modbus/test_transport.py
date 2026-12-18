"""Tests for the Modbus transport on a shared Home Assistant link (#519, #419)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from modbus_connection import (
    ClientClosedError,
    GatewayTargetError,
    ModbusConnectionError,
    ModbusDesyncError,
    ModbusError,
    ModbusProtocolError,
    ModbusTimeoutError,
)
import pytest

from custom_components.hitachi_yutaki.api.base import GatewayCommunicationError
from custom_components.hitachi_yutaki.api.modbus.transport import (
    LinkPeers,
    ModbusTransport,
)

from .fake_unit import FakeUnit

MODULE = "custom_components.hitachi_yutaki.api.modbus.transport"


@pytest.fixture
def unit() -> FakeUnit:
    """Return a unit whose link is up."""
    return FakeUnit()


@pytest.fixture
def peers() -> LinkPeers:
    """Return what the transports on one endpoint share."""
    return LinkPeers()


@pytest.fixture
def transport(unit, peers) -> ModbusTransport:
    """Return a transport on the unit."""
    return ModbusTransport(unit, peers=peers)


@pytest.fixture
def short_timeout():
    """Bound each library call to 50 ms."""
    with patch(f"{MODULE}.REQUEST_TIMEOUT", 0.05):
        yield


async def _never_answers(**_kwargs):
    """Wait forever, as a request the device does not answer."""
    await asyncio.Event().wait()


async def _fail_leaving_the_link_up(transport: ModbusTransport) -> None:
    """Make one read of ``transport`` time out (the library's own timeout)."""
    unit = transport._unit
    unit.backend.read_holding_registers.side_effect = ModbusTimeoutError("timeout")
    with pytest.raises(GatewayCommunicationError):
        await transport.read_holding_registers(1000)
    unit.backend.read_holding_registers.side_effect = None
    unit.backend.read_holding_registers.return_value = [0]
    assert unit.connected is True


# --- Register operations and error mapping ---


async def test_register_operations_reach_the_unit(transport, unit):
    """Reads return the registers, an accepted write returns True."""
    unit.backend.read_holding_registers.return_value = [1, 2]
    unit.backend.read_input_registers.return_value = [3]
    unit.backend.write_register.return_value = None

    assert await transport.read_holding_registers(1000, 2) == [1, 2]
    assert await transport.read_input_registers(0, 1) == [3]
    assert await transport.write_register(1001, 4) is True

    unit.backend.read_holding_registers.assert_called_once_with(address=1000, count=2)
    unit.backend.write_register.assert_called_once_with(address=1001, value=4)


async def test_exception_responses_are_values_not_exceptions(
    transport, unit, peers, caplog
):
    """A Modbus exception response reads as None and writes as False."""
    for method in ("read_holding_registers", "read_input_registers", "write_register"):
        getattr(unit.backend, method).side_effect = GatewayTargetError()

    with caplog.at_level("DEBUG"):
        assert await transport.read_holding_registers(1000) is None
        assert await transport.read_input_registers(0, 3) is None
        assert await transport.write_register(1001, 1) is False

    levels = {r.message.split(" ")[0]: r.levelname for r in caplog.records}
    assert levels["Error"] == "DEBUG"  # holding read: routine
    assert levels["Gateway"] == "WARNING"
    # An exception response proves the link: it counts as an answer.
    assert peers.answers == 3


@pytest.mark.parametrize(
    "error",
    [
        ModbusConnectionError("lost"),
        ClientClosedError("closed"),
        ModbusTimeoutError("timed out"),
        ModbusDesyncError("desync"),
        ModbusProtocolError("bad frame"),
        ModbusError("other"),
        ConnectionResetError("reset by peer"),
        TimeoutError(),
        OSError("socket"),
    ],
)
async def test_no_library_or_socket_exception_leaves_the_transport(
    transport, unit, error
):
    """Every failure is translated, with the original kept as its cause."""
    unit.backend.read_holding_registers.side_effect = error
    with pytest.raises(GatewayCommunicationError) as excinfo:
        await transport.read_holding_registers(1000)
    assert excinfo.value.__cause__ is error
    assert type(error).__name__ in str(excinfo.value)


# --- Request timeout ---


async def test_a_request_is_bounded_by_the_transport_timeout(
    transport, unit, short_timeout
):
    """A mute device fails the request after REQUEST_TIMEOUT, not the library's 10 s."""
    unit.backend.read_holding_registers.side_effect = _never_answers

    async with asyncio.timeout(1):
        with pytest.raises(GatewayCommunicationError, match="TimeoutError"):
            await transport.read_holding_registers(1000)

    # Our own timeout is a timeout: the link stays up and becomes suspect.
    assert unit.connected is True
    unit.backend.read_holding_registers.side_effect = None
    unit.backend.read_input_registers.return_value = [0]
    assert await transport.reconnect() is True
    assert unit.disconnects == 1


async def test_connect_is_bounded_by_the_transport_timeout(
    transport, unit, short_timeout
):
    """A connect that hangs costs REQUEST_TIMEOUT per attempt."""
    unit.connected = False

    async def _hanging_connect(**_kwargs):
        unit.connected = False
        await asyncio.Event().wait()

    unit.backend.read_input_registers.side_effect = _hanging_connect
    with patch(f"{MODULE}.asyncio.sleep", new=AsyncMock()):
        async with asyncio.timeout(1):
            assert await transport.connect() is False
    assert unit.backend.read_input_registers.call_count == 3


# --- connect ---


async def test_connect_keeps_a_link_already_up(transport, unit):
    """A link opened by another holder is shared, not reopened."""
    assert await transport.connect() is True
    unit.backend.read_input_registers.assert_not_called()
    assert unit.disconnects == 0


async def test_connect_opens_a_dropped_link_with_a_probe(transport, unit):
    """Requests connect lazily: a probe read of the identity opens the link."""
    unit.connected = False
    unit.backend.read_input_registers.return_value = [0]

    assert await transport.connect() is True

    assert unit.connected is True
    unit.backend.read_input_registers.assert_called_once_with(address=0, count=1)


async def test_an_exception_response_to_the_probe_is_a_connection(transport, unit):
    """Any answer proves the link."""
    unit.connected = False
    unit.backend.read_input_registers.side_effect = GatewayTargetError()

    assert await transport.connect() is True


async def test_an_unanswered_probe_does_not_make_the_link_suspect(
    transport, unit, short_timeout
):
    """The socket is open: connected, and a later reconnect keeps the link."""
    unit.connected = False
    unit.backend.read_input_registers.side_effect = _never_answers

    assert await transport.connect() is True
    assert transport._suspect is None

    unit.backend.read_input_registers.side_effect = None
    assert await transport.reconnect() is True
    assert unit.disconnects == 0


async def test_connect_retries_with_backoff_then_gives_up(transport, unit):
    """Three failed attempts, 1 s then 2 s apart, report a failed connection."""
    unit.connected = False
    unit.connect_error = ModbusConnectionError("could not connect")

    with patch(f"{MODULE}.asyncio.sleep", new=AsyncMock()) as sleep:
        assert await transport.connect() is False

    assert [call.args[0] for call in sleep.await_args_list] == [1, 2]


async def test_connect_stops_on_a_connection_closed_for_good(transport, unit):
    """Home Assistant closes the shared connections when it stops: no retries."""
    unit.connected = False
    unit.connect_error = ClientClosedError("connection is closed")

    with patch(f"{MODULE}.asyncio.sleep", new=AsyncMock()) as sleep:
        assert await transport.connect() is False

    sleep.assert_not_awaited()


async def test_connect_succeeds_on_a_later_attempt(transport, unit):
    """A failed attempt is retried, not raised."""
    unit.connected = False
    unit.connect_error = ModbusConnectionError("could not connect")

    async def _gateway_back(_seconds: float) -> None:
        unit.connect_error = None

    unit.backend.read_input_registers.return_value = [0]
    with patch(f"{MODULE}.asyncio.sleep", new=AsyncMock(side_effect=_gateway_back)):
        assert await transport.connect() is True


# --- reconnect ---


async def test_reconnect_keeps_a_link_the_library_dropped_and_reopened(transport, unit):
    """A lost link is dropped by the library; the link up now is a new one.

    Dropping it again would cut the requests of the other entries on the
    gateway.
    """
    unit.backend.read_holding_registers.side_effect = ModbusConnectionError("lost")
    with pytest.raises(GatewayCommunicationError):
        await transport.read_holding_registers(1000)
    assert unit.connected is False
    unit.connected = True  # another holder's request reopened it

    assert await transport.reconnect() is True
    assert unit.disconnects == 0


async def test_reconnect_drops_a_link_left_up_by_a_failure(transport, unit):
    """A gateway that keeps the socket open but stopped answering is recycled."""
    await _fail_leaving_the_link_up(transport)
    unit.backend.read_input_registers.return_value = [0]

    assert await transport.reconnect() is True

    assert unit.disconnects == 1
    assert unit.connected is True  # reopened by the probe


async def test_reconnect_keeps_a_link_renewed_since_the_failure(transport, unit):
    """A link counted after the failure is not the unresponsive one."""
    await _fail_leaving_the_link_up(transport)
    unit.lose_connection()
    unit.connected = True  # another holder reopened it

    assert await transport.reconnect() is True
    assert unit.disconnects == 0


async def test_reconnect_after_a_successful_request_keeps_the_link(transport, unit):
    """A request that succeeded after the failure clears the suspicion."""
    await _fail_leaving_the_link_up(transport)
    assert await transport.read_holding_registers(1000) == [0]

    assert await transport.reconnect() is True
    assert unit.disconnects == 0


async def test_a_silent_unit_does_not_drop_the_link_of_the_others(unit, peers):
    """Behind a serial bridge, a unit switched off is not a dead link.

    Another transport on the endpoint got an answer since the timeout: the
    link works, so it is kept, and the healthy entry's epoch does not move.
    """
    silent = ModbusTransport(unit, peers=peers)
    healthy_unit = FakeUnit()
    healthy_unit.backend.read_holding_registers.return_value = [1]
    healthy = ModbusTransport(healthy_unit, peers=peers)
    await _fail_leaving_the_link_up(silent)
    assert await healthy.read_holding_registers(1000) == [1]
    epoch = healthy.connection_epoch

    assert await silent.reconnect() is True

    assert unit.disconnects == 0
    assert healthy.connection_epoch == epoch


async def test_reconnect_waits_for_the_requests_queued_on_the_link(unit, peers):
    """A request of another entry still queued may answer: it is waited for."""
    silent = ModbusTransport(unit, peers=peers)
    healthy_unit = FakeUnit()
    release = asyncio.Event()

    async def _queued(**_kwargs):
        await release.wait()
        return [1]

    healthy_unit.backend.read_holding_registers.side_effect = _queued
    healthy = ModbusTransport(healthy_unit, peers=peers)
    await _fail_leaving_the_link_up(silent)
    queued = asyncio.create_task(healthy.read_holding_registers(1000))
    await asyncio.sleep(0)
    reconnect = asyncio.create_task(silent.reconnect())
    await asyncio.sleep(0.01)
    release.set()

    assert await queued == [1]
    assert await reconnect is True
    assert unit.disconnects == 0


async def test_reconnect_drops_the_link_when_queued_requests_fail_too(
    unit, peers, short_timeout
):
    """Nothing answers on the link, the queued requests included: it is dropped."""
    silent = ModbusTransport(unit, peers=peers)
    other_unit = FakeUnit()

    async def _times_out(**_kwargs):
        await asyncio.sleep(0.01)
        raise ModbusTimeoutError("timeout")

    other_unit.backend.read_holding_registers.side_effect = _times_out
    other = ModbusTransport(other_unit, peers=peers)
    await _fail_leaving_the_link_up(silent)
    unit.backend.read_input_registers.return_value = [0]
    queued = asyncio.create_task(other.read_holding_registers(1000))
    await asyncio.sleep(0)

    assert await silent.reconnect() is True
    with pytest.raises(GatewayCommunicationError):
        await queued
    assert unit.disconnects == 1


async def test_a_recent_answer_to_an_idle_entry_keeps_the_link(unit, peers):
    """The healthy entry is idle when the silent unit fails: the link still works.

    Polls are not synchronized, so nothing answers while the silent unit's
    entry recovers; the healthy entry's answer a few seconds earlier is proof
    enough, and its epoch must not move.
    """
    healthy_unit = FakeUnit()
    healthy_unit.backend.read_holding_registers.return_value = [1]
    healthy = ModbusTransport(healthy_unit, peers=peers)
    silent = ModbusTransport(unit, peers=peers)
    with patch(f"{MODULE}._now", return_value=100.0):
        assert await healthy.read_holding_registers(1000) == [1]
    epoch = healthy.connection_epoch

    with patch(f"{MODULE}._now", return_value=110.0):
        await _fail_leaving_the_link_up(silent)
        assert await silent.reconnect() is True

    assert unit.disconnects == 0
    assert healthy.connection_epoch == epoch


async def test_an_old_answer_does_not_keep_a_dead_link(unit, peers):
    """Past ANSWER_WINDOW, the other entries' answers prove nothing: dropped."""
    other_unit = FakeUnit()
    other_unit.backend.read_holding_registers.return_value = [1]
    other = ModbusTransport(other_unit, peers=peers)
    silent = ModbusTransport(unit, peers=peers)
    with patch(f"{MODULE}._now", return_value=100.0):
        await other.read_holding_registers(1000)

    with patch(f"{MODULE}._now", return_value=131.0):
        await _fail_leaving_the_link_up(silent)
        unit.backend.read_input_registers.return_value = [0]
        assert await silent.reconnect() is True

    assert unit.disconnects == 1


async def test_own_answers_do_not_keep_the_link(transport, unit):
    """Only another entry's answer shows the link works for others."""
    unit.backend.read_holding_registers.return_value = [1]
    await transport.read_holding_registers(1000)
    await _fail_leaving_the_link_up(transport)
    unit.backend.read_input_registers.return_value = [0]

    assert await transport.reconnect() is True
    assert unit.disconnects == 1


async def test_requests_wait_for_the_endpoint_outside_their_timeout(
    peers, short_timeout
):
    """Entries polling together queue on the endpoint, not in the library.

    The library serves one request at a time; with eight entries, the wait
    behind the others exceeds REQUEST_TIMEOUT, yet only the request itself is
    bounded, so none times out.
    """
    library_queue = asyncio.Lock()

    async def _served_in_turn(**_kwargs):
        async with library_queue:
            await asyncio.sleep(0.02)
        return [1]

    transports = []
    for _ in range(8):
        entry_unit = FakeUnit()
        entry_unit.backend.read_holding_registers.side_effect = _served_in_turn
        transports.append(ModbusTransport(entry_unit, peers=peers))

    results = await asyncio.gather(
        *(transport.read_holding_registers(1000) for transport in transports)
    )

    assert results == [[1]] * 8


async def test_a_drop_never_cuts_another_entrys_request(unit, peers):
    """The link is dropped only once the request in flight on it is over."""
    events: list[str] = []
    release = asyncio.Event()
    other_unit = FakeUnit()

    async def _in_flight(**_kwargs):
        events.append("request sent")
        await release.wait()
        events.append("request failed")
        raise ModbusTimeoutError("timeout")

    other_unit.backend.read_holding_registers.side_effect = _in_flight
    other = ModbusTransport(other_unit, peers=peers)
    silent = ModbusTransport(unit, peers=peers)
    await _fail_leaving_the_link_up(silent)
    unit.backend.read_input_registers.return_value = [0]
    unit.backend.disconnect.side_effect = lambda: events.append("link dropped")
    request = asyncio.create_task(other.read_holding_registers(1000))
    await asyncio.sleep(0)
    reconnect = asyncio.create_task(silent.reconnect())
    await asyncio.sleep(0.01)
    release.set()

    with pytest.raises(GatewayCommunicationError):
        await request
    assert await reconnect is True
    assert events == ["request sent", "request failed", "link dropped"]


async def test_a_failing_disconnect_still_reconnects(transport, unit):
    """The library drops the link even when tearing it down fails."""
    await _fail_leaving_the_link_up(transport)
    unit.backend.disconnect.side_effect = ModbusConnectionError("teardown failed")
    unit.backend.read_input_registers.return_value = [0]

    assert await transport.reconnect() is True
    assert unit.disconnects == 1


# --- connection epoch (#476) ---


async def test_requests_on_one_link_keep_the_epoch(transport, unit):
    """Reads served by one link all belong to one epoch."""
    unit.backend.read_holding_registers.return_value = [0]
    epoch = transport.connection_epoch

    await transport.read_holding_registers(1000)
    await transport.read_holding_registers(1001)

    assert transport.connection_epoch == epoch


async def test_a_lost_link_advances_the_epoch(transport, unit):
    """The library reports a lost link to every holder."""
    epoch = transport.connection_epoch
    unit.lose_connection()
    assert transport.connection_epoch > epoch


async def test_a_request_opening_a_link_advances_every_peer(transport, unit, peers):
    """A request on a dropped link opens a new one, even unreported."""
    other = ModbusTransport(FakeUnit(), peers=peers)
    unit.backend.read_holding_registers.return_value = [0]
    unit.connected = False  # dropped without a callback
    epochs = (transport.connection_epoch, other.connection_epoch)

    await transport.read_holding_registers(1000)

    assert transport.connection_epoch > epochs[0]
    assert other.connection_epoch > epochs[1]
    assert unit.links_opened == 1


async def test_own_reconnect_advances_the_epoch(transport, unit):
    """Dropping an unresponsive link and opening another is a new epoch."""
    await _fail_leaving_the_link_up(transport)
    unit.backend.read_input_registers.return_value = [0]
    epoch = transport.connection_epoch

    assert await transport.reconnect() is True

    assert transport.connection_epoch > epoch


async def test_own_disconnect_advances_every_peer_on_the_endpoint(unit, peers):
    """The library does not report a holder's disconnect to the others.

    Every transport of the integration on the endpoint advances, so the other
    entries check their unit before publishing readings from the new link.
    """
    first = ModbusTransport(unit, peers=peers)
    second = ModbusTransport(FakeUnit(), peers=peers)
    unrelated = ModbusTransport(FakeUnit(), peers=LinkPeers())
    await _fail_leaving_the_link_up(first)
    unit.backend.read_input_registers.return_value = [0]
    epochs = (second.connection_epoch, unrelated.connection_epoch)

    assert await first.reconnect() is True

    assert second.connection_epoch > epochs[0]
    assert unrelated.connection_epoch == epochs[1]


async def test_a_desync_advances_every_peer(unit, peers):
    """A link the library dropped on our request (desync) is new for everyone."""
    first = ModbusTransport(unit, peers=peers)
    second = ModbusTransport(FakeUnit(), peers=peers)
    unit.backend.read_holding_registers.side_effect = ModbusDesyncError("desync")
    epoch = second.connection_epoch

    with pytest.raises(GatewayCommunicationError):
        await first.read_holding_registers(1000)

    assert unit.connected is False
    assert second.connection_epoch > epoch


async def test_a_desync_advances_every_peer_even_once_the_link_is_back(unit, peers):
    """Another holder may reopen the link while the library tears the old one down.

    The failed request then finds the link up: it must still count a new link
    for everyone, not take it for an unresponsive one.
    """
    first = ModbusTransport(unit, peers=peers)
    second = ModbusTransport(FakeUnit(), peers=peers)
    epoch = second.connection_epoch
    # The request fails on a desync while the link reads as up afterwards.
    with (
        patch.object(
            FakeUnit, "_call", new=AsyncMock(side_effect=ModbusDesyncError("desync"))
        ),
        pytest.raises(GatewayCommunicationError),
    ):
        await first.read_holding_registers(1000)

    assert unit.connected is True
    assert second.connection_epoch > epoch
    assert first._suspect is None


async def test_closed_transport_leaves_the_peers(unit, peers):
    """A closed transport is no longer advanced, nor subscribed."""
    first = ModbusTransport(unit, peers=peers)
    await first.close()
    assert first not in peers.transports
    assert unit.subscribers == 0


# --- close ---


async def test_close_is_final_and_does_not_reach_the_unit(transport, unit):
    """After close, operations fail without reaching the library.

    The shared link stays up for the other holders.
    """
    await transport.close()

    assert transport.connected is False
    assert unit.connected is True
    with pytest.raises(GatewayCommunicationError, match="closed"):
        await transport.read_holding_registers(1000)
    with pytest.raises(GatewayCommunicationError, match="closed"):
        await transport.read_input_registers(0, 3)
    with pytest.raises(GatewayCommunicationError, match="closed"):
        await transport.write_register(1001, 1)
    unit.connected = False
    assert await transport.connect() is False
    assert await transport.reconnect() is False

    unit.backend.read_holding_registers.assert_not_called()
    unit.backend.read_input_registers.assert_not_called()
    unit.backend.write_register.assert_not_called()
    assert unit.disconnects == 0
    assert unit.links_opened == 0


async def test_close_twice_is_harmless(transport, unit):
    """close() is idempotent and never raises."""
    await transport.close()
    await transport.close()
    assert unit.subscribers == 0


async def test_operation_queued_behind_close_does_not_run(transport, unit):
    """A read waiting for the lock when close is called fails instead of reopening."""
    release = asyncio.Event()

    async def _slow_read(**_kwargs):
        await release.wait()
        return [1]

    unit.backend.read_holding_registers.side_effect = _slow_read
    in_flight = asyncio.create_task(transport.read_holding_registers(1000))
    await asyncio.sleep(0)
    queued = asyncio.create_task(transport.read_holding_registers(1001))
    closing = asyncio.create_task(transport.close())
    await asyncio.sleep(0)
    release.set()

    assert await in_flight == [1]  # the operation in flight is never cut off
    await closing
    with pytest.raises(GatewayCommunicationError, match="closed"):
        await queued
    assert unit.backend.read_holding_registers.call_count == 1


async def test_close_during_the_connect_backoff_ends_the_retries(transport, unit):
    """A close requested while a connect waits between attempts stops it there."""
    unit.connected = False
    unit.connect_error = ModbusConnectionError("could not connect")

    async def _close_while_waiting(_seconds: float) -> None:
        transport._closed = True  # close() itself waits for the lock

    with patch(
        f"{MODULE}.asyncio.sleep", new=AsyncMock(side_effect=_close_while_waiting)
    ) as sleep:
        assert await transport.connect() is False

    assert sleep.await_count == 1


# --- one operation at a time ---


async def test_operations_run_one_at_a_time(transport, unit):
    """A reconnection waits for the write in flight, never dropping the link under it."""
    events: list[str] = []
    release = asyncio.Event()
    running = 0
    overlap = False

    async def _write(**_kwargs):
        nonlocal running, overlap
        running += 1
        overlap = overlap or running > 1
        events.append("write sent")
        await release.wait()
        events.append("write timed out")
        running -= 1
        raise ModbusTimeoutError("no acknowledgement")

    async def _read(**_kwargs):
        nonlocal running, overlap
        running += 1
        overlap = overlap or running > 1
        running -= 1
        events.append("read")
        return [0]

    unit.backend.write_register.side_effect = _write
    unit.backend.read_holding_registers.side_effect = _read
    unit.backend.read_input_registers.side_effect = _read
    unit.backend.disconnect.side_effect = lambda: events.append("disconnect")

    write = asyncio.create_task(transport.write_register(1001, 1))
    await asyncio.sleep(0)
    reconnect = asyncio.create_task(transport.reconnect())
    read = asyncio.create_task(transport.read_holding_registers(1000))
    await asyncio.sleep(0.01)
    assert events == ["write sent"]
    release.set()

    with pytest.raises(GatewayCommunicationError):
        await write
    assert await reconnect is True
    assert await read == [0]
    assert events[:3] == ["write sent", "write timed out", "disconnect"]
    assert not overlap


def test_unit_is_subscribed_for_lost_links() -> None:
    """The transport listens to the library's connection-lost reports."""
    unit = MagicMock()
    ModbusTransport(unit)
    unit.on_connection_lost.assert_called_once()
