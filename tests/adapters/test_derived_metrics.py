"""Tests for DerivedMetricsAdapter."""

from datetime import timedelta
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.hitachi_yutaki.adapters.derived_metrics import (
    DerivedMetricsAdapter,
)
from custom_components.hitachi_yutaki.const import (
    DEFAULT_SCAN_INTERVAL,
    RESET_SOURCE_BUTTON,
    RESET_SOURCE_SERVICED,
)
from custom_components.hitachi_yutaki.domain.models.refrigerant import (
    RefrigerantBaseline,
    RefrigerantStatus,
)
from custom_components.hitachi_yutaki.domain.services.electrical import (
    POWER_FACTOR,
    VOLTAGE_SINGLE_PHASE,
)
from custom_components.hitachi_yutaki.domain.services.electrical_energy import (
    ENERGY_GAP_TOLERANCE_INTERVALS,
    ENERGY_GAP_TOLERANCE_MIN_S,
)
from tests.domain.clock import FakeClock


def _sample_data(**overrides) -> dict:
    """Create a sample coordinator data dict with thermal-relevant keys."""
    data = {
        "is_available": True,
        "outdoor_temp": 5.0,
        "water_inlet_temp": 30.0,
        "water_outlet_temp": 35.0,
        "water_flow": 12.0,
        "compressor_frequency": 65.0,
        "compressor_current": 8.5,
        "unit_mode": 1,
        "operation_state": "operation_state_heat_thermo_on",
    }
    data.update(overrides)
    return data


def _make_adapter(
    *,
    has_cooling: bool = False,
    has_dhw: bool = False,
    has_pool: bool = False,
    supports_secondary_compressor: bool = False,
    supports_extended_compressor_sensors: bool = False,
    refrigerant_detection_enabled: bool = True,
) -> DerivedMetricsAdapter:
    """Create a minimal adapter for testing."""
    config_entry = MagicMock()
    config_entry.data = {}
    return DerivedMetricsAdapter(
        hass=None,
        config_entry=config_entry,
        power_supply="single",
        has_cooling=has_cooling,
        has_dhw=has_dhw,
        has_pool=has_pool,
        supports_secondary_compressor=supports_secondary_compressor,
        supports_extended_compressor_sensors=supports_extended_compressor_sensors,
        refrigerant_detection_enabled=refrigerant_detection_enabled,
    )


class TestThermalPower:
    """Tests for thermal power enrichment."""

    def test_heating_power_injected(self):
        """Thermal heating power is computed and injected into data dict."""
        adapter = _make_adapter()
        data = _sample_data()
        adapter.update(data)
        assert "thermal_power_heating" in data
        assert data["thermal_power_heating"] > 0

    def test_cooling_power_zero_when_heating(self):
        """Cooling power is 0 when outlet > inlet (heating mode)."""
        adapter = _make_adapter(has_cooling=True)
        data = _sample_data(water_outlet_temp=35.0, water_inlet_temp=30.0)
        adapter.update(data)
        assert data["thermal_power_cooling"] == 0

    def test_missing_flow_produces_zero_power(self):
        """Without water flow, thermal power should be 0."""
        adapter = _make_adapter()
        data = _sample_data(water_flow=None)
        adapter.update(data)
        assert data["thermal_power_heating"] == 0

    def test_cooling_sensors_only_with_has_cooling(self):
        """Cooling data keys should only be present when has_cooling=True."""
        adapter_no_cool = _make_adapter(has_cooling=False)
        data1 = _sample_data()
        adapter_no_cool.update(data1)
        assert "thermal_power_cooling" not in data1

        adapter_cool = _make_adapter(has_cooling=True)
        data2 = _sample_data()
        adapter_cool.update(data2)
        assert "thermal_power_cooling" in data2


class TestCoordinatorIntegration:
    """Tests for adapter integration with coordinator data flow."""

    def test_update_enriches_data_in_place(self):
        """update() mutates the data dict — no return value needed."""
        adapter = _make_adapter()
        data = _sample_data()
        original_keys = set(data.keys())
        adapter.update(data)
        assert set(data.keys()) > original_keys
        assert data["outdoor_temp"] == 5.0

    def test_update_with_missing_data_does_not_crash(self):
        """update() handles missing keys gracefully."""
        adapter = _make_adapter()
        data = {"is_available": True}
        adapter.update(data)
        assert data["thermal_power_heating"] == 0


class TestThermalEnergyRestore:
    """Tests for thermal energy state restoration."""

    def test_restore_heating_total(self):
        """restore_thermal_energy restores total heating energy."""
        adapter = _make_adapter()
        adapter.restore_thermal_energy("thermal_energy_heating_total", 42.5)
        data = _sample_data()
        adapter.update(data)
        assert data["thermal_energy_heating_total"] >= 42.5

    def test_restore_unknown_key_is_noop(self):
        """Unknown key does not crash."""
        adapter = _make_adapter()
        adapter.restore_thermal_energy("unknown_key", 100.0)  # should not raise


class TestCOP:
    """Tests for COP computation enrichment."""

    def test_cop_heating_key_injected(self):
        """COP heating keys are always present after update."""
        adapter = _make_adapter()
        data = _sample_data()
        adapter.update(data)
        assert "cop_heating" in data
        assert "cop_heating_quality" in data
        assert "cop_heating_measurements" in data
        assert "cop_heating_time_span_minutes" in data

    def test_cop_none_when_compressor_off(self):
        """COP is None when compressor is not running."""
        adapter = _make_adapter()
        data = _sample_data(compressor_frequency=0)
        adapter.update(data)
        assert data["cop_heating"] is None

    def test_electrical_power_injected(self):
        """Electrical power is computed and injected into data dict."""
        adapter = _make_adapter()
        data = _sample_data(compressor_current=8.5)
        adapter.update(data)
        assert "electrical_power" in data
        assert data["electrical_power"] > 0

    def test_electrical_power_zero_when_no_current(self):
        """Electrical power is 0 when compressor current is 0."""
        adapter = _make_adapter()
        data = _sample_data(compressor_current=0)
        adapter.update(data)
        assert data["electrical_power"] == 0

    def test_cop_cooling_only_with_has_cooling(self):
        """COP cooling keys are present only when has_cooling=True."""
        adapter_no = _make_adapter(has_cooling=False)
        data1 = _sample_data()
        adapter_no.update(data1)
        assert "cop_cooling" not in data1

        adapter_yes = _make_adapter(has_cooling=True)
        data2 = _sample_data()
        adapter_yes.update(data2)
        assert "cop_cooling" in data2

    def test_cop_dhw_only_with_has_dhw(self):
        """COP DHW keys are present only when has_dhw=True."""
        adapter_no = _make_adapter(has_dhw=False)
        data1 = _sample_data()
        adapter_no.update(data1)
        assert "cop_dhw" not in data1

        adapter_yes = _make_adapter(has_dhw=True)
        data2 = _sample_data()
        adapter_yes.update(data2)
        assert "cop_dhw" in data2

    def test_cop_pool_only_with_has_pool(self):
        """COP pool keys are present only when has_pool=True."""
        adapter_no = _make_adapter(has_pool=False)
        data1 = _sample_data()
        adapter_no.update(data1)
        assert "cop_pool" not in data1

        adapter_yes = _make_adapter(has_pool=True)
        data2 = _sample_data()
        adapter_yes.update(data2)
        assert "cop_pool" in data2

    @pytest.mark.parametrize("unit_mode", [0, 1, 2])
    def test_cop_uses_operation_state_independently_of_unit_mode(self, unit_mode):
        """Removing unused HVAC action keeps COP admission on operation_state."""
        adapter = _make_adapter(has_cooling=True)
        data = _sample_data(unit_mode=unit_mode)
        adapter.update(data)
        assert data["cop_heating_measurements"] == 1
        assert data["cop_cooling_measurements"] == 0

    def test_reinit_cop_services(self):
        """_init_cop_services replaces existing services."""
        adapter = _make_adapter(has_cooling=False)
        assert "cop_cooling" not in adapter._cop_services

        adapter._init_cop_services(has_cooling=True, has_dhw=False, has_pool=False)
        assert "cop_cooling" in adapter._cop_services


class TestTiming:
    """Tests for compressor timing enrichment."""

    def test_timing_keys_injected(self):
        """Timing keys are injected into data dict after update."""
        adapter = _make_adapter()
        data = _sample_data(compressor_frequency=65.0)
        adapter.update(data)
        assert "compressor_cycle_time" in data
        assert "compressor_runtime" in data
        assert "compressor_resttime" in data

    def test_secondary_timing_only_with_secondary_compressor(self):
        """Secondary timing keys are only present when supports_secondary_compressor=True."""
        adapter_no = _make_adapter(supports_secondary_compressor=False)
        data1 = _sample_data()
        adapter_no.update(data1)
        assert "secondary_compressor_cycle_time" not in data1

        adapter_yes = _make_adapter(supports_secondary_compressor=True)
        data2 = _sample_data()
        adapter_yes.update(data2)
        assert "secondary_compressor_cycle_time" in data2


class TestEnergyAndCost:
    """Tests for energy integration and cost accumulation.

    Energy (kWh) is integrated from electrical_power (kW) × dt.
    Cost (€) is delta_energy × price when a price entity is configured.
    """

    def test_electrical_energy_accumulated(self):
        """electrical_energy_consumed increases when compressor is running."""
        adapter = _make_adapter()
        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)
        # Simulate 5 seconds elapsed (within gap threshold)
        adapter._energy_accumulator._last_time -= 5
        data2 = _sample_data(compressor_current=8.5)
        adapter.update(data2)
        assert data2["electrical_energy_consumed"] > 0

    def test_electrical_energy_integrates_at_configured_scan_interval(self):
        """A poll spaced at the configured interval is integrated in full (#403).

        The gap tolerance used to be hard-coded to 2 × DEFAULT_SCAN_INTERVAL
        (10 s) while the coordinator polls at the configured interval, so any
        install polling slower than 10 s silently dropped every increment.
        """
        config_entry = MagicMock()
        config_entry.data = {"scan_interval": 20}
        adapter = DerivedMetricsAdapter(
            hass=None, config_entry=config_entry, power_supply="single"
        )
        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)
        power_kw = data1["electrical_power"]

        adapter._energy_accumulator._last_time -= 20
        data2 = _sample_data(compressor_current=8.5)
        adapter.update(data2)

        expected = round(power_kw * 20 / 3600, 3)
        assert data2["electrical_energy_consumed"] == expected
        assert expected > 0

    def test_electrical_energy_clamps_long_gap(self):
        """A gap beyond the tolerance contributes at most the clamped amount.

        A gateway outage must not integrate the stale power over the whole
        outage, but the poll that ends it must not be dropped either.
        """
        config_entry = MagicMock()
        config_entry.data = {"scan_interval": 20}
        adapter = DerivedMetricsAdapter(
            hass=None, config_entry=config_entry, power_supply="single"
        )
        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)
        power_kw = data1["electrical_power"]

        adapter._energy_accumulator._last_time -= 3600  # one hour without a poll
        data2 = _sample_data(compressor_current=8.5)
        adapter.update(data2)

        max_gap = 20 * ENERGY_GAP_TOLERANCE_INTERVALS  # 60 s, above the floor
        expected = round(power_kw * max_gap / 3600, 3)
        assert data2["electrical_energy_consumed"] == expected

    def test_electrical_energy_default_scan_interval_uses_floor(self):
        """At the default 5 s interval the 30 s floor wins over 3 x 5 s.

        The gap between polls is the interval plus the Modbus read time, and
        fleet telemetry shows reads of 10-12 s on some gateways, so 15 s would
        still clamp real increments at the default interval.
        """
        adapter = _make_adapter()
        assert DEFAULT_SCAN_INTERVAL * ENERGY_GAP_TOLERANCE_INTERVALS < (
            ENERGY_GAP_TOLERANCE_MIN_S
        )
        assert adapter._energy_accumulator.max_gap == ENERGY_GAP_TOLERANCE_MIN_S

    def test_electrical_energy_slow_read_at_default_interval_not_clamped(self):
        """A 25 s gap at the default 5 s interval is integrated in full."""
        adapter = _make_adapter()
        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)
        power_kw = data1["electrical_power"]

        adapter._energy_accumulator._last_time -= 25
        data2 = _sample_data(compressor_current=8.5)
        adapter.update(data2)

        # rel: time.monotonic() keeps running between the two update() calls
        assert adapter._energy_accumulator.energy == pytest.approx(
            power_kw * 25 / 3600, rel=1e-3
        )

    def test_electrical_energy_gap_above_floor_clamped_at_default_interval(self):
        """A 50 s gap at the default 5 s interval contributes 30 s worth."""
        adapter = _make_adapter()
        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)
        power_kw = data1["electrical_power"]

        adapter._energy_accumulator._last_time -= 50
        data2 = _sample_data(compressor_current=8.5)
        adapter.update(data2)

        assert adapter._energy_accumulator.energy == pytest.approx(
            power_kw * ENERGY_GAP_TOLERANCE_MIN_S / 3600, rel=1e-3
        )

    def test_electrical_energy_tolerance_scales_above_floor(self):
        """Above the floor the tolerance follows 3 x the configured interval."""
        config_entry = MagicMock()
        config_entry.data = {"scan_interval": 60}
        adapter = DerivedMetricsAdapter(
            hass=None, config_entry=config_entry, power_supply="single"
        )
        assert (
            adapter._energy_accumulator.max_gap == 60 * ENERGY_GAP_TOLERANCE_INTERVALS
        )

    def test_electrical_energy_zero_when_compressor_off(self):
        """electrical_energy_consumed stays at 0 when compressor is off."""
        adapter = _make_adapter()
        data1 = _sample_data(compressor_current=0)
        adapter.update(data1)
        data2 = _sample_data(compressor_current=0)
        adapter.update(data2)
        assert data2["electrical_energy_consumed"] == 0

    def test_electricity_cost_not_injected_without_price_entity(self):
        """electricity_cost is not in data when no price entity configured."""
        adapter = _make_adapter()
        data = _sample_data(compressor_current=8.5)
        adapter.update(data)
        assert "electricity_cost" not in data

    def test_electricity_cost_accumulated_with_price_entity(self):
        """electricity_cost accumulates electrical_power * dt * price."""
        mock_hass = MagicMock()

        price_state = MagicMock()
        price_state.state = "0.18"

        config_entry = MagicMock()
        config_entry.data = {
            "electricity_price_entity": "sensor.price",
        }

        def states_get(entity_id):
            if entity_id == "sensor.price":
                return price_state
            return None  # no other external entities configured

        mock_hass.states.get = states_get

        adapter = DerivedMetricsAdapter(
            hass=mock_hass,
            config_entry=config_entry,
            power_supply="single",
        )

        # First update: sets baseline time
        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)
        assert data1["electricity_cost"] == 0

        # Simulate several 5-second cycles to accumulate visible cost
        # At 1.76 kW and 0.18 €/kWh, need enough cycles for cost > 0.005 (rounds to 0.01)
        # 0.005 / 0.18 = 0.028 kWh → 0.028 / 1.76 = 0.016h = 57s → ~12 cycles of 5s
        for _ in range(15):
            adapter._energy_accumulator._last_time -= 5
            data = _sample_data(compressor_current=8.5)
            adapter.update(data)

        assert data["electricity_cost"] > 0

    def test_electricity_cost_follows_energy_at_configured_scan_interval(self):
        """electricity_cost uses the same clamped delta as energy (#403)."""
        mock_hass = MagicMock()
        price_state = MagicMock()
        price_state.state = "0.20"
        mock_hass.states.get = lambda entity_id: (
            price_state if entity_id == "sensor.price" else None
        )
        config_entry = MagicMock()
        config_entry.data = {
            "electricity_price_entity": "sensor.price",
            "scan_interval": 30,
        }
        adapter = DerivedMetricsAdapter(
            hass=mock_hass, config_entry=config_entry, power_supply="single"
        )
        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)
        power_kw = data1["electrical_power"]

        # Twenty polls at the configured 30 s interval: 10 minutes of running
        for _ in range(20):
            adapter._energy_accumulator._last_time -= 30
            data = _sample_data(compressor_current=8.5)
            adapter.update(data)

        expected_kwh = power_kw * 20 * 30 / 3600
        assert data["electrical_energy_consumed"] == round(expected_kwh, 3)
        assert data["electricity_cost"] == round(expected_kwh * 0.20, 2)

    def test_electricity_cost_stalls_when_price_unavailable(self):
        """electricity_cost does not accumulate when price entity is unavailable."""
        mock_hass = MagicMock()

        price_state = MagicMock()
        price_state.state = "unavailable"

        config_entry = MagicMock()
        config_entry.data = {
            "electricity_price_entity": "sensor.price",
        }

        def states_get(entity_id):
            if entity_id == "sensor.price":
                return price_state
            return None

        mock_hass.states.get = states_get

        adapter = DerivedMetricsAdapter(
            hass=mock_hass,
            config_entry=config_entry,
            power_supply="single",
        )

        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)
        adapter._energy_accumulator._last_time -= 5
        data2 = _sample_data(compressor_current=8.5)
        adapter.update(data2)
        assert data2["electricity_cost"] == 0

    def test_electricity_cost_restore(self):
        """restore_electricity_cost restores the accumulated cost."""
        mock_hass = MagicMock()
        price_state = MagicMock()
        price_state.state = "0.18"

        config_entry = MagicMock()
        config_entry.data = {
            "electricity_price_entity": "sensor.price",
        }

        def states_get(entity_id):
            if entity_id == "sensor.price":
                return price_state
            return None

        mock_hass.states.get = states_get

        adapter = DerivedMetricsAdapter(
            hass=mock_hass,
            config_entry=config_entry,
            power_supply="single",
        )
        adapter.restore_electricity_cost(50.25)

        data = _sample_data(compressor_current=0)
        adapter.update(data)
        assert data["electricity_cost"] >= 50.25

    def test_gap_detection_skips_accumulation(self):
        """Cost is not accumulated when time gap exceeds 2x poll interval."""
        mock_hass = MagicMock()
        price_state = MagicMock()
        price_state.state = "0.18"

        config_entry = MagicMock()
        config_entry.data = {
            "electricity_price_entity": "sensor.price",
        }

        def states_get(entity_id):
            if entity_id == "sensor.price":
                return price_state
            return None

        mock_hass.states.get = states_get

        adapter = DerivedMetricsAdapter(
            hass=mock_hass,
            config_entry=config_entry,
            power_supply="single",
        )

        data1 = _sample_data(compressor_current=8.5)
        adapter.update(data1)

        # Simulate a long gap (60s >> 10s threshold)
        adapter._energy_accumulator._last_time = (
            adapter._energy_accumulator._last_time - 60
        )

        data2 = _sample_data(compressor_current=8.5)
        adapter.update(data2)
        assert data2["electricity_cost"] == 0

    def test_electrical_power_includes_secondary_compressor(self):
        """electrical_power sums primary + secondary compressor for S80."""
        adapter = _make_adapter(supports_secondary_compressor=True)
        data = _sample_data(
            compressor_current=8.5,
            secondary_compressor_current=6.0,
            secondary_compressor_frequency=50.0,
        )
        adapter.update(data)
        # Should be > primary-only power
        primary_only_adapter = _make_adapter(supports_secondary_compressor=False)
        primary_data = _sample_data(compressor_current=8.5)
        primary_only_adapter.update(primary_data)
        assert data["electrical_power"] > primary_data["electrical_power"]

    def test_cop_uses_precomputed_electrical_power(self):
        """COP service receives electrical_power pre-computed by adapter."""
        adapter = _make_adapter()
        data = _sample_data(compressor_current=8.5)
        adapter.update(data)
        # electrical_power should be in data and positive
        assert data["electrical_power"] > 0
        # COP keys should be present (uses the same electrical_power)
        assert "cop_heating" in data

    def test_s80_with_power_meter_does_not_double_count(self):
        """Regression #316: S80 + whole-unit power meter must not double-count.

        With ``power_entity`` configured, the meter reports total unit power.
        Summing two per-compressor calculator calls (both returning the same
        whole-unit value) yields ~2x the real power, halving COP.
        """
        mock_hass = MagicMock()

        power_state = MagicMock()
        power_state.state = "3000"  # 3000 W = 3 kW whole unit
        power_state.attributes = {"unit_of_measurement": "W"}

        config_entry = MagicMock()
        config_entry.data = {"power_entity": "sensor.unit_power"}

        def states_get(entity_id):
            if entity_id == "sensor.unit_power":
                return power_state
            return None

        mock_hass.states.get = states_get

        adapter = DerivedMetricsAdapter(
            hass=mock_hass,
            config_entry=config_entry,
            power_supply="single",
            supports_secondary_compressor=True,
        )

        data = _sample_data(
            compressor_current=8.5,
            secondary_compressor_current=6.0,
            secondary_compressor_frequency=50.0,
        )
        adapter.update(data)
        # measured whole-unit power is 3 kW; must NOT be ~6 kW
        assert data["electrical_power"] == 3.0

    def test_power_entity_read_when_current_is_zero(self):
        """Regression #403: an external power meter must be read at 0 A.

        The measured-power branch does not use the compressor current, so a
        unit reporting 0 A (permanently on a Yutampo R32, or simply at standby)
        must still report the meter value.
        """
        mock_hass = MagicMock()

        power_state = MagicMock()
        power_state.state = "749"  # 749 W measured while the compressor runs
        power_state.attributes = {"unit_of_measurement": "W"}

        config_entry = MagicMock()
        config_entry.data = {"power_entity": "sensor.unit_power"}

        mock_hass.states.get = lambda entity_id: (
            power_state if entity_id == "sensor.unit_power" else None
        )

        adapter = DerivedMetricsAdapter(
            hass=mock_hass,
            config_entry=config_entry,
            power_supply="single",
        )

        data = _sample_data(compressor_current=0, compressor_frequency=0)
        adapter.update(data)
        assert data["electrical_power"] == 0.749

    def test_power_entity_read_when_current_is_missing(self):
        """Regression #403: same, when the register is absent from the payload."""
        mock_hass = MagicMock()

        power_state = MagicMock()
        power_state.state = "0.059"
        power_state.attributes = {"unit_of_measurement": "kW"}

        config_entry = MagicMock()
        config_entry.data = {"power_entity": "sensor.unit_power"}

        mock_hass.states.get = lambda entity_id: (
            power_state if entity_id == "sensor.unit_power" else None
        )

        adapter = DerivedMetricsAdapter(
            hass=mock_hass,
            config_entry=config_entry,
            power_supply="single",
        )

        data = _sample_data()
        data.pop("compressor_current")
        adapter.update(data)
        assert data["electrical_power"] == 0.059

    def test_s80_ixu_estimate_matches_summed_current(self):
        """S80 I×U estimate is unchanged: U×(I1+I2) == U×I1 + U×I2.

        Guards the refactor that calls the calculator once with the summed
        current instead of twice.
        """
        adapter = _make_adapter(supports_secondary_compressor=True)
        data = _sample_data(
            compressor_current=8.5,
            secondary_compressor_current=6.0,
            secondary_compressor_frequency=50.0,
        )
        adapter.update(data)
        expected = round((VOLTAGE_SINGLE_PHASE * (8.5 + 6.0) * POWER_FACTOR) / 1000, 3)
        assert data["electrical_power"] == expected


def _adapter_with_states(entry_data: dict, states: dict) -> DerivedMetricsAdapter:
    """Build an adapter whose HA states are served from ``states``."""
    hass = MagicMock()
    hass.states.get = states.get
    config_entry = MagicMock()
    config_entry.data = entry_data
    return DerivedMetricsAdapter(
        hass=hass, config_entry=config_entry, power_supply="single"
    )


def _state(value: str, unit: str | None = None) -> MagicMock:
    state = MagicMock()
    state.state = value
    state.attributes = {"unit_of_measurement": unit} if unit else {}
    return state


_ESTIMATE_10A_DEFAULT_V = round(VOLTAGE_SINGLE_PHASE * 10.0 * POWER_FACTOR / 1000, 3)


class TestValueSources:
    """Each point says which input produced the values telemetry cannot tell apart."""

    def test_estimate_without_meter(self):
        """No meter configured: the I×U estimate."""
        data = _sample_data()
        _make_adapter().update(data)
        assert data["electrical_power_source"] == "estimated"

    def test_meter_reading(self):
        """A configured, available meter is the source."""
        adapter = _adapter_with_states(
            {"power_entity": "sensor.meter"}, {"sensor.meter": _state("2600", "W")}
        )
        data = _sample_data()
        adapter.update(data)
        assert data["electrical_power"] == 2.6
        assert data["electrical_power_source"] == "measured"

    @pytest.mark.parametrize(
        "states",
        [
            pytest.param(
                {"sensor.meter": _state("unavailable", "W")}, id="unavailable"
            ),
            pytest.param({"sensor.meter": _state("n/a", "W")}, id="non-numeric"),
            pytest.param({"sensor.meter": _state("2600")}, id="no-unit"),
            pytest.param({}, id="entity-missing"),
        ],
    )
    def test_unreadable_meter_falls_back_to_estimate(self, states):
        """An unreadable meter falls back to the estimate, and says so."""
        adapter = _adapter_with_states({"power_entity": "sensor.meter"}, states)
        data = _sample_data(compressor_current=10.0)
        adapter.update(data)
        assert data["electrical_power"] == _ESTIMATE_10A_DEFAULT_V
        assert data["electrical_power_source"] == "estimated"
        assert data["voltage_source"] == "default"

    def test_meter_reading_uses_no_voltage(self):
        """A meter reading involves no voltage, even with a voltage entity."""
        adapter = _adapter_with_states(
            {"power_entity": "sensor.meter", "voltage_entity": "sensor.voltage"},
            {"sensor.meter": _state("2600", "W"), "sensor.voltage": _state("240")},
        )
        data = _sample_data()
        adapter.update(data)
        assert data["electrical_power_source"] == "measured"
        assert data["voltage_source"] == "none"

    def test_readable_voltage_entity_is_measured(self):
        """A readable voltage entity feeds the estimate."""
        adapter = _adapter_with_states(
            {"voltage_entity": "sensor.voltage"}, {"sensor.voltage": _state("240")}
        )
        data = _sample_data(compressor_current=10.0)
        adapter.update(data)
        assert data["electrical_power"] == round(240.0 * 10.0 * POWER_FACTOR / 1000, 3)
        assert data["electrical_power_source"] == "estimated"
        assert data["voltage_source"] == "measured"

    def test_unavailable_voltage_entity_falls_back_to_default(self):
        """An unavailable voltage entity falls back to the default voltage."""
        adapter = _adapter_with_states(
            {"voltage_entity": "sensor.voltage"},
            {"sensor.voltage": _state("unavailable")},
        )
        data = _sample_data(compressor_current=10.0)
        adapter.update(data)
        assert data["electrical_power"] == _ESTIMATE_10A_DEFAULT_V
        assert data["electrical_power_source"] == "estimated"
        assert data["voltage_source"] == "default"

    def test_secondary_compressor_alone_is_estimated(self):
        """No primary current, running secondary: estimated from the secondary."""
        adapter = _make_adapter(supports_secondary_compressor=True)
        data = _sample_data(
            secondary_compressor_current=10.0, secondary_compressor_frequency=50.0
        )
        data.pop("compressor_current")
        adapter.update(data)
        assert data["electrical_power"] == _ESTIMATE_10A_DEFAULT_V
        assert data["electrical_power_source"] == "estimated"
        assert data["voltage_source"] == "default"

    def test_no_meter_no_current(self):
        """Neither a meter nor a current reading: no source."""
        data = _sample_data()
        data.pop("compressor_current")
        _make_adapter().update(data)
        assert data["electrical_power"] == 0.0
        assert data["electrical_power_source"] == "none"
        assert data["voltage_source"] == "none"

    def test_water_temperature_sources(self):
        """External entity when it reads, gateway when it does not."""
        adapter = _adapter_with_states(
            {
                "water_inlet_temp_entity": "sensor.inlet",
                "water_outlet_temp_entity": "sensor.outlet",
            },
            {"sensor.inlet": _state("31.0"), "sensor.outlet": _state("unknown")},
        )
        data = _sample_data()
        adapter.update(data)
        assert data["water_inlet_temp_source"] == "external"
        assert data["water_outlet_temp_source"] == "gateway"

    def test_water_temperature_source_none(self):
        """No external entity and no gateway reading."""
        data = _sample_data(water_inlet_temp=None)
        _make_adapter().update(data)
        assert data["water_inlet_temp_source"] == "none"
        assert data["water_outlet_temp_source"] == "gateway"

    def test_water_temperature_sources_none_during_defrost(self):
        """The defrost guard discards the temperatures: they fed nothing."""
        adapter = _adapter_with_states(
            {"water_inlet_temp_entity": "sensor.inlet"},
            {"sensor.inlet": _state("31.0")},
        )
        data = _sample_data()
        adapter.update(data)
        assert data["water_inlet_temp_source"] == "external"

        data = _sample_data(is_defrosting=True)
        adapter.update(data)
        assert not adapter.defrost_guard.is_data_reliable
        assert data["water_inlet_temp_source"] == "none"
        assert data["water_outlet_temp_source"] == "none"
        # The gateway readings themselves are untouched.
        assert data["water_inlet_temp"] == 30.0


class TestRestoreRefrigerantGuard:
    """The restore path tolerates a corrupt persisted snapshot."""

    async def test_corrupt_snapshot_is_discarded_without_raising(self):
        """A malformed Store payload is discarded; the monitor stays empty."""
        adapter = _make_adapter(supports_extended_compressor_sensors=True)
        # The adapter has a monitor but no Store (hass is None in tests): inject a
        # Store mock returning a structurally invalid snapshot.
        store = MagicMock()
        store.async_load = AsyncMock(return_value={"baseline": {"bogus": 1}})
        adapter._refrigerant_store = store

        # Must not raise even though restore() rejects the payload.
        await adapter.async_restore_refrigerant()

        status = adapter._refrigerant_monitor.get_status()
        assert status.valid_days == 0
        assert status.alert_streak == 0


class TestRefrigerantDetectionGate:
    """Consent gate: the monitor is only built when detection is enabled."""

    def test_no_monitor_when_detection_disabled(self):
        """Capability present but consent off: no monitor, no verdict."""
        adapter = _make_adapter(
            supports_extended_compressor_sensors=True,
            refrigerant_detection_enabled=False,
        )
        assert adapter._refrigerant_monitor is None
        assert adapter._refrigerant_store is None

        adapter.update(_sample_data())

        assert adapter.refrigerant_status is None
        assert adapter._refrigerant_status is None

    def test_monitor_built_when_detection_enabled(self):
        """Capability present and consent on: monitor is built."""
        adapter = _make_adapter(
            supports_extended_compressor_sensors=True,
            refrigerant_detection_enabled=True,
        )
        assert adapter._refrigerant_monitor is not None


def _baseline(superheat: float) -> RefrigerantBaseline:
    """Build a frozen baseline with the given gas-line superheat (K)."""
    return RefrigerantBaseline(
        superheat=superheat,
        evaporation_temp=-5.0,
        exv=40.0,
        outdoor_temp=7.0,
        days=14,
    )


class TestBaselineOffBandWarning:
    """A frozen baseline outside the model's observed band logs a warning."""

    def test_warns_when_baseline_outside_band(self, caplog):
        """A superheat beyond the observed band triggers a diagnostic warning."""
        adapter = DerivedMetricsAdapter(
            hass=None,
            config_entry=_make_config_entry(),
            power_supply="single",
            supports_extended_compressor_sensors=True,
            superheat_plausible_range=(-10.0, 80.0),
            superheat_observed_band=(25.0, 51.0),
        )
        with caplog.at_level(logging.WARNING):
            adapter._warn_if_baseline_off_band(_baseline(60.0))
        assert "outside the expected model band" in caplog.text

    def test_no_warning_when_baseline_inside_band(self, caplog):
        """A superheat inside the observed band logs nothing."""
        adapter = DerivedMetricsAdapter(
            hass=None,
            config_entry=_make_config_entry(),
            power_supply="single",
            supports_extended_compressor_sensors=True,
            superheat_plausible_range=(-10.0, 80.0),
            superheat_observed_band=(25.0, 51.0),
        )
        with caplog.at_level(logging.WARNING):
            adapter._warn_if_baseline_off_band(_baseline(44.0))
        assert caplog.text == ""

    def test_no_warning_when_band_is_none(self, caplog):
        """With no observed band (e.g. Yutaki M), the check is disabled."""
        adapter = DerivedMetricsAdapter(
            hass=None,
            config_entry=_make_config_entry(),
            power_supply="single",
            supports_extended_compressor_sensors=True,
            superheat_plausible_range=(-10.0, 80.0),
            superheat_observed_band=None,
        )
        with caplog.at_level(logging.WARNING):
            adapter._warn_if_baseline_off_band(_baseline(200.0))
        assert caplog.text == ""


def _make_config_entry() -> MagicMock:
    """Return a config-entry mock with empty data (no Store in tests)."""
    config_entry = MagicMock()
    config_entry.data = {}
    return config_entry


def _make_extended_adapter() -> DerivedMetricsAdapter:
    """Build an extended-sensor adapter with the S profile bands."""
    return DerivedMetricsAdapter(
        hass=None,
        config_entry=_make_config_entry(),
        power_supply="single",
        supports_extended_compressor_sensors=True,
        superheat_plausible_range=(-10.0, 80.0),
        superheat_observed_band=(25.0, 51.0),
    )


def _off_band_status() -> RefrigerantStatus:
    """Return a verdict whose frozen baseline superheat (60 K) is off-band."""
    return RefrigerantStatus(
        status="ok",
        superheat_delta=None,
        exv_delta=None,
        evaporation_temp_delta=None,
        baseline=_baseline(60.0),
        valid_days=14,
        today_samples=0,
        alert_streak=0,
    )


def _off_band_warnings(caplog) -> list:
    """Return the captured off-band diagnostic warning records."""
    return [
        r for r in caplog.records if "outside the expected model band" in r.getMessage()
    ]


class TestBaselineSeenGuard:
    """Pin the _refrigerant_baseline_seen guard through the real update path.

    The pure band comparison is covered by TestBaselineOffBandWarning; these go
    through _update_refrigerant / async_restore_refrigerant / async_reset_refrigerant
    so a regression in the once-only / restore-silent / reset-re-arm wiring fails.
    """

    def test_warns_once_across_polls(self, caplog):
        """An off-band baseline warns on the poll it appears, never again."""
        adapter = _make_extended_adapter()
        monitor = MagicMock()
        monitor.update.return_value = False
        monitor.get_status.return_value = _off_band_status()
        adapter._refrigerant_monitor = monitor

        with caplog.at_level(logging.WARNING):
            adapter._update_refrigerant(_sample_data())
            adapter._update_refrigerant(_sample_data())

        assert len(_off_band_warnings(caplog)) == 1

    async def test_restored_off_band_baseline_stays_silent(self, caplog):
        """A baseline restored from persistence is not treated as just frozen."""
        adapter = _make_extended_adapter()
        state = {
            "baseline": {
                "superheat": 60.0,
                "evaporation_temp": -5.0,
                "exv": 40.0,
                "outdoor_temp": 7.0,
                "days": 14,
            },
            "alert_streak": 0,
            "aggregates": [],
        }
        store = MagicMock()
        store.async_load = AsyncMock(return_value=state)
        adapter._refrigerant_store = store

        await adapter.async_restore_refrigerant()
        # The restore success path pre-seeds the guard.
        assert adapter._refrigerant_baseline_seen is True

        with caplog.at_level(logging.WARNING):
            adapter._update_refrigerant(_sample_data())

        assert _off_band_warnings(caplog) == []

    async def test_reset_re_arms_the_guard(self, caplog):
        """A reset re-arms the guard, so a freshly frozen off-band baseline warns again."""
        adapter = _make_extended_adapter()
        monitor = MagicMock()
        monitor.update.return_value = False
        monitor.get_status.return_value = _off_band_status()
        adapter._refrigerant_monitor = monitor

        with caplog.at_level(logging.WARNING):
            adapter._update_refrigerant(_sample_data())  # warns once
            await adapter.async_reset_refrigerant(RESET_SOURCE_BUTTON)  # re-arms
            adapter._update_refrigerant(_sample_data())  # warns again

        assert len(_off_band_warnings(caplog)) == 2


class TestRefrigerantResetCounters:
    """Baseline resets are counted per source and survive the detector's reset."""

    @staticmethod
    def _adapter(hass, clock) -> DerivedMetricsAdapter:
        config_entry = _make_config_entry()
        config_entry.entry_id = "entry1"
        return DerivedMetricsAdapter(
            hass=hass,
            config_entry=config_entry,
            power_supply="single",
            supports_extended_compressor_sensors=True,
            superheat_plausible_range=(-10.0, 80.0),
            clock=clock,
        )

    async def test_resets_counted_per_source_and_restored(self, hass, hass_storage):
        """Counters and the reset date persist in their own Store."""
        clock = FakeClock()
        adapter = self._adapter(hass, clock)
        await adapter.async_restore_refrigerant()
        assert adapter.refrigerant_resets == {
            RESET_SOURCE_BUTTON: 0,
            RESET_SOURCE_SERVICED: 0,
        }
        assert adapter.refrigerant_days_since_reset is None

        await adapter.async_reset_refrigerant(RESET_SOURCE_BUTTON)
        await adapter.async_reset_refrigerant(RESET_SOURCE_SERVICED)
        await adapter.async_reset_refrigerant(RESET_SOURCE_SERVICED)
        assert "hitachi_yutaki_refrigerant_entry1" not in hass_storage
        assert "hitachi_yutaki_maintenance_events_entry1" in hass_storage

        clock.wall += timedelta(days=5)
        restored = self._adapter(hass, clock)
        await restored.async_restore_refrigerant()
        assert restored.refrigerant_resets == {
            RESET_SOURCE_BUTTON: 1,
            RESET_SOURCE_SERVICED: 2,
        }
        assert restored.refrigerant_days_since_reset == 5

    async def test_corrupt_events_store_starts_at_zero(self, hass, hass_storage):
        """A malformed events Store is ignored rather than breaking the restore."""
        hass_storage["hitachi_yutaki_maintenance_events_entry1"] = {
            "version": 1,
            "key": "hitachi_yutaki_maintenance_events_entry1",
            "data": {
                "refrigerant_resets": {"button": -3, "serviced": "x"},
                "refrigerant_last_reset": "not-a-date",
            },
        }
        adapter = self._adapter(hass, FakeClock())
        await adapter.async_restore_refrigerant()
        assert adapter.refrigerant_resets == {
            RESET_SOURCE_BUTTON: 0,
            RESET_SOURCE_SERVICED: 0,
        }
        assert adapter.refrigerant_days_since_reset is None


def test_detector_keys_sent_to_telemetry_are_frozen():
    """Pin the detector keys injected into coordinator.data.

    The telemetry collector forwards every key of ``coordinator.data`` and the
    Worker keeps any primitive value, so a key added here reaches the archive
    without review. Changing this set must come with an update of
    docs/reference/telemetry.md.
    """
    adapter = DerivedMetricsAdapter(
        hass=None,
        config_entry=_make_config_entry(),
        power_supply="single",
        supports_extended_compressor_sensors=True,
        superheat_plausible_range=(-10.0, 80.0),
        refrigerant_detection_enabled=True,
        cycling_detection_enabled=True,
        clock=FakeClock(),
    )
    data = _sample_data()
    adapter.update(data)
    detector_keys = {
        key
        for key in data
        if key.startswith(("refrigerant_charge_", "compressor_cycling_"))
    }
    assert detector_keys == {
        "refrigerant_charge_status",
        "refrigerant_charge_superheat_delta",
        "refrigerant_charge_exv_delta",
        "refrigerant_charge_evaporation_temp_delta",
        "refrigerant_charge_baseline_days",
        "refrigerant_charge_valid_days",
        "refrigerant_charge_alert_streak",
        "refrigerant_charge_last_valid_day",
        "refrigerant_charge_days_since_valid_data",
        "compressor_cycling_status",
        "compressor_cycling_cycles_today",
        "compressor_cycling_peak_starts",
        "compressor_cycling_median_period",
        "compressor_cycling_median_run",
        "compressor_cycling_valid_days",
        "compressor_cycling_output_kw",
        "compressor_cycling_absorbed_kw",
        "compressor_cycling_loop_volume_l",
        "compressor_cycling_alert_streak",
        "compressor_cycling_last_valid_day",
        "compressor_cycling_days_since_valid_day",
    }


def _cycling_replay(rest_state: str, cycles: int = 8) -> dict:
    """Replay real-shaped heating cycles and return the last coordinator data.

    Each cycle follows the shape seen on a real Yutaki S80: ``heat_thermo_on``
    25 s before the compressor starts, a 4 min run, ``rest_state`` 25 s before
    it stops, then a 5 min rest held in ``rest_state``.
    """
    clock = FakeClock()
    adapter = DerivedMetricsAdapter(
        hass=None,
        config_entry=_make_config_entry(),
        power_supply="single",
        cycling_detection_enabled=True,
        clock=clock,
    )

    def hold(state: str, running: bool, seconds: int) -> dict:
        data = {}
        for _ in range(seconds // 5):
            data = _sample_data(operation_state=state, is_compressor_running=running)
            adapter.update(data)
            clock.seconds += 5
            clock.wall += timedelta(seconds=5)
        return data

    data = {}
    for _ in range(cycles):
        hold("operation_state_heat_thermo_on", False, 25)
        hold("operation_state_heat_thermo_on", True, 215)
        hold(rest_state, True, 25)
        data = hold(rest_state, False, 275)
    return data


@pytest.mark.parametrize(
    "rest_state",
    ["operation_state_heat_thermo_off", "operation_state_heat_demand_off"],
)
def test_cycling_counts_heating_cycles_through_the_off_phase(rest_state):
    """Thermo-off and demand-off are the off half of a heating cycle.

    Resolving them as "not heating" broke the cycle chain at every stop, so
    the detector saw starts but never measured a period and stayed in
    ``learning`` forever.
    """
    data = _cycling_replay(rest_state)

    # 8 starts, the first one opens the chain: 7 measured periods of 9 min.
    assert data["compressor_cycling_cycles_today"] == 7
    assert data["compressor_cycling_median_period"] == pytest.approx(9.0)
    assert data["compressor_cycling_median_run"] == pytest.approx(4.0)


def test_cycling_chain_still_breaks_on_a_dhw_rest():
    """A DHW phase between two heating runs is a regime change, not a rest."""
    data = _cycling_replay("operation_state_dhw_on")

    assert data["compressor_cycling_cycles_today"] == 0
