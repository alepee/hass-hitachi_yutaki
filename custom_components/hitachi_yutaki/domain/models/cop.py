"""COP domain models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple


class PowerMeasurement(NamedTuple):
    """A power measurement with thermal and electrical components."""

    timestamp: datetime
    thermal_power: float  # kW
    electrical_power: float  # kW
    is_discontinuity: bool = False

    @classmethod
    def discontinuity(cls, timestamp: datetime) -> PowerMeasurement:
        """Mark a break in integration, not a power sample."""
        return cls(timestamp, 0.0, 0.0, True)


@dataclass
class COPInput:
    """Input data for COP calculation."""

    water_inlet_temp: float | None
    water_outlet_temp: float | None
    water_flow: float | None
    compressor_current: float | None
    compressor_frequency: float | None
    electrical_power: float | None = None  # pre-computed total electrical power (kW)
    secondary_compressor_current: float | None = None
    secondary_compressor_frequency: float | None = None
    operation_mode: str | None = None  # MODE_HEATING, MODE_COOLING, MODE_DHW, MODE_POOL
    exclude_from_cop: bool = False  # Whole-unit meter includes an electric heater


@dataclass
class COPQuality:
    """Quality indicator for COP measurements.

    Attributes:
        quality: Quality level (excellent/good/fair/poor/insufficient)
        measurements: Number of measurements used
        time_span_minutes: Time span covered by measurements

    """

    quality: str
    measurements: int
    time_span_minutes: float
