"""Regression coverage for anti-legionella COP sample admission (#426)."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.hitachi_yutaki.adapters.derived_metrics import (
    DerivedMetricsAdapter,
)
from custom_components.hitachi_yutaki.adapters.storage import recorder_rehydrate
from custom_components.hitachi_yutaki.const import (
    CONF_ELECTRICITY_PRICE_ENTITY,
    CONF_POWER_ENTITY,
    DOMAIN,
)
from custom_components.hitachi_yutaki.entities.dhw.binary_sensors import (
    build_dhw_binary_sensors,
)
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from tests.domain.clock import FakeClock


async def test_antilegionella_samples_excluded_from_live_and_replayed_cop(
    monkeypatch,
):
    """Reject sanitary samples, resume normal DHW COP, preserve measured power."""
    clock = FakeClock()
    entry = MagicMock()
    entry.data = {CONF_POWER_ENTITY: "sensor.power"}
    hass = MagicMock()
    adapter = DerivedMetricsAdapter(hass, entry, "single", has_dhw=True, clock=clock)
    service = adapter._cop_services["cop_dhw"]
    raw = {
        "water_inlet_temp": 30,
        "water_outlet_temp": 35,
        "water_flow": 1,
        "compressor_current": 5,
        "compressor_frequency": 50,
        "operation_state": "operation_state_dhw_on",
        "is_defrosting": False,
        "is_antilegionella_active": False,
    }
    entity_ids = {key: f"sensor.{key}" for key in raw}
    entity_ids["is_antilegionella_active"] = "binary_sensor.antilegionella_cycle"
    entity_ids["power_entity"] = "sensor.power"
    states = {eid: [] for eid in entity_ids.values()}
    start = clock.wall
    admitted = []
    for minute in range(6):
        clock.seconds = 10000 + minute * 60
        clock.wall = start + timedelta(minutes=minute)
        active = minute in (2, 3)
        raw["is_antilegionella_active"] = active
        if not active:
            admitted.append(clock.wall)
        power = State(
            "sensor.power",
            "4000" if active else "2000",
            {"unit_of_measurement": "W"},
            last_changed=clock.wall,
            last_updated=clock.wall,
        )
        states["sensor.power"].append(power)
        hass.states.get.return_value = power
        for index, (key, value) in enumerate(raw.items()):
            when = clock.wall + timedelta(microseconds=37 * index)
            if key in ("is_defrosting", "is_antilegionella_active"):
                value = "on" if value else "off"
            entity_id = entity_ids[key]
            states[entity_id].append(
                State(entity_id, str(value), last_changed=when, last_updated=when)
            )
        observed = dict(raw)
        adapter.update(observed)
        assert observed["electrical_power"] == (4 if active else 2)

    async def fetch(*_args, **_kwargs):
        return states

    monkeypatch.setattr(recorder_rehydrate, "_async_fetch_history", fetch)
    replay = await recorder_rehydrate.async_replay_cop_history(
        hass,
        entity_ids=entity_ids,
        measurement_builder=service.build_measurement,
        window=timedelta(minutes=30),
        measurement_interval=60,
        max_measurements=100,
    )
    live = service._accumulator.measurements
    assert [
        sample.timestamp for sample in live if not sample.is_discontinuity
    ] == admitted
    assert sum(sample.is_discontinuity for sample in live) == 1
    assert replay == live


@pytest.mark.parametrize("registered", [False, True])
async def test_rehydrate_resolves_cycle_binary_sensor(
    monkeypatch, registered: bool
) -> None:
    """Use the existing binary sensor's registered ID if available."""
    entry = MagicMock()
    entry.entry_id = "entry"
    entry.data = {}
    hass = MagicMock()
    coordinator = MagicMock()
    coordinator.config_entry.entry_id = entry.entry_id
    coordinator.has_dhw.return_value = True
    (cycle_sensor,) = build_dhw_binary_sensors(coordinator, entry.entry_id)
    cycle_id = cycle_sensor.unique_id
    registry = MagicMock()
    registry.async_get_entity_id.side_effect = lambda domain, integration, uid: (
        "binary_sensor.sanitary"
        if domain == "binary_sensor"
        and integration == DOMAIN
        and uid == cycle_id
        and registered
        else None
    )
    monkeypatch.setattr(er, "async_get", lambda _: registry)
    replay = AsyncMock(return_value=[])
    monkeypatch.setattr(recorder_rehydrate, "async_replay_cop_history", replay)
    adapter = DerivedMetricsAdapter(hass, entry, "single", has_dhw=True)
    await adapter.async_rehydrate_cop()
    registry.async_get_entity_id.assert_any_call("binary_sensor", DOMAIN, cycle_id)
    assert replay.await_count == 2
    for call in replay.await_args_list:
        assert call.kwargs["entity_ids"].get("is_antilegionella_active") == (
            "binary_sensor.sanitary" if registered else None
        )


@pytest.mark.parametrize("measured", [False, True])
def test_cycle_status_does_not_change_energy_accounting(measured: bool) -> None:
    """COP admission does not change actual energy counters."""
    clocks = [FakeClock(), FakeClock()]
    entry = MagicMock()
    entry.data = {CONF_ELECTRICITY_PRICE_ENTITY: "sensor.price"}
    if measured:
        entry.data[CONF_POWER_ENTITY] = "sensor.power"
    hass = MagicMock()
    hass.states.get.side_effect = lambda entity_id: (
        State("sensor.price", "0.40")
        if entity_id == "sensor.price"
        else State("sensor.power", "3000", {"unit_of_measurement": "W"})
    )
    adapters = [
        DerivedMetricsAdapter(hass, entry, "single", has_dhw=True, clock=clock)
        for clock in clocks
    ]
    for minute in range(6):
        outputs = []
        for active, clock, adapter in zip((False, True), clocks, adapters, strict=True):
            clock.seconds = 10000 + minute * 60
            if minute:
                clock.wall += timedelta(minutes=1)
            data = {
                "water_inlet_temp": 30.0,
                "water_outlet_temp": 35.0,
                "water_flow": 1.0,
                "compressor_current": 5.0,
                "compressor_frequency": 50.0,
                "operation_state": "operation_state_dhw_on",
                "is_antilegionella_active": active,
            }
            adapter.update(data)
            outputs.append(data)
        for key in (
            "electrical_energy_consumed",
            "thermal_energy_heating_total",
            "electricity_cost",
        ):
            assert outputs[0][key] == outputs[1][key]
    assert outputs[0]["electrical_energy_consumed"] > 0
    assert outputs[0]["thermal_energy_heating_total"] > 0

    assert outputs[0]["electricity_cost"] > 0
