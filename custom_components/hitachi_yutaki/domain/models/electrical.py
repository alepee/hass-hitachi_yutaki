"""Electrical domain models."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ElectricalPowerSource(StrEnum):
    """Where an electrical power value came from.

    MEASURED: an external power meter supplied the value.
    ESTIMATED: computed from the compressor current (I × U × cos φ).
    NONE: neither a meter reading nor a current reading was available.
    """

    MEASURED = "measured"
    ESTIMATED = "estimated"
    NONE = "none"


@dataclass
class ElectricalPowerInput:
    """Input data for electrical power calculation."""

    current: float | None  # Amperes, None when the gateway serves no reading
    measured_power: float | None = None  # kW (normalized by adapter)
    voltage: float | None = None  # Volts
    is_three_phase: bool = False  # True for 3-phase, False for single-phase


@dataclass(frozen=True)
class ElectricalPowerResult:
    """Electrical power and the source it was resolved from."""

    power: float  # kW
    source: ElectricalPowerSource
