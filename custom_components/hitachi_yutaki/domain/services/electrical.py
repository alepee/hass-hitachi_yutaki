"""Electrical power calculation service.

Pure business logic isolated from infrastructure concerns.
"""

from __future__ import annotations

from ..models.electrical import (
    ElectricalPowerInput,
    ElectricalPowerResult,
    ElectricalPowerSource,
    VoltageSource,
)

# Configuration constants for electrical power calculation
POWER_FACTOR = 0.9
THREE_PHASE_FACTOR = 1.732
VOLTAGE_SINGLE_PHASE = 230.0
VOLTAGE_THREE_PHASE = 400.0


def calculate_electrical_power(data: ElectricalPowerInput) -> float:
    """Calculate electrical power in kW from input data.

    See resolve_electrical_power for the priority order.
    """
    return resolve_electrical_power(data).power


def resolve_electrical_power(data: ElectricalPowerInput) -> ElectricalPowerResult:
    """Resolve electrical power in kW and the source it came from.

    Priority:
    1. Use measured_power if available (most accurate): MEASURED
    2. Calculate from voltage and current: ESTIMATED
    3. Use default voltage for calculation: ESTIMATED
    Without a meter reading nor a current reading, the power is 0 kW and the
    source is NONE, so a consumer can tell "no data" from "0 A measured".
    An estimate also reports whether its voltage was MEASURED (priority 2) or
    the DEFAULT of the power supply (priority 3); otherwise the voltage
    source is NONE, as no voltage was used.

    Args:
        data: ElectricalPowerInput with current and optional measurements

    Returns:
        ElectricalPowerResult with the power in kW and its source

    """
    # Priority 1: Use direct power measurement if available (already in kW)
    if data.measured_power is not None:
        return ElectricalPowerResult(
            data.measured_power, ElectricalPowerSource.MEASURED, VoltageSource.NONE
        )

    if data.current is None:
        return ElectricalPowerResult(
            0.0, ElectricalPowerSource.NONE, VoltageSource.NONE
        )

    # Priority 2: Calculate from voltage and current
    voltage = data.voltage
    voltage_source = VoltageSource.MEASURED
    if voltage is None:
        # Priority 3: use default voltage based on power supply type
        voltage = VOLTAGE_THREE_PHASE if data.is_three_phase else VOLTAGE_SINGLE_PHASE
        voltage_source = VoltageSource.DEFAULT

    # Calculate power based on supply type
    if data.is_three_phase:
        # Three phase: P = U * I * cos φ * √3
        power = (voltage * data.current * POWER_FACTOR * THREE_PHASE_FACTOR) / 1000
    else:
        # Single phase: P = U * I * cos φ
        power = (voltage * data.current * POWER_FACTOR) / 1000

    return ElectricalPowerResult(power, ElectricalPowerSource.ESTIMATED, voltage_source)
