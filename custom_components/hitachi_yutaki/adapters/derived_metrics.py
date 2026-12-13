"""DerivedMetricsAdapter — enriches coordinator data with computed metrics.

Orchestrates domain services to compute thermal power, electrical power,
COP, and compressor timing from raw gateway data. Results are injected
into the data dict so entities and telemetry see enriched data.

Lives in the adapters layer: may access HA (for external entity readings)
and delegates computation to domain services.
"""

from __future__ import annotations

from datetime import date
import logging
from typing import Any

from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.helpers.storage import Store

from ..adapters.calculators.electrical import ElectricalPowerCalculatorAdapter
from ..adapters.calculators.thermal import (
    thermal_power_calculator_cooling_wrapper,
    thermal_power_calculator_heating_wrapper,
)
from ..adapters.providers.operation_mode import (
    get_accepted_operation_states,
    resolve_cycling_regime,
    resolve_operation_mode,
)
from ..adapters.storage.in_memory import InMemoryStorage
from ..const import (
    CONF_ELECTRICITY_PRICE_ENTITY,
    CONF_POWER_ENTITY,
    CONF_VOLTAGE_ENTITY,
    CONF_WATER_INLET_TEMP_ENTITY,
    CONF_WATER_OUTLET_TEMP_ENTITY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    RESET_SOURCE_BUTTON,
    RESET_SOURCE_SERVICED,
)
from ..domain.models.cop import COPInput
from ..domain.models.cycling import CyclingInput, CyclingStatus
from ..domain.models.electrical import ElectricalPowerSource
from ..domain.models.operation import MODE_COOLING, MODE_DHW, MODE_HEATING, MODE_POOL
from ..domain.models.refrigerant import (
    RefrigerantBaseline,
    RefrigerantInput,
    RefrigerantStatus,
)
from ..domain.ports.clock import Clock
from ..domain.services.cop import (
    COP_MEASUREMENTS_HISTORY_SIZE,
    COP_MEASUREMENTS_PERIOD,
    COPService,
    EnergyAccumulator,
)
from ..domain.services.cycling import (
    HISTORY_DAYS as CYCLING_HISTORY_DAYS,
    CyclingMonitor,
)
from ..domain.services.defrost_guard import DefrostGuard
from ..domain.services.electrical_energy import ElectricalEnergyAccumulator
from ..domain.services.refrigerant import (
    HISTORY_DAYS as REFRIGERANT_HISTORY_DAYS,
    RefrigerantMonitor,
)
from ..domain.services.thermal import ThermalEnergyAccumulator, ThermalPowerService
from ..domain.services.timing import CompressorHistory, CompressorTimingService
from .clock import HomeAssistantClock

_LOGGER = logging.getLogger(__name__)

COMPRESSOR_HISTORY_SIZE = 100
# Recorder lookback used to rebuild timing on restart. Long enough to refill
# the COMPRESSOR_HISTORY_SIZE window (100 cycles of ~12 min is ~20 h, plus any
# standby), so the value does not depend on when Home Assistant last restarted.
TIMING_REHYDRATE_LOOKBACK_H = 48
# Two transitions (start + stop) per cycle, plus the state opening the window.
TIMING_REHYDRATE_MAX_STATES = 2 * COMPRESSOR_HISTORY_SIZE + 1

REFRIGERANT_STORE_VERSION = 1
CYCLING_STORE_VERSION = 1
MAINTENANCE_EVENTS_STORE_VERSION = 1
REFRIGERANT_SAVE_DELAY_S = 600  # debounce persisted writes (flush is daily)
CYCLING_SAVE_DELAY_S = 600  # same debounce, same daily flush cadence

# Source of the water temperatures fed to the thermal power and COP.
TEMPERATURE_SOURCE_EXTERNAL = "external"
TEMPERATURE_SOURCE_GATEWAY = "gateway"
TEMPERATURE_SOURCE_NONE = "none"


class DerivedMetricsAdapter:
    """Computes derived metrics and injects them into the coordinator data dict."""

    def __init__(
        self,
        hass: Any,
        config_entry: Any,
        power_supply: str,
        has_cooling: bool = False,
        has_dhw: bool = False,
        has_pool: bool = False,
        supports_secondary_compressor: bool = False,
        supports_extended_compressor_sensors: bool = False,
        superheat_plausible_range: tuple[float, float] | None = None,
        superheat_observed_band: tuple[float, float] | None = None,
        refrigerant_detection_enabled: bool = True,
        cycling_detection_enabled: bool = False,
        *,
        clock: Clock | None = None,
    ) -> None:
        """Initialize the adapter with domain services."""
        self._clock = clock if clock is not None else HomeAssistantClock(hass)
        self._hass = hass
        self._config_entry = config_entry
        self._config_entry_data: dict[str, Any] = (
            config_entry.data if hasattr(config_entry, "data") else config_entry
        )
        self._has_cooling = has_cooling
        self._supports_secondary_compressor = supports_secondary_compressor
        self._is_three_phase = power_supply == "three"

        # Defrost guard (shared across all derived metrics)
        self.defrost_guard = DefrostGuard(clock=self._clock)

        # Thermal power service
        self._thermal_service = ThermalPowerService(
            accumulator=ThermalEnergyAccumulator(clock=self._clock)
        )

        # Electrical power calculator
        self._electrical_calculator = ElectricalPowerCalculatorAdapter(
            hass=hass,
            config_entry=config_entry,
            power_supply=power_supply,
        )

        # COP services (one per mode)
        self._cop_services: dict[str, COPService] = {}
        self._init_cop_services(has_cooling, has_dhw, has_pool)

        # Compressor timing services
        storage_t = InMemoryStorage(max_len=COMPRESSOR_HISTORY_SIZE)
        history_t = CompressorHistory(
            storage=storage_t, max_history=COMPRESSOR_HISTORY_SIZE, clock=self._clock
        )
        self._primary_timing = CompressorTimingService(history=history_t)

        self._secondary_timing: CompressorTimingService | None = None
        if supports_secondary_compressor:
            storage_t2 = InMemoryStorage(max_len=COMPRESSOR_HISTORY_SIZE)
            history_t2 = CompressorHistory(
                storage=storage_t2,
                max_history=COMPRESSOR_HISTORY_SIZE,
                clock=self._clock,
            )
            self._secondary_timing = CompressorTimingService(history=history_t2)

        # Energy accumulation state
        scan_interval = self._config_entry_data.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        self._energy_accumulator = ElectricalEnergyAccumulator(
            float(scan_interval), clock=self._clock
        )

        # Refrigerant-circuit anomaly detection (extended-sensor profiles only)
        self._refrigerant_monitor: RefrigerantMonitor | None = None
        self._refrigerant_store: Store | None = None
        self._refrigerant_status: RefrigerantStatus | None = None
        self._refrigerant_observed_band = superheat_observed_band
        self._refrigerant_baseline_seen = False
        # Reset events live in their own Store: reset() wipes the detector's.
        self._events_store: Store | None = None
        self._refrigerant_resets = dict.fromkeys(
            (RESET_SOURCE_BUTTON, RESET_SOURCE_SERVICED), 0
        )
        self._refrigerant_last_reset: date | None = None
        if supports_extended_compressor_sensors and refrigerant_detection_enabled:
            self._refrigerant_monitor = RefrigerantMonitor(
                InMemoryStorage(max_len=REFRIGERANT_HISTORY_DAYS),
                superheat_plausible_range or (-10.0, 80.0),
                clock=self._clock,
            )
            entry_id = getattr(config_entry, "entry_id", None)
            if hass is not None and entry_id:
                self._refrigerant_store = Store(
                    hass,
                    REFRIGERANT_STORE_VERSION,
                    f"{DOMAIN}_refrigerant_{entry_id}",
                )
                self._events_store = Store(
                    hass,
                    MAINTENANCE_EVENTS_STORE_VERSION,
                    f"{DOMAIN}_maintenance_events_{entry_id}",
                )

        # Compressor short-cycling detection (no capability gate: every profile
        # has a compressor). Opt-in, like every preventive-maintenance detector.
        self._cycling_monitor: CyclingMonitor | None = None
        self._cycling_store: Store | None = None
        self._cycling_status: CyclingStatus | None = None
        if cycling_detection_enabled:
            self._cycling_monitor = CyclingMonitor(
                InMemoryStorage(max_len=CYCLING_HISTORY_DAYS), clock=self._clock
            )
            entry_id = getattr(config_entry, "entry_id", None)
            if hass is not None and entry_id:
                self._cycling_store = Store(
                    hass,
                    CYCLING_STORE_VERSION,
                    f"{DOMAIN}_cycling_{entry_id}",
                )

    def _make_cop_service(
        self, thermal_calculator: Any, expected_mode: str
    ) -> COPService:
        """Create a COPService instance for a given mode."""
        storage: InMemoryStorage = InMemoryStorage(
            max_len=COP_MEASUREMENTS_HISTORY_SIZE
        )
        accumulator = EnergyAccumulator(storage=storage, period=COP_MEASUREMENTS_PERIOD)
        return COPService(
            accumulator=accumulator,
            thermal_calculator=thermal_calculator,
            electrical_calculator=self._electrical_calculator,
            expected_mode=expected_mode,
            clock=self._clock,
        )

    def _init_cop_services(
        self, has_cooling: bool, has_dhw: bool, has_pool: bool
    ) -> None:
        """Initialize COP services for the configured modes."""
        self._cop_services = {}
        self._cop_services["cop_heating"] = self._make_cop_service(
            thermal_power_calculator_heating_wrapper, MODE_HEATING
        )
        if has_cooling:
            self._cop_services["cop_cooling"] = self._make_cop_service(
                thermal_power_calculator_cooling_wrapper, MODE_COOLING
            )
        if has_dhw:
            self._cop_services["cop_dhw"] = self._make_cop_service(
                thermal_power_calculator_heating_wrapper, MODE_DHW
            )
        if has_pool:
            self._cop_services["cop_pool"] = self._make_cop_service(
                thermal_power_calculator_heating_wrapper, MODE_POOL
            )

    def update(self, data: dict[str, Any]) -> None:
        """Enrich data dict with all derived metrics."""
        # Update defrost guard first
        water_inlet = data.get("water_inlet_temp")
        water_outlet = data.get("water_outlet_temp")
        delta_t = (
            (water_outlet - water_inlet)
            if water_inlet is not None and water_outlet is not None
            else None
        )
        is_defrosting = data.get("is_defrosting", False)
        self.defrost_guard.update(is_defrosting=is_defrosting, delta_t=delta_t)

        self._update_thermal(data)
        self._update_cop(data)
        self._update_energy(data)
        self._update_timing(data)
        self._update_refrigerant(data)
        self._update_cycling(data)

    def _get_temperature(
        self, data: dict[str, Any], config_key: str, fallback_key: str
    ) -> float | None:
        """Get temperature from configured external entity or coordinator data."""
        return self._resolve_temperature(data, config_key, fallback_key)[0]

    def _resolve_temperature(
        self, data: dict[str, Any], config_key: str, fallback_key: str
    ) -> tuple[float | None, str]:
        """Resolve a water temperature and its source.

        The source is "external" when the configured entity supplied the
        value, "gateway" when the gateway register did (no entity configured,
        or the entity is unavailable), and "none" when neither had a value.
        """
        entity_id = self._config_entry_data.get(config_key)
        if entity_id:
            value = self._get_float_from_entity(entity_id)
            if value is not None:
                return value, TEMPERATURE_SOURCE_EXTERNAL
        value = data.get(fallback_key)
        if value is None:
            return None, TEMPERATURE_SOURCE_NONE
        return value, TEMPERATURE_SOURCE_GATEWAY

    def _get_float_from_entity(self, entity_id: str) -> float | None:
        """Read a float value from a HA entity state."""
        if self._hass is None or not entity_id:
            return None
        state = self._hass.states.get(entity_id)
        if state and state.state not in (None, "unknown", "unavailable"):
            try:
                return float(state.state)
            except ValueError:
                pass
        return None

    def _update_energy(self, data: dict[str, Any]) -> None:
        """Normalize HA price input and expose domain energy/cost totals."""
        price_entity = self._config_entry_data.get(CONF_ELECTRICITY_PRICE_ENTITY)
        price = self._get_float_from_entity(price_entity) if price_entity else None
        self._energy_accumulator.update(data.get("electrical_power", 0.0), price)
        data["electrical_energy_consumed"] = round(self._energy_accumulator.energy, 3)
        if price_entity:
            data["_current_price"] = price
            data["electricity_cost"] = round(self._energy_accumulator.cost, 2)

    def _update_cop(self, data: dict[str, Any]) -> None:
        """Compute electrical power and COP for all configured modes."""
        # Electrical power — call the calculator ONCE with the summed current.
        #
        # Issue #316: calling the calculator twice (once per compressor) and
        # summing double-counts when a whole-unit power meter (CONF_POWER_ENTITY)
        # is configured, because the calculator returns the *total* measured
        # power for both calls (~2x real -> COP halved on S80 + power meter).
        #
        # Summing the currents first is correct for both backends:
        #   - measured_power path: returned once (whole unit) -> no double count.
        #   - I×U estimate path: U×(I1+I2) == U×I1 + U×I2 -> identical to old sum.
        #
        # A missing current reading stays None (rather than 0 A) so the
        # telemetry source can tell "no data" from "compressor idle".
        current = data.get("compressor_current")
        total_current: float | None = None
        if current is not None:
            total_current = current if current > 0 else 0.0

        if self._supports_secondary_compressor:
            sec_current = data.get("secondary_compressor_current")
            sec_freq = data.get("secondary_compressor_frequency")
            # Only count the secondary compressor when it is actually running.
            if sec_current is not None and sec_freq is not None and sec_freq > 0:
                total_current = (total_current or 0.0) + sec_current

        # Issue #403: the calculator is called unconditionally, including at
        # zero current. Its priority-1 branch reads CONF_POWER_ENTITY, which
        # does not use the current at all, so a `total_current > 0` guard made
        # an external power meter unreadable whenever the compressor reported
        # 0 A: standby draw for everyone, and permanently wherever the gateway
        # itself reports a constant 0 A (an HC-A(16/64)MB serves no current for
        # a unit read at a secondary refrigerant cycle, even with the
        # compressor demonstrably running). The I×U estimate is unaffected
        # (U × 0 × cosφ == 0).
        electrical = self._electrical_calculator.resolve(total_current)
        electrical_power = electrical.power

        data["electrical_power"] = round(electrical_power, 3)
        # Which input actually produced this poll's value: a configured meter
        # that is unavailable falls back to the estimate, and says so.
        data["electrical_power_source"] = electrical.source.value
        # Resolved with the power, so it cannot disagree with the estimate.
        data["voltage_source"] = electrical.voltage_source.value
        _LOGGER.debug(
            "Electrical: I1=%.1fA, I2=%s, power=%.3f kW",
            current or 0,
            data.get("secondary_compressor_current"),
            data["electrical_power"],
        )

        # Build COP input
        operation_mode = resolve_operation_mode(data.get("operation_state"))

        cop_input = COPInput(
            water_inlet_temp=self._get_temperature(
                data, CONF_WATER_INLET_TEMP_ENTITY, "water_inlet_temp"
            ),
            water_outlet_temp=self._get_temperature(
                data, CONF_WATER_OUTLET_TEMP_ENTITY, "water_outlet_temp"
            ),
            water_flow=data.get("water_flow"),
            compressor_current=data.get("compressor_current"),
            compressor_frequency=data.get("compressor_frequency"),
            electrical_power=electrical_power,
            secondary_compressor_current=(
                data.get("secondary_compressor_current")
                if self._supports_secondary_compressor
                else None
            ),
            secondary_compressor_frequency=(
                data.get("secondary_compressor_frequency")
                if self._supports_secondary_compressor
                else None
            ),
            operation_mode=operation_mode,
            exclude_from_cop=electrical.source is ElectricalPowerSource.MEASURED
            and bool(
                data.get("is_dhw_heater_active") or data.get("is_space_heater_active")
            ),
        )

        # Update each COP service
        for key, service in self._cop_services.items():
            if self.defrost_guard.is_data_reliable or cop_input.exclude_from_cop:
                service.update(cop_input)

            data[key] = service.get_value()
            quality = service.get_quality()
            data[f"{key}_quality"] = quality.quality
            data[f"{key}_measurements"] = quality.measurements
            data[f"{key}_time_span_minutes"] = quality.time_span_minutes

    def _update_thermal(self, data: dict[str, Any]) -> None:
        """Compute thermal power and energy, inject into data."""
        water_inlet, inlet_source = self._resolve_temperature(
            data, CONF_WATER_INLET_TEMP_ENTITY, "water_inlet_temp"
        )
        water_outlet, outlet_source = self._resolve_temperature(
            data, CONF_WATER_OUTLET_TEMP_ENTITY, "water_outlet_temp"
        )
        water_flow = data.get("water_flow")

        if not self.defrost_guard.is_data_reliable:
            water_inlet = None
            water_outlet = None
            inlet_source = TEMPERATURE_SOURCE_NONE
            outlet_source = TEMPERATURE_SOURCE_NONE

        # The thermal power and COP use these values, but the
        # water_*_temp keys keep the gateway reading: say which one fed them.
        # Published after the defrost guard: a discarded temperature fed
        # nothing, so its source is "none".
        data["water_inlet_temp_source"] = inlet_source
        data["water_outlet_temp_source"] = outlet_source

        operation_state_raw = data.get("operation_state")
        operation_mode = resolve_operation_mode(operation_state_raw)

        self._thermal_service.update(
            water_inlet_temp=water_inlet,
            water_outlet_temp=water_outlet,
            water_flow=water_flow,
            compressor_frequency=data.get("compressor_frequency"),
            operation_mode=operation_mode,
        )

        data["thermal_power_heating"] = round(
            self._thermal_service.get_heating_power(), 2
        )
        if self._has_cooling:
            data["thermal_power_cooling"] = round(
                self._thermal_service.get_cooling_power(), 2
            )

        data["thermal_energy_heating_daily"] = round(
            self._thermal_service.get_daily_heating_energy(), 2
        )
        data["thermal_energy_heating_total"] = round(
            self._thermal_service.get_total_heating_energy(), 2
        )
        if self._has_cooling:
            data["thermal_energy_cooling_daily"] = round(
                self._thermal_service.get_daily_cooling_energy(), 2
            )
            data["thermal_energy_cooling_total"] = round(
                self._thermal_service.get_total_cooling_energy(), 2
            )

    def restore_thermal_energy(self, key: str, value: float) -> None:
        """Restore thermal energy state from HA last state cache."""
        restore_map = {
            "thermal_energy_heating_daily": self._thermal_service.restore_daily_heating_energy,
            "thermal_energy_heating_total": self._thermal_service.restore_total_heating_energy,
            "thermal_energy_cooling_daily": self._thermal_service.restore_daily_cooling_energy,
            "thermal_energy_cooling_total": self._thermal_service.restore_total_cooling_energy,
        }
        restore_fn = restore_map.get(key)
        if restore_fn:
            restore_fn(value)

    def restore_electricity_cost(self, value: float) -> None:
        """Restore electricity cost state from HA last state cache."""
        self._energy_accumulator.restore_cost(value)

    def restore_accumulated_energy(self, value: float) -> None:
        """Restore accumulated energy state from HA last state cache."""
        self._energy_accumulator.restore_energy(value)

    async def async_rehydrate_cop(self) -> None:
        """Replay Recorder data to rebuild COP measurement buffers."""
        if self._hass is None:
            return

        from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

        from ..adapters.storage.recorder_rehydrate import (  # noqa: PLC0415
            async_replay_cop_history,
        )
        from ..domain.services.cop import (  # noqa: PLC0415
            COP_MEASUREMENTS_HISTORY_SIZE,
            COP_MEASUREMENTS_INTERVAL,
            COP_MEASUREMENTS_PERIOD,
        )

        registry = er.async_get(self._hass)
        entry_id = self._config_entry.entry_id

        # Build entity map (resolve entity_ids from unique_ids)
        entity_map: dict[str, str] = {}

        # Check for user-configured external entities first
        inlet_entity = self._config_entry_data.get(CONF_WATER_INLET_TEMP_ENTITY)
        if inlet_entity:
            entity_map["water_inlet_temp"] = inlet_entity
        else:
            eid = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry_id}_water_inlet_temp"
            )
            if eid:
                entity_map["water_inlet_temp"] = eid

        outlet_entity = self._config_entry_data.get(CONF_WATER_OUTLET_TEMP_ENTITY)
        if outlet_entity:
            entity_map["water_outlet_temp"] = outlet_entity
        else:
            eid = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry_id}_water_outlet_temp"
            )
            if eid:
                entity_map["water_outlet_temp"] = eid

        for key in (
            "water_flow",
            "compressor_current",
            "compressor_frequency",
            "operation_state",
        ):
            eid = registry.async_get_entity_id("sensor", DOMAIN, f"{entry_id}_{key}")
            if eid:
                entity_map[key] = eid

        if self._supports_secondary_compressor:
            for key in (
                "secondary_compressor_current",
                "secondary_compressor_frequency",
            ):
                eid = registry.async_get_entity_id(
                    "sensor", DOMAIN, f"{entry_id}_{key}"
                )
                if eid:
                    entity_map[key] = eid

        defrost_id = registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{entry_id}_defrost"
        )
        if defrost_id:
            entity_map["is_defrosting"] = defrost_id

        # Optional external power/voltage meters (#316): include their *historical*
        # values so each replayed point uses its own power, not a single live read.
        power_entity = self._config_entry_data.get(CONF_POWER_ENTITY)
        if power_entity:
            entity_map["power_entity"] = power_entity
            for heater in ("dhw_heater", "space_heater"):
                heater_id = registry.async_get_entity_id(
                    "binary_sensor", DOMAIN, f"{entry_id}_{heater}"
                )
                if heater_id:
                    entity_map[f"is_{heater}_active"] = heater_id

        voltage_entity = self._config_entry_data.get(CONF_VOLTAGE_ENTITY)
        if voltage_entity:
            entity_map["voltage_entity"] = voltage_entity

        # Rehydrate each COP service
        for cop_key, service in self._cop_services.items():
            accepted_states: set[str] | None = None
            if service.expected_mode:
                accepted_states = get_accepted_operation_states(service.expected_mode)

            try:
                measurements = await async_replay_cop_history(
                    hass=self._hass,
                    entity_ids=entity_map,
                    measurement_builder=service.build_measurement,
                    window=COP_MEASUREMENTS_PERIOD,
                    measurement_interval=COP_MEASUREMENTS_INTERVAL,
                    max_measurements=COP_MEASUREMENTS_HISTORY_SIZE,
                    accepted_operation_states=accepted_states,
                    is_three_phase=self._is_three_phase,
                )
                if measurements:
                    service.preload_measurements(measurements)
                    _LOGGER.debug(
                        "Rehydrated %d COP measurements for %s",
                        len(measurements),
                        cop_key,
                    )
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Failed to rehydrate COP for %s", cop_key, exc_info=True)

    def _update_timing(self, data: dict[str, Any]) -> None:
        """Update compressor timing and inject into data."""
        # Primary compressor
        self._primary_timing.update(data.get("compressor_frequency"))
        timing = self._primary_timing.get_timing()
        data["compressor_cycle_time"] = timing.cycle_time
        data["compressor_runtime"] = timing.runtime
        data["compressor_resttime"] = timing.resttime

        # Secondary compressor
        if self._secondary_timing is not None:
            self._secondary_timing.update(data.get("secondary_compressor_frequency"))
            sec_timing = self._secondary_timing.get_timing()
            data["secondary_compressor_cycle_time"] = sec_timing.cycle_time
            data["secondary_compressor_runtime"] = sec_timing.runtime
            data["secondary_compressor_resttime"] = sec_timing.resttime

    def _update_refrigerant(self, data: dict[str, Any]) -> None:
        """Feed the refrigerant monitor and inject its verdict into data."""
        monitor = self._refrigerant_monitor
        if monitor is None:
            return

        refrigerant_input = RefrigerantInput(
            operation_mode=resolve_operation_mode(data.get("operation_state")),
            compressor_frequency=data.get("compressor_frequency"),
            gas_temp=data.get("compressor_tg_gas_temp"),
            evaporator_temp=data.get("compressor_te_evaporator_temp"),
            outdoor_expansion_valve=data.get(
                "compressor_evo_outdoor_expansion_valve_opening"
            ),
            outdoor_temp=data.get("outdoor_temp"),
            data_reliable=self.defrost_guard.is_data_reliable,
        )

        flushed = monitor.update(refrigerant_input)
        status = monitor.get_status()
        self._refrigerant_status = status

        if status.baseline is not None and not self._refrigerant_baseline_seen:
            self._refrigerant_baseline_seen = True
            self._warn_if_baseline_off_band(status.baseline)

        data["refrigerant_charge_status"] = status.status
        data["refrigerant_charge_superheat_delta"] = status.superheat_delta
        data["refrigerant_charge_exv_delta"] = status.exv_delta
        data["refrigerant_charge_evaporation_temp_delta"] = (
            status.evaporation_temp_delta
        )
        data["refrigerant_charge_baseline_days"] = (
            status.baseline.days if status.baseline else None
        )
        data["refrigerant_charge_valid_days"] = status.valid_days
        data["refrigerant_charge_alert_streak"] = status.alert_streak
        data["refrigerant_charge_last_valid_day"] = (
            status.last_valid_day.isoformat() if status.last_valid_day else None
        )
        data["refrigerant_charge_days_since_valid_data"] = status.days_since_valid_data

        # A daily flush changed the persisted state — schedule a debounced save.
        if flushed and self._refrigerant_store is not None:
            self._refrigerant_store.async_delay_save(
                monitor.serialize, REFRIGERANT_SAVE_DELAY_S
            )

    def _warn_if_baseline_off_band(self, baseline: RefrigerantBaseline) -> None:
        """Log a diagnostic warning if a frozen baseline is outside its model band."""
        band = self._refrigerant_observed_band
        if band is None:
            return
        low, high = band
        if not (low <= baseline.superheat <= high):
            _LOGGER.warning(
                "Refrigerant baseline gas-line superheat %.1f K is outside the "
                "expected model band [%.1f, %.1f] K. This may indicate profile "
                "misdetection, a faulty Tg/Te sensor, or a multi-unit HC-A(16/64)MB "
                "topology where Tg (indoor block) and Te/EVO (per-cycle outdoor "
                "block) describe different refrigerant circuits. Detection still "
                "works (thresholds are relative to this baseline); diagnostic only.",
                baseline.superheat,
                low,
                high,
            )

    @property
    def refrigerant_status(self) -> RefrigerantStatus | None:
        """Return the latest refrigerant verdict (None until first computed)."""
        return self._refrigerant_status

    async def async_restore_refrigerant(self) -> None:
        """Load persisted refrigerant state from the Store into the monitor."""
        await self._async_restore_events()
        if self._refrigerant_monitor is None or self._refrigerant_store is None:
            return
        try:
            state = await self._refrigerant_store.async_load()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Failed to load refrigerant state", exc_info=True)
            return
        if state:
            try:
                self._refrigerant_monitor.restore(state)
            except ValueError:
                _LOGGER.warning(
                    "Discarding corrupt refrigerant detector snapshot; "
                    "the detector restarts in learning mode",
                    exc_info=True,
                )
            else:
                # A restored baseline is not "just frozen": pre-seed the flag so
                # the freeze-time off-band check does not fire on it.
                self._refrigerant_baseline_seen = (
                    self._refrigerant_monitor.get_status().baseline is not None
                )

    async def async_reset_refrigerant(self, source: str) -> None:
        """Clear the monitor, delete its persisted state and count the reset."""
        if self._refrigerant_monitor is not None:
            self._refrigerant_monitor.reset()
            self._refrigerant_status = None
            self._refrigerant_baseline_seen = False
            self._refrigerant_resets[source] = (
                self._refrigerant_resets.get(source, 0) + 1
            )
            self._refrigerant_last_reset = self._clock.now().date()
        if self._refrigerant_store is not None:
            await self._refrigerant_store.async_remove()
        if self._events_store is not None:
            await self._events_store.async_save(self._serialize_events())

    @property
    def refrigerant_resets(self) -> dict[str, int]:
        """Return the number of baseline resets per source."""
        return dict(self._refrigerant_resets)

    @property
    def refrigerant_days_since_reset(self) -> int | None:
        """Return the days elapsed since the last reset, None if never reset."""
        if self._refrigerant_last_reset is None:
            return None
        return max(0, (self._clock.now().date() - self._refrigerant_last_reset).days)

    def _serialize_events(self) -> dict[str, Any]:
        """Serialize the reset counters for their Store."""
        return {
            "refrigerant_resets": dict(self._refrigerant_resets),
            "refrigerant_last_reset": (
                self._refrigerant_last_reset.isoformat()
                if self._refrigerant_last_reset
                else None
            ),
        }

    async def _async_restore_events(self) -> None:
        """Load the reset counters; a missing or corrupt Store starts at zero."""
        if self._events_store is None:
            return
        try:
            state = await self._events_store.async_load()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Failed to load maintenance events", exc_info=True)
            return
        if not isinstance(state, dict):
            return
        resets = state.get("refrigerant_resets")
        if isinstance(resets, dict):
            for source in self._refrigerant_resets:
                count = resets.get(source)
                if isinstance(count, int) and count >= 0:
                    self._refrigerant_resets[source] = count
        last_reset = state.get("refrigerant_last_reset")
        if isinstance(last_reset, str):
            try:
                self._refrigerant_last_reset = date.fromisoformat(last_reset)
            except ValueError:
                self._refrigerant_last_reset = None

    async def async_flush_refrigerant(self) -> None:
        """Persist the current refrigerant state immediately (e.g. on unload)."""
        if (
            self._refrigerant_monitor is not None
            and self._refrigerant_store is not None
        ):
            await self._refrigerant_store.async_save(
                self._refrigerant_monitor.serialize()
            )

    def _update_cycling(self, data: dict[str, Any]) -> None:
        """Feed the cycling monitor and inject its verdict into data."""
        monitor = self._cycling_monitor
        if monitor is None:
            return

        operation_state = data.get("operation_state")
        secondary_frequency = (
            data.get("secondary_compressor_frequency")
            if self._supports_secondary_compressor
            else None
        )
        cycling_input = CyclingInput(
            operation_mode=resolve_cycling_regime(operation_state),
            compressor_running=data.get("is_compressor_running"),
            data_reliable=self.defrost_guard.is_data_reliable,
            thermo_off=(
                operation_state == "operation_state_heat_thermo_off"
                if operation_state is not None
                else None
            ),
            water_inlet_temp=self._get_temperature(
                data, CONF_WATER_INLET_TEMP_ENTITY, "water_inlet_temp"
            ),
            water_outlet_temp=self._get_temperature(
                data, CONF_WATER_OUTLET_TEMP_ENTITY, "water_outlet_temp"
            ),
            water_target_temp=data.get("water_target_temp"),
            water_flow=data.get("water_flow"),
            compressor_frequency=data.get("compressor_frequency"),
            secondary_compressor_running=(
                secondary_frequency > 0 if secondary_frequency is not None else None
            ),
        )

        flushed = monitor.update(cycling_input)
        status = monitor.get_status()
        self._cycling_status = status

        data["compressor_cycling_status"] = status.status
        data["compressor_cycling_cycles_today"] = status.cycles_today
        data["compressor_cycling_peak_starts"] = status.peak_starts_today
        data["compressor_cycling_median_period"] = status.median_period_today
        data["compressor_cycling_median_run"] = status.median_run_today
        data["compressor_cycling_valid_days"] = status.valid_days
        data["compressor_cycling_alert_streak"] = status.alert_streak
        data["compressor_cycling_last_valid_day"] = (
            status.last_valid_day.isoformat() if status.last_valid_day else None
        )
        data["compressor_cycling_days_since_valid_day"] = status.days_since_valid_day
        # Heat balance behind the verdict (#512), None until a day is measured.
        diagnosis = status.diagnosis
        data["compressor_cycling_output_kw"] = (
            round(diagnosis.output_kw, 2) if diagnosis else None
        )
        data["compressor_cycling_absorbed_kw"] = (
            round(diagnosis.absorbed_kw, 2) if diagnosis else None
        )
        data["compressor_cycling_loop_volume_l"] = (
            round(diagnosis.loop_volume_l) if diagnosis else None
        )

        # A daily flush changed the persisted state - schedule a debounced save.
        if flushed and self._cycling_store is not None:
            self._cycling_store.async_delay_save(
                monitor.serialize, CYCLING_SAVE_DELAY_S
            )

    @property
    def cycling_status(self) -> CyclingStatus | None:
        """Return the latest cycling verdict (None until first computed)."""
        return self._cycling_status

    async def async_restore_cycling(self) -> None:
        """Load persisted cycling state from the Store into the monitor."""
        if self._cycling_monitor is None or self._cycling_store is None:
            return
        try:
            state = await self._cycling_store.async_load()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Failed to load cycling state", exc_info=True)
            return
        if state:
            try:
                self._cycling_monitor.restore(state)
            except ValueError:
                _LOGGER.warning(
                    "Discarding corrupt cycling detector snapshot; "
                    "the detector restarts in learning mode",
                    exc_info=True,
                )

    async def async_flush_cycling(self) -> None:
        """Persist the current cycling state immediately (e.g. on unload)."""
        if self._cycling_monitor is not None and self._cycling_store is not None:
            await self._cycling_store.async_save(self._cycling_monitor.serialize())

    async def async_rehydrate_timing(self) -> None:
        """Replay Recorder data to rebuild compressor timing history."""
        if self._hass is None:
            return

        from datetime import timedelta  # noqa: PLC0415

        from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

        from ..adapters.storage.recorder_rehydrate import (  # noqa: PLC0415
            async_replay_compressor_states,
        )

        LOOKBACK = timedelta(hours=TIMING_REHYDRATE_LOOKBACK_H)
        registry = er.async_get(self._hass)
        entry_id = self._config_entry.entry_id

        # Primary compressor
        entity_id = registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{entry_id}_compressor_running"
        )
        if entity_id:
            try:
                states = await async_replay_compressor_states(
                    hass=self._hass,
                    entity_id=entity_id,
                    window=LOOKBACK,
                    max_states=TIMING_REHYDRATE_MAX_STATES,
                )
                if states:
                    self._primary_timing.preload_states(states)
                    _LOGGER.debug("Rehydrated %d compressor timing states", len(states))
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    "Failed to rehydrate primary compressor timing", exc_info=True
                )

        # Secondary compressor
        if self._secondary_timing is not None:
            entity_id = registry.async_get_entity_id(
                "binary_sensor",
                DOMAIN,
                f"{entry_id}_secondary_compressor_running",
            )
            if entity_id:
                try:
                    states = await async_replay_compressor_states(
                        hass=self._hass,
                        entity_id=entity_id,
                        window=LOOKBACK,
                        max_states=TIMING_REHYDRATE_MAX_STATES,
                    )
                    if states:
                        self._secondary_timing.preload_states(states)
                        _LOGGER.debug(
                            "Rehydrated %d secondary compressor timing states",
                            len(states),
                        )
                except Exception:  # noqa: BLE001
                    _LOGGER.debug(
                        "Failed to rehydrate secondary compressor timing",
                        exc_info=True,
                    )
