"""Regression coverage for electric heater COP sample admission (#426)."""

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
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from tests.domain.clock import FakeClock


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("meter", [False, True])
async def test_rehydrate_resolves_heater_binary_sensors(
    monkeypatch, registered: bool, meter: bool
) -> None:
    """Use both existing heater sensors' registered IDs if available."""
    entry = MagicMock()
    entry.entry_id = "entry"
    entry.data = {CONF_POWER_ENTITY: "sensor.power"} if meter else {}
    hass = MagicMock()
    registry = MagicMock()
    registry.async_get_entity_id.side_effect = lambda domain, integration, uid: (
        f"binary_sensor.{uid}"
        if domain == "binary_sensor"
        and integration == DOMAIN
        and uid in ("entry_dhw_heater", "entry_space_heater")
        and registered
        else None
    )
    monkeypatch.setattr(er, "async_get", lambda _: registry)
    replay = AsyncMock(return_value=[])
    monkeypatch.setattr(recorder_rehydrate, "async_replay_cop_history", replay)
    adapter = DerivedMetricsAdapter(hass, entry, "single", has_dhw=True)
    await adapter.async_rehydrate_cop()
    assert replay.await_count == 2
    for heater in ("dhw_heater", "space_heater"):
        uid = f"entry_{heater}"
        for call in replay.await_args_list:
            assert call.kwargs["entity_ids"].get(f"is_{heater}_active") == (
                f"binary_sensor.{uid}" if registered and meter else None
            )


@pytest.mark.parametrize("measured", [False, True])
def test_heater_status_does_not_change_energy_accounting(measured: bool) -> None:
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
                "is_dhw_heater_active": active,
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
    for active, adapter in zip((False, True), adapters, strict=True):
        samples = adapter._cop_services["cop_dhw"]._accumulator.measurements
        assert any(m.is_discontinuity for m in samples) == (active and measured)


@pytest.mark.parametrize("power", [None, "unavailable", "2000"])
@pytest.mark.parametrize("heater", ["is_dhw_heater_active", "is_space_heater_active"])
def test_only_measured_heater_power_is_excluded(power, heater):
    """A latched sanitary flag and estimated compressor power are admissible."""
    entry = MagicMock()
    entry.data = {CONF_POWER_ENTITY: "sensor.power"} if power is not None else {}
    hass = MagicMock()
    hass.states.get.return_value = State(
        "sensor.power", power or "unavailable", {"unit_of_measurement": "W"}
    )
    clock = FakeClock()
    adapter = DerivedMetricsAdapter(hass, entry, "single", has_dhw=True, clock=clock)
    data = {
        "water_inlet_temp": 30,
        "water_outlet_temp": 35,
        "water_flow": 1,
        "compressor_current": 5,
        "compressor_frequency": 50,
        "operation_state": "operation_state_heat_thermo_on",
        "is_antilegionella_active": True,
    }
    service = adapter._cop_services["cop_heating"]
    adapter.update(dict(data))
    assert not service._accumulator.measurements[0].is_discontinuity
    clock.seconds += 60
    clock.wall += timedelta(minutes=1)
    adapter.update({**data, heater: True})
    assert service._accumulator.measurements[-1].is_discontinuity == (power == "2000")


@pytest.mark.parametrize("heater", ["is_dhw_heater_active", "is_space_heater_active"])
async def test_heater_interval_is_not_integrated_live_or_after_replay(
    monkeypatch, heater
):
    """Different normal powers on either side expose a bridged heater interval."""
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
        heater: False,
    }
    entity_ids = {key: f"sensor.{key}" for key in raw}
    entity_ids[heater] = f"binary_sensor.{heater}"
    entity_ids["power_entity"] = "sensor.power"
    states = {eid: [] for eid in entity_ids.values()}
    start = clock.wall
    for minute in range(8):
        clock.seconds = 10000 + minute * 60
        clock.wall = start + timedelta(minutes=minute)
        active = minute in (2, 3)
        raw[heater] = active
        raw["water_outlet_temp"] = 35 if minute < 2 else 60 if active else 40
        power = State(
            "sensor.power",
            "2000" if minute < 2 else "4000" if active else "3000",
            {"unit_of_measurement": "W"},
            last_changed=clock.wall,
            last_updated=clock.wall,
        )
        states["sensor.power"].append(power)
        hass.states.get.return_value = power
        for index, (key, value) in enumerate(raw.items()):
            # Real Recorder omits unchanged binary states.
            if key == heater and minute not in (0, 2, 4):
                continue
            when = clock.wall + timedelta(microseconds=37 * index)
            if key in ("is_defrosting", heater):
                value = "on" if value else "off"
            eid = entity_ids[key]
            states[eid].append(
                State(eid, str(value), last_changed=when, last_updated=when)
            )
        adapter.update(dict(raw))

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
    restored = DerivedMetricsAdapter(hass, entry, "single", has_dhw=True, clock=clock)
    restored_service = restored._cop_services["cop_dhw"]
    restored_service.preload_measurements(replay)
    live = service._accumulator.measurements
    pre, post = live[0], live[-1]
    # Exactly one valid pre-heater minute and three post-heater minutes.
    # The three-minute interval between the two groups must not count.
    expected = (pre.thermal_power + 3 * post.thermal_power) / (
        pre.electrical_power + 3 * post.electrical_power
    )
    assert service._accumulator.get_cop() == pytest.approx(expected)
    assert restored_service._accumulator.get_cop() == pytest.approx(expected)


@pytest.mark.parametrize(
    ("history", "expected_minutes", "marker_minutes"),
    [
        ([], [0, 1, 2, 3, 4, 5], []),
        (
            [(0, "unavailable"), (2, "on"), (3, "unknown"), (4, "off")],
            [0, 1, 4, 5],
            [2],
        ),
        ([(0, "on"), (3, "off")], [3, 4, 5], [0]),
        ([(0, "off"), (2, "on"), (3, "unavailable")], [0, 1], [2]),
        ([(2, "on"), (4, "off")], [0, 1, 4, 5], [2]),
    ],
)
async def test_sparse_heater_history_and_missing_states(
    monkeypatch, history, expected_minutes, marker_minutes
):
    """Retain known heater state through sparse or unavailable history."""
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
    }
    entity_ids = {key: f"sensor.{key}" for key in raw}
    entity_ids["is_dhw_heater_active"] = "binary_sensor.heater"
    entity_ids["power_entity"] = "sensor.power"
    start = clock.wall
    states = {eid: [] for eid in entity_ids.values()}
    for minute in range(6):
        when = start + timedelta(minutes=minute)
        for key, value in raw.items():
            eid = entity_ids[key]
            states[eid].append(
                State(eid, str(value), last_changed=when, last_updated=when)
            )
        states["sensor.power"].append(
            State(
                "sensor.power",
                "2000",
                {"unit_of_measurement": "W"},
                last_changed=when,
                last_updated=when,
            )
        )
    for minute, value in history:
        when = start + timedelta(minutes=minute)
        states["binary_sensor.heater"].append(
            State("binary_sensor.heater", value, last_changed=when, last_updated=when)
        )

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
    assert [m.timestamp for m in replay if not m.is_discontinuity] == [
        start + timedelta(minutes=i) for i in expected_minutes
    ]
    assert [m.timestamp for m in replay if m.is_discontinuity] == [
        start + timedelta(minutes=i) for i in marker_minutes
    ]
    # A heater run ongoing at shutdown must still break integration on the first
    # valid sample after startup, even if no live active poll was observed.
    if history and history[-1][1] == "unavailable":
        service.preload_measurements(replay)
        assert replay[-1].is_discontinuity
        clock.seconds = 10000 + 6 * 60
        clock.wall = start + timedelta(minutes=6)
        hass.states.get.return_value = State(
            "sensor.power", "3000", {"unit_of_measurement": "W"}
        )
        adapter.update({**raw, "water_outlet_temp": 40, "is_dhw_heater_active": False})
        assert service._accumulator.get_cop() == pytest.approx(
            replay[0].thermal_power / replay[0].electrical_power
        )
        quality = service._accumulator.get_quality()
        assert quality.measurements == 3
        assert quality.time_span_minutes == 1


@pytest.mark.parametrize(
    ("cop_key", "mode", "defrost", "polls", "expected_seconds"),
    [
        ("cop_dhw", "dhw_on", False, [0, 20, 40, 60, 120], [0, 60, 120]),
        ("cop_dhw", "dhw_on", True, [0, 20, 40, 60, 80, 100, 120, 180], [0, 100, 180]),
        ("cop_heating", "heat_thermo_on", False, [0, 20, 40, 60, 120], [0, 60, 120]),
    ],
)
async def test_heater_marker_precedes_defrost_and_cadence_filters(
    monkeypatch, cop_key, mode, defrost, polls, expected_seconds
):
    """Observe even short heater runs rejected by cadence and defrost in both paths."""
    clock = FakeClock()
    entry = MagicMock()
    entry.data = {CONF_POWER_ENTITY: "sensor.power"}
    hass = MagicMock()
    adapter = DerivedMetricsAdapter(hass, entry, "single", has_dhw=True, clock=clock)
    service = adapter._cop_services[cop_key]
    raw = {
        "water_inlet_temp": 30,
        "water_outlet_temp": 35,
        "water_flow": 1,
        "compressor_current": 5,
        "compressor_frequency": 50,
        "operation_state": f"operation_state_{mode}",
        "is_defrosting": False,
        "is_dhw_heater_active": False,
    }
    entity_ids = {key: f"sensor.{key}" for key in raw}
    entity_ids["power_entity"] = "sensor.power"
    states = {eid: [] for eid in entity_ids.values()}
    start = clock.wall
    for seconds in polls:
        clock.seconds = 10000 + seconds
        clock.wall = start + timedelta(seconds=seconds)
        raw["is_dhw_heater_active"] = seconds == 20
        raw["is_defrosting"] = defrost and seconds == 20
        raw["water_outlet_temp"] = 35 if seconds == 0 else 40
        power = State(
            "sensor.power",
            "2000" if seconds == 0 else "3000",
            {"unit_of_measurement": "W"},
            last_changed=clock.wall,
            last_updated=clock.wall,
        )
        states["sensor.power"].append(power)
        hass.states.get.return_value = power
        for key, value in raw.items():
            eid = entity_ids[key]
            if isinstance(value, bool):
                value = "on" if value else "off"
            states[eid].append(
                State(eid, str(value), last_changed=clock.wall, last_updated=clock.wall)
            )
        adapter.update(dict(raw))
        if defrost and seconds == 20:
            assert not adapter.defrost_guard.is_data_reliable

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
    assert [m.timestamp for m in live if not m.is_discontinuity] == [
        start + timedelta(seconds=i) for i in expected_seconds
    ]
    assert [m.timestamp for m in live if m.is_discontinuity] == [
        start + timedelta(seconds=20)
    ]
    assert replay == live
    assert service._accumulator.get_cop() == pytest.approx(
        live[-1].thermal_power / live[-1].electrical_power
    )


@pytest.mark.parametrize("meter", [False, True])
async def test_replay_uses_estimates_without_a_valid_meter(monkeypatch, meter):
    """Meter availability, not configuration, gates heater exclusions in replay."""
    start = FakeClock().wall
    raw = {
        "water_inlet_temp": 30,
        "water_outlet_temp": 35,
        "water_flow": 1,
        "compressor_current": 5,
        "compressor_frequency": 50,
        "operation_state": "operation_state_heat_thermo_on",
        "is_space_heater_active": "on",
    }
    entities = {key: f"sensor.{key}" for key in raw}
    if meter:
        entities["power_entity"] = "sensor.power"
    states = {eid: [] for eid in entities.values()}
    for minute in range(5):
        when = start + timedelta(minutes=minute)
        for key, value in raw.items():
            eid = entities[key]
            states[eid].append(
                State(eid, str(value), last_changed=when, last_updated=when)
            )
        if meter:
            states["sensor.power"].append(
                State(
                    "sensor.power",
                    "2000" if minute in (0, 3) else "unavailable",
                    {"unit_of_measurement": "W"},
                    last_changed=when,
                    last_updated=when,
                )
            )

    async def fetch(*_args, **_kwargs):
        return states

    monkeypatch.setattr(recorder_rehydrate, "_async_fetch_history", fetch)
    replay = await recorder_rehydrate.async_replay_cop_history(
        MagicMock(),
        entity_ids=entities,
        window=timedelta(minutes=30),
        measurement_interval=60,
        max_measurements=100,
    )
    assert [m.timestamp for m in replay if m.is_discontinuity] == [
        start + timedelta(minutes=i) for i in ([0, 3] if meter else [])
    ]
    assert [m.timestamp for m in replay if not m.is_discontinuity] == [
        start + timedelta(minutes=i) for i in ([1, 2, 4] if meter else range(5))
    ]


@pytest.mark.parametrize("offset", [60, 69.9])
async def test_heater_does_not_shift_estimated_samples(monkeypatch, offset):
    """Keep the original poll time during fallback and remember heat on recovery."""
    start = FakeClock().wall

    def state(key, seconds, value):
        when = start + timedelta(seconds=seconds)
        return State(
            f"sensor.{key}",
            str(value),
            {"unit_of_measurement": "W"},
            last_changed=when,
            last_updated=when,
        )

    initial = {
        "water_inlet_temp": 30,
        "water_outlet_temp": 35,
        "water_flow": 1,
        "compressor_current": 5,
        "compressor_frequency": 50,
        "power_entity": "unavailable",
        "is_dhw_heater_active": "off",
    }
    entities = {key: f"sensor.{key}" for key in initial}
    states = {entities[key]: [state(key, 0, value)] for key, value in initial.items()}
    for key, seconds, value in (
        ("is_dhw_heater_active", offset, "on"),
        ("water_outlet_temp", 70, 37),
        ("power_entity", 80, 2000),
    ):
        states[entities[key]].append(state(key, seconds, value))
    monkeypatch.setattr(
        recorder_rehydrate, "_async_fetch_history", AsyncMock(return_value=states)
    )
    replay = await recorder_rehydrate.async_replay_cop_history(
        MagicMock(),
        entity_ids=entities,
        window=timedelta(minutes=30),
        measurement_interval=60,
        max_measurements=100,
    )
    assert [m.timestamp for m in replay] == [
        start + timedelta(seconds=s) for s in (0, 70, 80)
    ]
    assert replay[1].thermal_power > replay[0].thermal_power
    assert replay[2].is_discontinuity
