"""COP (Coefficient of Performance) calculation service.

Pure business logic isolated from infrastructure concerns.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta

from ..models.clock import (
    Timeline,
    civil_time,
    elapsed_time,
    validate_timestamp_awareness,
)
from ..models.cop import COPInput, COPQuality, PowerMeasurement
from ..ports.calculators import ElectricalPowerCalculator, ThermalPowerCalculator
from ..ports.clock import Clock
from ..ports.storage import Storage

# Configuration constants
COP_MEASUREMENTS_HISTORY_SIZE = 100
COP_MEASUREMENTS_INTERVAL = 60  # seconds
COP_MEASUREMENTS_PERIOD = timedelta(minutes=30)
COP_MIN_MEASUREMENTS = 5
COP_MIN_TIME_SPAN = 5  # minutes
COP_OPTIMAL_MEASUREMENTS = 15
COP_OPTIMAL_TIME_SPAN = 15  # minutes


class EnergyAccumulator:
    """Accumulates energy measurements over time for COP calculation."""

    def __init__(
        self,
        storage: Storage[PowerMeasurement],
        period: timedelta,
        *,
        clock: Clock | None = None,
    ) -> None:
        """Initialize the accumulator.

        Args:
            clock: Injected time source for live measurements.
            storage: Storage implementation for measurements
            period: Time period to keep measurements

        """
        self._clock = clock
        self._storage = storage
        self.period = period

    @property
    def measurements(self) -> list[PowerMeasurement]:
        """Return all measurements from storage."""
        return self._storage.get_all()

    def add_measurement(
        self,
        thermal_power: float,
        electrical_power: float,
        *,
        timestamp: datetime | None = None,
    ) -> None:
        """Add a power measurement to the accumulator."""
        current_time = civil_time(self._clock, timestamp)
        validate_timestamp_awareness(
            [current_time, *(item.timestamp for item in self._storage.get_all())]
        )
        self._storage.append(
            PowerMeasurement(current_time, thermal_power, electrical_power)
        )
        self._prune_old_measurements(current_time)

    def mark_discontinuity(self, timestamp: datetime) -> None:
        """Break integration without discarding prior valid samples."""
        measurements = self._storage.get_all()
        validate_timestamp_awareness(
            [timestamp, *(item.timestamp for item in measurements)]
        )
        if measurements and measurements[-1].is_discontinuity:
            self._prune_old_measurements(timestamp)
            return
        self._storage.append(PowerMeasurement.discontinuity(timestamp))
        self._prune_old_measurements(timestamp)

    def bulk_load(self, measurements: Iterable[PowerMeasurement]) -> None:
        """Load multiple historical measurements."""
        incoming = list(measurements)
        if not incoming:
            return
        existing = self._storage.get_all()
        merged = [*existing, *incoming]
        validate_timestamp_awareness(item.timestamp for item in merged)
        # Setup can poll live before Recorder rehydration. Preserve chronological
        # order, including the newest live markers, in the bounded storage.
        marker_times = {item.timestamp for item in merged if item.is_discontinuity}
        merged = [
            item
            for item in merged
            if item.is_discontinuity or item.timestamp not in marker_times
        ]
        merged.sort(key=lambda item: item.timestamp)
        for _ in existing:
            self._storage.popleft()
        for measurement in merged:
            self._storage.append(measurement)
        self._prune_old_measurements(merged[-1].timestamp)

    def get_cop(self, now: datetime | None = None) -> float | None:
        """Calculate COP from accumulated energy using trapezoidal integration.

        With ``now``, only the measurements inside the period ending at ``now``
        count, so a value expires even when no new sample arrives.
        """
        measurements = self._window(now)
        if not measurements:
            return None

        # Sort measurements by timestamp to ensure correct integration
        measurements = sorted(measurements, key=lambda m: m.timestamp)

        # Calculate total energy by integrating power over time
        thermal_energy = 0.0
        electrical_energy = 0.0

        for i in range(len(measurements) - 1):
            if measurements[i].is_discontinuity or measurements[i + 1].is_discontinuity:
                continue
            interval_in_seconds = (
                measurements[i + 1].timestamp - measurements[i].timestamp
            ).total_seconds()
            interval_in_hours = interval_in_seconds / 3600
            avg_thermal_power = (
                measurements[i].thermal_power + measurements[i + 1].thermal_power
            ) / 2
            avg_electrical_power = (
                measurements[i].electrical_power + measurements[i + 1].electrical_power
            ) / 2

            thermal_energy += avg_thermal_power * interval_in_hours
            electrical_energy += avg_electrical_power * interval_in_hours

        if electrical_energy <= 0:
            return None

        # Validate energy values (reasonable ranges for residential heat pump)
        if thermal_energy < 0.01 or thermal_energy > 100.0:
            return None

        if electrical_energy < 0.01 or electrical_energy > 50.0:
            return None

        cop_value = thermal_energy / electrical_energy

        # Validate final COP value (reasonable range for heat pump)
        if cop_value < 0.5 or cop_value > 8.0:
            return None

        return cop_value

    def get_quality(self, now: datetime | None = None) -> COPQuality:
        """Assess the quality of the COP measurement.

        With ``now``, stale measurements no longer count (see ``get_cop``).
        """
        measurements = self._window(now)
        num_measurements = sum(not item.is_discontinuity for item in measurements)
        if not num_measurements:
            return COPQuality(quality="no_data", measurements=0, time_span_minutes=0.0)

        sorted_measurements = sorted(measurements, key=lambda m: m.timestamp)
        # Count only intervals that can contribute to COP.
        time_span = (
            sum(
                (
                    right.timestamp - left.timestamp
                    for left, right in zip(sorted_measurements, sorted_measurements[1:])
                    if not left.is_discontinuity and not right.is_discontinuity
                ),
                timedelta(),
            ).total_seconds()
            / 60
        )

        if num_measurements < COP_MIN_MEASUREMENTS or time_span < COP_MIN_TIME_SPAN:
            quality = "insufficient_data"
        elif (
            num_measurements < COP_OPTIMAL_MEASUREMENTS
            or time_span < COP_OPTIMAL_TIME_SPAN
        ):
            quality = "preliminary"
        else:
            quality = "optimal"

        return COPQuality(
            quality=quality,
            measurements=num_measurements,
            time_span_minutes=round(time_span, 1),
        )

    def _window(self, now: datetime | None) -> list[PowerMeasurement]:
        """Return the measurements inside the period ending at ``now``.

        Pure read: the storage is only pruned when a measurement is added.
        Without ``now`` (explicit-timestamp use), every stored measurement
        counts, as before.
        """
        measurements = self._storage.get_all()
        if now is None:
            return measurements
        cutoff_time = now - self.period
        return [item for item in measurements if item.timestamp >= cutoff_time]

    def _prune_old_measurements(self, reference_time: datetime) -> None:
        """Remove measurements outside of the configured time period."""
        cutoff_time = reference_time - self.period
        measurements = self._storage.get_all()
        while measurements and measurements[0].timestamp < cutoff_time:
            self._storage.popleft()
            measurements = self._storage.get_all()


class COPService:
    """COP calculation service - orchestrates the calculation logic.

    This service is independent of Home Assistant and infrastructure concerns.
    """

    def __init__(
        self,
        accumulator: EnergyAccumulator,
        thermal_calculator: ThermalPowerCalculator,
        electrical_calculator: ElectricalPowerCalculator,
        *,
        expected_mode: str | None = None,
        clock: Clock | None = None,
    ) -> None:
        """Initialize the COP service.

        Args:
            clock: Injected time source for live measurements.
            accumulator: Energy accumulator for measurements
            thermal_calculator: Calculator for thermal power
            electrical_calculator: Calculator for electrical power
            expected_mode: Expected HVAC mode for this sensor (MODE_HEATING, MODE_COOLING,
                           MODE_DHW, MODE_POOL). If None, all modes are accepted.

        """
        self._clock = clock
        self._timeline = Timeline(clock)
        self._accumulator = accumulator
        self._thermal_calculator = thermal_calculator
        self._electrical_calculator = electrical_calculator
        self._expected_mode = expected_mode
        self._last_measurement_time: float | None = None

    def update(self, data: COPInput, *, timestamp: datetime | None = None) -> None:
        """Admit and accumulate a live or explicitly timestamped COP sample."""
        # A cycle can begin between scheduled measurements.
        if data.is_antilegionella_active:
            self._accumulator.mark_discontinuity(self._timeline.at(timestamp))
            return
        current_time = elapsed_time(self._clock, timestamp)
        if (
            self._last_measurement_time is not None
            and current_time - self._last_measurement_time < COP_MEASUREMENTS_INTERVAL
        ):
            return
        measurement = self.build_measurement(data, self._timeline.at(timestamp))
        if measurement is not None:
            self._last_measurement_time = current_time
            self._accumulator.add_measurement(
                measurement.thermal_power,
                measurement.electrical_power,
                timestamp=measurement.timestamp,
            )

    @property
    def expected_mode(self) -> str | None:
        """Return the explicit operation-mode filter shared with replay."""
        return self._expected_mode

    def build_measurement(
        self, data: COPInput, timestamp: datetime
    ) -> PowerMeasurement | None:
        """Apply this service's pure admission and calculators to a replay point."""
        return build_cop_measurement(
            data,
            timestamp,
            self._thermal_calculator,
            self._electrical_calculator,
            expected_mode=self._expected_mode,
        )

    def get_value(self, *, timestamp: datetime | None = None) -> float | None:
        """Get current COP value rounded to 2 decimals.

        Evaluated at read time (``timestamp``, or the injected clock), so the
        value expires with its samples even while none are admitted.
        """
        cop = self._accumulator.get_cop(self._read_time(timestamp))
        return round(cop, 2) if cop is not None else None

    def get_quality(self, *, timestamp: datetime | None = None) -> COPQuality:
        """Get quality assessment of the COP measurement, at read time."""
        return self._accumulator.get_quality(self._read_time(timestamp))

    def _read_time(self, timestamp: datetime | None) -> datetime | None:
        """Return the instant a verdict is read at, on the measurements' timeline.

        None without a clock or timestamp: the verdict then covers every
        stored measurement, as in pure explicit-timestamp use.
        """
        if timestamp is None and self._clock is None:
            return None
        return self._timeline.at(timestamp)

    def preload_measurements(self, measurements: Iterable[PowerMeasurement]) -> None:
        """Preload measurements (used during Recorder replay)."""
        self._accumulator.bulk_load(measurements)


def build_cop_measurement(
    data: COPInput,
    timestamp: datetime,
    thermal_calculator: ThermalPowerCalculator,
    electrical_calculator: ElectricalPowerCalculator,
    *,
    expected_mode: str | None = None,
) -> PowerMeasurement | None:
    """Pure admission and power calculation, identical for live and replay.

    A measured whole-unit power overrides current estimates, including zero
    current. Sum S80 currents before calling the fallback calculator once.
    """
    if data.is_antilegionella_active:
        return None
    if data.compressor_frequency is None or data.compressor_frequency <= 0:
        return None
    if expected_mode is not None and data.operation_mode != expected_mode:
        return None
    inlet, outlet, flow = data.water_inlet_temp, data.water_outlet_temp, data.water_flow
    current = data.compressor_current
    if inlet is None or outlet is None or flow is None or current is None:
        return None
    thermal_power = thermal_calculator(inlet, outlet, flow)
    electrical_power = calculate_cop_electrical_power(data, electrical_calculator)
    if thermal_power <= 0 or electrical_power is None or electrical_power <= 0:
        return None
    return PowerMeasurement(timestamp, thermal_power, electrical_power)


def calculate_cop_electrical_power(
    data: COPInput, electrical_calculator: ElectricalPowerCalculator
) -> float | None:
    """Resolve whole-unit power once, summing active S80 currents for fallback."""
    if data.electrical_power is not None:
        return data.electrical_power
    current = data.compressor_current
    if current is None:
        return None
    if (
        data.secondary_compressor_current is not None
        and data.secondary_compressor_frequency is not None
        and data.secondary_compressor_frequency > 0
    ):
        current += data.secondary_compressor_current
    return electrical_calculator(current)
