"""Helpers to rebuild domain storages from Home Assistant Recorder history."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from datetime import datetime, timedelta
import logging

from homeassistant.components.recorder import get_instance, history
from homeassistant.const import UnitOfPower
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import PowerConverter

from ...domain.models.cop import COPInput, PowerMeasurement
from ...domain.models.electrical import ElectricalPowerInput
from ...domain.services.cop import build_cop_measurement, calculate_cop_electrical_power
from ...domain.services.defrost_guard import DefrostGuard
from ...domain.services.electrical import calculate_electrical_power
from ..calculators.thermal import thermal_power_calculator_wrapper
from ..providers.operation_mode import resolve_operation_mode

_LOGGER = logging.getLogger(__name__)

# Home Assistant stamps each entity's state when that entity writes it, so the
# readings of one gateway poll land a few microseconds to milliseconds apart in
# Recorder. Events closer than this belong to the same poll. Kept below the
# shortest scan interval (1 s) so two polls are never merged.
_POLL_WINDOW = timedelta(seconds=0.5)
_HEATER_KEYS = {"is_dhw_heater_active", "is_space_heater_active"}

ThermalCalculator = Callable[[float, float, float], float]
ElectricalCalculator = Callable[[float], float]


async def async_replay_cop_history(
    hass: HomeAssistant,
    *,
    entity_ids: dict[str, str],
    thermal_calculator: ThermalCalculator = thermal_power_calculator_wrapper,
    electrical_calculator: ElectricalCalculator | None = None,
    window: timedelta,
    measurement_interval: int,
    max_measurements: int,
    accepted_operation_states: set[str] | None = None,
    is_three_phase: bool = False,
    measurement_builder: Callable[[COPInput, datetime], PowerMeasurement | None]
    | None = None,
) -> list[PowerMeasurement]:
    """Reconstruct power measurements from Recorder sensor history.

    Electrical power is rebuilt per replayed point from that point's *historical*
    data (issue #316): when a whole-unit power meter is configured its value is
    looked up under the ``power_entity`` / ``measured_power`` key for the matching
    timestamp; otherwise an I×U estimate is computed from the historical current
    (and historical voltage when available). The live ``electrical_calculator`` is
    intentionally NOT used here — reusing it would stamp the single instantaneous
    live power reading onto every replayed point.

    ``electrical_calculator`` is accepted for backward compatibility but ignored.
    """
    if electrical_calculator is not None:
        _LOGGER.debug(
            "async_replay_cop_history ignores the live electrical_calculator; "
            "electrical power is reconstructed per-point from history (#316)"
        )
    required_keys = {
        "water_inlet_temp",
        "water_outlet_temp",
        "water_flow",
        "compressor_current",
        "compressor_frequency",
    }
    if not required_keys.issubset(entity_ids):
        missing = required_keys.difference(entity_ids)
        _LOGGER.debug("COP history replay skipped, missing entities: %s", missing)
        return []

    states_map = await _async_fetch_history(
        hass, list(entity_ids.values()), window, include_start_state=True
    )
    if not states_map:
        return []

    timeline: list[tuple[datetime, str, float | str | None]] = []
    for key, entity_id in entity_ids.items():
        states = states_map.get(entity_id)
        if not states:
            continue
        if key == "operation_state":
            timeline.extend(
                (
                    _as_utc(state.last_changed or state.last_updated),
                    key,
                    state.state,
                )
                for state in states
                if state.state not in (None, "unknown", "unavailable")
            )
        elif key == "power_entity":
            # Whole-unit power meter: normalise each historical reading to kW
            # using its own unit_of_measurement and store under "measured_power".
            for state in states:
                parsed = _parse_power_kw(state)
                # An unavailable meter restores the current-based estimate.
                timeline.append(
                    (
                        _as_utc(state.last_changed or state.last_updated),
                        "measured_power",
                        parsed,
                    )
                )
        elif key == "voltage_entity":
            for state in states:
                parsed = _parse_float(state)
                if parsed is None:
                    continue
                timeline.append(
                    (
                        _as_utc(state.last_changed or state.last_updated),
                        "voltage",
                        parsed,
                    )
                )
        else:
            parser = (
                _parse_bool
                if key.endswith("_running")
                or key == "is_defrosting"
                or key in _HEATER_KEYS
                else _parse_float
            )
            for state in states:
                parsed = parser(state)
                if parsed is None:
                    continue
                timeline.append(
                    (
                        _as_utc(state.last_changed or state.last_updated),
                        key,
                        parsed,
                    )
                )

    if not timeline:
        return []

    timeline.sort(key=lambda item: item[0])
    latest: dict[str, float | str] = {}
    last_measurement: datetime | None = None
    measurements: list[PowerMeasurement] = []

    guard = DefrostGuard()
    # Apply every change of a poll before admitting a sample. Otherwise entity
    # write order can attach the preceding meter value or mode.
    for timestamp, observations in _poll_windows(timeline):
        for key, value in observations.items():
            if value is None:
                latest.pop(key, None)
            else:
                latest[key] = value
        inlet = latest.get("water_inlet_temp")
        outlet = latest.get("water_outlet_temp")
        delta_t = outlet - inlet if inlet is not None and outlet is not None else None
        guard.update(
            bool(latest.get("is_defrosting", False)),
            delta_t,
            timestamp=timestamp.timestamp(),
            # A complete thermal observation may stand for a gateway poll.
            # Recorder omits unchanged readings: without both temperatures,
            # retain recovery conservatively until its elapsed-time timeout.
            # Unrelated meter events never count cached delta-T as a new sample.
            new_temperature_sample={"water_inlet_temp", "water_outlet_temp"}.issubset(
                observations
            ),
        )
        # Record the break even when the normal sampling cadence, mode or
        # defrost guard would reject this observation.
        if _heater_excludes_cop(latest):
            if not measurements or not measurements[-1].is_discontinuity:
                measurements.append(PowerMeasurement.discontinuity(timestamp))
            continue
        if not guard.is_data_reliable or not required_keys.issubset(latest):
            continue
        if (
            accepted_operation_states is not None
            and latest.get("operation_state") not in accepted_operation_states
        ):
            continue
        if (
            last_measurement is not None
            and (timestamp - last_measurement).total_seconds() < measurement_interval
        ):
            continue
        measurement = _build_power_measurement(
            timestamp,
            latest,
            thermal_calculator,
            is_three_phase=is_three_phase,
            measurement_builder=measurement_builder,
        )
        if measurement is not None:
            measurements.append(measurement)
            last_measurement = timestamp

    if len(measurements) > max_measurements:
        measurements = measurements[-max_measurements:]

    return measurements


def _poll_windows(
    timeline: list[tuple[datetime, str, float | str | None]],
) -> Iterator[tuple[datetime, dict[str, float | str | None]]]:
    """Group a sorted timeline into gateway polls.

    A poll starts at its first event and takes every event within
    ``_POLL_WINDOW`` of it; the poll is stamped with its first event. Within a
    poll, the last value of each key wins.
    """
    window_start: datetime | None = None
    observations: dict[str, float | str | None] = {}
    metered = False
    for timestamp, key, value in timeline:
        if window_start is not None and timestamp - window_start >= _POLL_WINDOW:
            yield window_start, observations
            window_start, observations = None, {}
        observations[key] = value
        if key == "measured_power":
            metered = value is not None
        # During fallback, carry heater changes into the next poll without
        # starting a window or advancing the sampling clock on cached values.
        if window_start is None and (metered or key not in _HEATER_KEYS):
            window_start = timestamp
    if window_start is not None:
        yield window_start, observations


async def async_replay_compressor_states(
    hass: HomeAssistant,
    *,
    entity_id: str,
    window: timedelta,
    max_states: int,
) -> list[tuple[datetime, bool]]:
    """Reconstruct compressor running history from Recorder binary sensor data."""
    states_map = await _async_fetch_history(
        hass, [entity_id], window, include_start_state=True
    )
    if not states_map or entity_id not in states_map:
        return []

    entries: list[tuple[datetime, bool]] = []
    for state in states_map[entity_id]:
        parsed = _parse_bool(state)
        if parsed is None:
            continue
        timestamp = _as_utc(state.last_changed or state.last_updated)
        entries.append((timestamp, bool(parsed)))

    if len(entries) > max_states:
        entries = entries[-max_states:]

    return entries


def _heater_excludes_cop(latest: Mapping[str, float | str]) -> bool:
    """Exclude whole-unit meter readings while either electric heater is on."""
    return latest.get("measured_power") is not None and bool(
        latest.get("is_dhw_heater_active") or latest.get("is_space_heater_active")
    )


def _build_power_measurement(
    timestamp: datetime,
    latest: dict[str, float],
    thermal_calculator: ThermalCalculator,
    *,
    is_three_phase: bool = False,
    measurement_builder: Callable[[COPInput, datetime], PowerMeasurement | None]
    | None = None,
) -> PowerMeasurement | None:
    """Build a single COP measurement from the per-point historical snapshot.

    Electrical power is reconstructed from this point's own historical values
    (issue #316): a whole-unit power meter reading wins (``measured_power``,
    already in kW); otherwise an I×U estimate is computed from the summed
    historical compressor currents and the historical (or default) voltage.
    """
    data = COPInput(
        water_inlet_temp=latest.get("water_inlet_temp"),
        water_outlet_temp=latest.get("water_outlet_temp"),
        water_flow=latest.get("water_flow"),
        compressor_current=latest.get("compressor_current"),
        compressor_frequency=latest.get("compressor_frequency"),
        secondary_compressor_current=latest.get("secondary_compressor_current"),
        secondary_compressor_frequency=latest.get("secondary_compressor_frequency"),
        operation_mode=resolve_operation_mode(latest.get("operation_state")),
        exclude_from_cop=_heater_excludes_cop(latest),
    )

    def historical_power(current: float) -> float:
        return calculate_electrical_power(
            ElectricalPowerInput(
                current=current,
                measured_power=latest.get("measured_power"),
                voltage=latest.get("voltage"),
                is_three_phase=is_three_phase,
            )
        )

    if measurement_builder is None:
        return build_cop_measurement(
            data, timestamp, thermal_calculator, historical_power
        )
    # Supply historical power explicitly: the service must never read its live
    # HA meter while replaying history. Thermal admission belongs to the service.
    data.electrical_power = calculate_cop_electrical_power(data, historical_power)
    if data.electrical_power is None:
        return None
    return measurement_builder(data, timestamp)


def _parse_float(state: State) -> float | None:
    try:
        return float(state.state)
    except (TypeError, ValueError):
        return None


def _parse_power_kw(state: State) -> float | None:
    """Parse a power-meter state and normalise it to kW via its unit attribute."""
    value = _parse_float(state)
    if value is None:
        return None
    from_unit = state.attributes.get("unit_of_measurement")
    if from_unit is None:
        return None
    try:
        return PowerConverter.convert(value, from_unit, UnitOfPower.KILO_WATT)
    except (ValueError, KeyError):
        return None


def _parse_bool(state: State) -> bool | None:
    if state.state in ("on", "off"):
        return state.state == "on"
    if state.state in ("True", "False"):
        return state.state == "True"
    return None


async def _async_fetch_history(
    hass: HomeAssistant,
    entity_ids: list[str],
    window: timedelta,
    *,
    include_start_state: bool,
) -> dict[str, list[State]]:
    if not entity_ids:
        return {}

    start_time = dt_util.utcnow() - window

    def _get_states() -> dict[str, list[State]]:
        return history.get_significant_states(
            hass,
            start_time,
            None,
            entity_ids,
            include_start_time_state=include_start_state,
            significant_changes_only=False,
        )

    try:
        return await get_instance(hass).async_add_executor_job(_get_states)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Recorder history unavailable for entities: %s", entity_ids)
        return {}


def _as_utc(timestamp: datetime | None) -> datetime:
    ts = timestamp or dt_util.utcnow()
    return dt_util.as_utc(ts)
