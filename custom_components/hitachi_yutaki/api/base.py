"""Base classes for Hitachi API."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import Any

from custom_components.hitachi_yutaki.const import CIRCUIT_IDS, CIRCUIT_MODES


class GatewayCommunicationError(Exception):
    """The gateway could not be reached, or refused a request.

    The only error an API client lets out of a read, a write or a close. Each
    transport translates its own protocol and socket exceptions into it, so
    callers never depend on a protocol library.
    """


class GatewayEndpointInUseError(GatewayCommunicationError):
    """The gateway endpoint is already in use with incompatible link settings.

    Raised when a client is built: Home Assistant shares one connection per
    gateway endpoint, and another integration already holds that endpoint over
    a link that cannot also serve this one.
    """


class ReadResult(Enum):
    """Result of a read_values operation.

    Callers MUST check this return value before reading individual register
    values via read_value(). Contract:

    - SUCCESS: requested keys were read and _data is populated. read_value()
      will return the actual register values (or None if a specific register
      failed/was filtered as a sentinel). read_values() never writes: values
      a reboot took from the hardware are only queued, and written back by
      restore_lost_values().
    - GATEWAY_NOT_READY: the gateway reported an unhealthy system_state
      (initializing or desynchronized from the heat pump). read_values()
      short-circuited BEFORE reading any of the requested keys, so _data is
      NOT populated and read_value() will return None for all of them.
      Callers must surface a user-facing error and not attempt to use the
      values.
    """

    SUCCESS = "success"
    GATEWAY_NOT_READY = "gateway_not_ready"


class UnitBindingStatus(StrEnum):
    """Outcome of binding a client to the heat pump unit of its config entry."""

    # The unit is located; persist ``UnitBinding.updates`` in the entry.
    BOUND = "bound"
    # The unit could not be checked; carry on with the stored configuration.
    UNVERIFIED = "unverified"
    # The gateway is still enumerating its units; retry setup later.
    SETTLING = "settling"
    # The unit is absent from the gateway; retry setup later and tell the user.
    MISSING = "missing"


@dataclass(frozen=True)
class UnitBinding:
    """Result of ``HitachiApiClient.async_bind_unit``.

    Attributes:
        status: See ``UnitBindingStatus``.
        updates: Config entry data to persist when the unit is bound.
        placeholders: Gateway-specific description of the unit, for the
            repair issues raised when it is missing or already bound.

    """

    status: UnitBindingStatus
    updates: dict[str, Any] = field(default_factory=dict)
    placeholders: dict[str, str] = field(default_factory=dict)


class HitachiApiClient(ABC):
    """Abstract class for a Hitachi API client."""

    @property
    @abstractmethod
    def base_keys(self) -> list[str]:
        """Return the keys needed for a normal data refresh."""

    @property
    @abstractmethod
    def gateway_keys(self) -> list[str]:
        """Return the keys needed to validate the gateway."""

    @abstractmethod
    def supports_key(self, key: str) -> bool:
        """Return whether the gateway exposes this data key."""

    @abstractmethod
    def can_write(self, key: str) -> bool:
        """Return whether the gateway accepts writes for this key."""

    @property
    @abstractmethod
    def supported_unit_modes(self) -> tuple[str, ...]:
        """Return writable global modes, among cool, heat and auto."""

    @abstractmethod
    async def connect(self) -> bool:
        """Connect to the API."""

    @abstractmethod
    async def close(self) -> bool:
        """Close the connection to the API, best effort.

        Must not raise. Returns False when the connection could not be closed
        cleanly.
        """

    @property
    @abstractmethod
    def connected(self) -> bool:
        """Return True if the client is connected to the API."""

    @property
    @abstractmethod
    def capabilities(self) -> dict:
        """Return the capabilities of the gateway."""

    @abstractmethod
    async def get_model_key(self) -> str:
        """Return the model of the heat pump."""

    @abstractmethod
    async def async_get_unique_id(self) -> str | None:
        """Get a unique hardware identifier for this gateway.

        Reads hardware-specific registers to build a stable identifier
        that persists across reboots and IP changes.

        Returns:
            A string identifier (e.g., "3846-103-56") or None if unavailable.

        Note:
            Connection must be established before calling this method.

        """

    async def async_bind_unit(self, entry_data: Mapping[str, Any]) -> UnitBinding:
        """Locate the heat pump unit of a config entry on the gateway.

        Called at every setup, before the first refresh. A gateway hosting
        several units may move a unit to another address between two setups;
        an implementation then rebinds the client to the unit's current
        address and returns what to persist. Single-unit gateways have
        nothing to locate.
        """
        return UnitBinding(UnitBindingStatus.BOUND)

    async def async_verify_unit(self) -> bool | None:
        """Return whether the client still reads the unit it was bound to.

        Called periodically by the coordinator, and by a client before it
        retries a write on a new connection. False means another unit now
        sits at the client's address and the entry must be set up again; None
        means the check could not be made. Always True on single-unit gateways.
        """
        return True

    @property
    def connection_epoch(self) -> int:
        """Return a number that changes whenever the connection is replaced.

        Covers every new connection, including the ones a read or a write opens
        on its own to recover from a link failure. The coordinator binds the
        ``async_verify_unit`` proof to it: readings taken on a connection the
        unit was not proven on are checked before they are published. A client
        without such a notion keeps the default constant.
        """
        return 0

    @abstractmethod
    async def read_value(self, key: str) -> Any:
        """Read a value from the API."""

    @abstractmethod
    async def write_value(self, key: str, value: Any) -> bool:
        """Write a value to the API; the provider encodes it for the gateway."""

    @abstractmethod
    async def read_values(self, keys_to_read: list[str]) -> ReadResult:
        """Fetch data from the heat pump for the given keys.

        Callers MUST inspect the returned ReadResult. See ReadResult for the
        full contract. On GATEWAY_NOT_READY, none of the requested keys were
        read; callers must not consume read_value() output and should surface
        an appropriate error to the user.
        """

    @property
    @abstractmethod
    def has_dhw(self) -> bool:
        """Return True if DHW is configured."""

    @abstractmethod
    def has_circuit(self, circuit_id: CIRCUIT_IDS, mode: CIRCUIT_MODES) -> bool:
        """Return True if circuit is configured."""

    @abstractmethod
    def has_room_thermostat(self, circuit_id: CIRCUIT_IDS) -> bool:
        """Return True if the unit reports a Hitachi room thermostat on the circuit.

        ``system_config`` bits 6/7. A third-party thermostat wired to the
        unit's demand input is not reported.
        """

    @property
    @abstractmethod
    def has_pool(self) -> bool:
        """Return True if pool heating is configured."""

    @abstractmethod
    def decode_config(self, data: dict[str, Any]) -> dict[str, Any]:
        """Decode raw config data into a dictionary of boolean flags."""

    @property
    @abstractmethod
    def is_defrosting(self) -> bool:
        """Return True if the unit is in defrost mode."""

    @property
    @abstractmethod
    def is_solar_active(self) -> bool:
        """Return True if solar system is active."""

    @property
    @abstractmethod
    def is_pump1_running(self) -> bool:
        """Return True if pump 1 is running."""

    @property
    @abstractmethod
    def is_pump2_running(self) -> bool:
        """Return True if pump 2 is running."""

    @property
    @abstractmethod
    def is_pump3_running(self) -> bool:
        """Return True if pump 3 is running."""

    @property
    @abstractmethod
    def is_compressor_running(self) -> bool:
        """Return True if compressor is running."""

    @property
    @abstractmethod
    def is_boiler_active(self) -> bool:
        """Return True if backup boiler is active."""

    @property
    @abstractmethod
    def is_dhw_heater_active(self) -> bool:
        """Return True if DHW electric heater is active."""

    @property
    @abstractmethod
    def is_space_heater_active(self) -> bool:
        """Return True if space heating electric heater is active."""

    @property
    @abstractmethod
    def is_smart_function_active(self) -> bool:
        """Return True if smart grid function is active."""

    @property
    @abstractmethod
    def is_primary_compressor_running(self) -> bool:
        """Return True if primary compressor is running."""

    @property
    @abstractmethod
    def is_secondary_compressor_running(self) -> bool:
        """Return True if secondary compressor is running."""

    @property
    @abstractmethod
    def is_antilegionella_active(self) -> bool:
        """Return True if anti-legionella cycle is running."""

    # Unit control - Getters
    @abstractmethod
    def get_unit_power(self) -> bool | None:
        """Get the main unit power state."""

    @abstractmethod
    def get_unit_mode(self):
        """Get the current unit mode (returns HVACMode: COOL/HEAT/AUTO)."""

    @abstractmethod
    def get_operation_state(self) -> str | None:
        """Get the decoded unit operation state (e.g. heat_thermo_on)."""

    @property
    def outdoor_link_lost(self) -> bool:
        """Return whether the unit reports it cannot reach its outdoor unit."""
        return False

    @abstractmethod
    def get_eco_mode(self) -> bool | None:
        """Get the global ECO mode state (True=ECO, False=Comfort, None=unavailable)."""

    @abstractmethod
    def get_eco_offset(self) -> int | None:
        """Get the global ECO offset value, shared by all circuits."""

    # Unit control - Setters
    @abstractmethod
    async def set_unit_power(self, enabled: bool) -> bool:
        """Enable/disable the main heat pump unit."""

    @abstractmethod
    async def set_eco_mode(self, enabled: bool) -> bool:
        """Enable (ECO) or disable (Comfort) the global ECO mode."""

    @abstractmethod
    async def set_eco_offset(self, offset: int) -> bool:
        """Write the global ECO offset (valid range 1~10)."""

    @abstractmethod
    async def set_unit_mode(self, mode) -> bool:
        """Set the unit operation mode (HVACMode: COOL/HEAT/AUTO)."""

    # Circuit control - Getters
    @abstractmethod
    def get_circuit_power(self, circuit_id: CIRCUIT_IDS) -> bool | None:
        """Get circuit power state."""

    @abstractmethod
    def get_circuit_current_temperature(self, circuit_id: CIRCUIT_IDS) -> float | None:
        """Get current temperature for a circuit (in °C)."""

    @abstractmethod
    def get_circuit_target_temperature(self, circuit_id: CIRCUIT_IDS) -> float | None:
        """Get target temperature for a circuit (in °C)."""

    @abstractmethod
    def get_circuit_eco_mode(self, circuit_id: CIRCUIT_IDS) -> bool | None:
        """Get ECO mode state for a circuit (True=ECO, False=COMFORT)."""

    @abstractmethod
    def get_circuit_thermostat(self, circuit_id: CIRCUIT_IDS) -> bool | None:
        """Get Modbus thermostat state for a circuit."""

    def _external_room_sensor_flag_key(self, circuit_id: CIRCUIT_IDS) -> str:
        """Return the thermostat flag key governing the circuit.

        Before Line-up 2016 the flag is a single global register modelled on
        circuit 1 (#318), so a circuit without its own key follows circuit 1.
        """
        key = f"circuit{circuit_id}_thermostat"
        return key if self.supports_key(key) else "circuit1_thermostat"

    def external_room_sensor_state(self, circuit_id: CIRCUIT_IDS) -> bool | None:
        """Return the circuit's "Thermostat Available" flag, None if unread."""
        key = self._external_room_sensor_flag_key(circuit_id)
        return self.get_circuit_thermostat(int(key[7]))

    def external_room_sensor_enabled(self, circuit_id: CIRCUIT_IDS) -> bool:
        """Whether the heat pump takes the circuit's room temperature from HA.

        An unread flag counts as off.
        """
        return bool(self.external_room_sensor_state(circuit_id))

    def _external_room_sensor_circuits(self, circuit_id: CIRCUIT_IDS) -> list[int]:
        """Return the circuits whose room value the flag of ``circuit_id`` governs."""
        if self.supports_key("circuit2_thermostat"):
            return [circuit_id]
        return [
            cid
            for cid in (1, 2)
            if self.can_write(f"circuit{cid}_current_temp")
            and (self.has_circuit(cid, "heating") or self.has_circuit(cid, "cooling"))
        ]

    async def set_external_room_sensor(
        self, circuit_id: CIRCUIT_IDS, enabled: bool
    ) -> bool:
        """Write the circuit's "Thermostat Available" flag, seeding the room value first.

        Enabling makes the unit regulate on the room register at once,
        whatever it holds (last value written, or an unknown factory value).
        The room register is therefore seeded with the circuit's setpoint
        before the flag is raised: room equals setpoint, so the unit sits in a
        neutral thermo-off until Home Assistant writes the real temperature.
        Failing to heat is the safe side of that bet; heating blind is not,
        so an unknown setpoint or a failed seed leaves the flag down. A flag
        already up is left alone, so re-enabling never overwrites a room
        value an automation is feeding. Before Line-up 2016 the flag is
        global, so every configured circuit the map can feed is seeded.
        """
        if enabled and not self.external_room_sensor_enabled(circuit_id):
            for seeded in self._external_room_sensor_circuits(circuit_id):
                setpoint = self.get_circuit_target_temperature(seeded)
                if setpoint is None:
                    return False
                if not await self.set_circuit_room_temperature(seeded, setpoint):
                    return False
        return await self.set_circuit_thermostat(circuit_id, enabled)

    def kept_values(self) -> dict[str, Any]:
        """Return the values the gateway writes back after a hardware reboot.

        Some gateways forget written values on reboot (#511); their provider
        keeps a reference per value and writes it back. The caller persists
        these references so they survive a Home Assistant restart.
        """
        return {}

    def restore_kept_values(self, values: Mapping[str, Any]) -> None:
        """Load references persisted by ``kept_values``, before the first poll."""

    async def restore_lost_values(self) -> None:
        """Write back what the last successful read found lost after a reboot."""

    def listen_kept_values(self, listener: Callable[[], None]) -> None:
        """Call ``listener`` whenever a reference changes, to persist it."""

    def listen_restore_settled(self, listener: Callable[[], None]) -> None:
        """Call ``listener`` when a write from Home Assistant settles a failed restore.

        Lets the caller clear its report of ``restore_failed`` at once instead
        of on the next read.
        """

    def retry_restores(self) -> None:
        """Give the values that could not be written back a fresh set of attempts."""

    @property
    def restore_failed(self) -> bool:
        """Return True while a value lost in a reboot could not be written back."""
        return False

    @abstractmethod
    def get_circuit_otc_method_heating(self, circuit_id: CIRCUIT_IDS) -> int | None:
        """Get OTC calculation method for heating."""

    @abstractmethod
    def get_circuit_otc_method_cooling(self, circuit_id: CIRCUIT_IDS) -> int | None:
        """Get OTC calculation method for cooling."""

    @abstractmethod
    def get_circuit_max_flow_temp_heating(
        self, circuit_id: CIRCUIT_IDS
    ) -> float | None:
        """Get maximum heating water temperature for OTC (in °C)."""

    @abstractmethod
    def get_circuit_max_flow_temp_cooling(
        self, circuit_id: CIRCUIT_IDS
    ) -> float | None:
        """Get maximum cooling water temperature for OTC (in °C)."""

    @abstractmethod
    def get_circuit_heat_eco_offset(self, circuit_id: CIRCUIT_IDS) -> int | None:
        """Get temperature offset for ECO heating mode (in °C)."""

    @abstractmethod
    def get_circuit_cool_eco_offset(self, circuit_id: CIRCUIT_IDS) -> int | None:
        """Get temperature offset for ECO cooling mode (in °C)."""

    # Circuit control - Setters
    @abstractmethod
    async def set_circuit_power(self, circuit_id: CIRCUIT_IDS, enabled: bool) -> bool:
        """Enable/disable a heating/cooling circuit."""

    @abstractmethod
    async def set_circuit_target_temperature(
        self, circuit_id: CIRCUIT_IDS, temperature: float
    ) -> bool:
        """Set target temperature for a circuit (in °C)."""

    @abstractmethod
    async def set_circuit_room_temperature(
        self, circuit_id: CIRCUIT_IDS, temperature: float
    ) -> bool:
        """Set the measured room temperature for a circuit (in °C).

        Used when Modbus thermostat mode is enabled to push the ambient
        temperature reading to the heat pump via the BMS interface.
        """

    @abstractmethod
    async def set_circuit_eco_mode(
        self, circuit_id: CIRCUIT_IDS, enabled: bool
    ) -> bool:
        """Enable/disable ECO mode for a circuit."""

    @abstractmethod
    async def set_circuit_thermostat(
        self, circuit_id: CIRCUIT_IDS, enabled: bool
    ) -> bool:
        """Enable/disable Modbus thermostat for a circuit."""

    @abstractmethod
    async def set_circuit_otc_method_heating(
        self, circuit_id: CIRCUIT_IDS, method: int
    ) -> bool:
        """Set OTC calculation method for heating (0=disabled, 1=points, 2=gradient, 3=fix)."""

    @abstractmethod
    async def set_circuit_otc_method_cooling(
        self, circuit_id: CIRCUIT_IDS, method: int
    ) -> bool:
        """Set OTC calculation method for cooling (0=disabled, 1=points, 2=fix)."""

    @abstractmethod
    async def set_circuit_max_flow_temp_heating(
        self, circuit_id: CIRCUIT_IDS, temperature: float
    ) -> bool:
        """Set maximum heating water temperature for OTC (in °C)."""

    @abstractmethod
    async def set_circuit_max_flow_temp_cooling(
        self, circuit_id: CIRCUIT_IDS, temperature: float
    ) -> bool:
        """Set maximum cooling water temperature for OTC (in °C)."""

    @abstractmethod
    async def set_circuit_heat_eco_offset(
        self, circuit_id: CIRCUIT_IDS, offset: int
    ) -> bool:
        """Set temperature offset for ECO heating mode (in °C)."""

    @abstractmethod
    async def set_circuit_cool_eco_offset(
        self, circuit_id: CIRCUIT_IDS, offset: int
    ) -> bool:
        """Set temperature offset for ECO cooling mode (in °C)."""

    # DHW control - Getters
    @abstractmethod
    def get_dhw_power(self) -> bool | None:
        """Get DHW power state."""

    @abstractmethod
    def get_dhw_current_temperature(self) -> float | None:
        """Get current DHW temperature (in °C)."""

    @abstractmethod
    def get_dhw_target_temperature(self) -> float | None:
        """Get DHW target temperature (in °C)."""

    @abstractmethod
    def get_dhw_high_demand(self) -> bool | None:
        """Get DHW high demand mode state."""

    @abstractmethod
    def get_dhw_boost(self) -> bool | None:
        """Get DHW boost mode state."""

    @abstractmethod
    def get_dhw_antilegionella_temperature(self) -> float | None:
        """Get anti-legionella target temperature (in °C)."""

    # DHW control - Setters
    @abstractmethod
    async def set_dhw_power(self, enabled: bool) -> bool:
        """Enable/disable domestic hot water production."""

    @abstractmethod
    async def set_dhw_target_temperature(self, temperature: float) -> bool:
        """Set DHW target temperature (in °C)."""

    @abstractmethod
    async def set_dhw_high_demand(self, enabled: bool) -> bool:
        """Enable/disable DHW high demand mode."""

    @abstractmethod
    async def set_dhw_boost(self, enabled: bool) -> bool:
        """Enable/disable DHW boost mode."""

    @abstractmethod
    async def start_dhw_antilegionella(self) -> bool:
        """Start anti-legionella treatment cycle."""

    @abstractmethod
    async def set_dhw_antilegionella_temperature(self, temperature: float) -> bool:
        """Set anti-legionella target temperature (in °C)."""

    # Pool control - Getters
    @abstractmethod
    def get_pool_power(self) -> bool | None:
        """Get pool heating power state."""

    @abstractmethod
    def get_pool_current_temperature(self) -> float | None:
        """Get current pool temperature (in °C)."""

    @abstractmethod
    def get_pool_target_temperature(self) -> float | None:
        """Get pool target temperature (in °C)."""

    # Pool control - Setters
    @abstractmethod
    async def set_pool_power(self, enabled: bool) -> bool:
        """Enable/disable pool heating."""

    @abstractmethod
    async def set_pool_target_temperature(self, temperature: float) -> bool:
        """Set pool target temperature (in °C)."""
