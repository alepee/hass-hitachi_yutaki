"""Regression: COP must not integrate across an observed sanitary cycle."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from custom_components.hitachi_yutaki.adapters.derived_metrics import (
    DerivedMetricsAdapter,
)
from custom_components.hitachi_yutaki.adapters.storage import recorder_rehydrate
from custom_components.hitachi_yutaki.const import CONF_POWER_ENTITY
from homeassistant.core import State
from tests.domain.clock import FakeClock


async def test_sanitary_interval_is_not_integrated_live_or_after_replay(monkeypatch):
    """Different normal powers on either side expose a bridged sanitary interval."""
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
    for minute in range(8):
        clock.seconds = 10000 + minute * 60
        clock.wall = start + timedelta(minutes=minute)
        active = minute in (2, 3)
        raw["is_antilegionella_active"] = active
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
            if key == "is_antilegionella_active" and minute not in (0, 2, 4):
                continue
            when = clock.wall + timedelta(microseconds=37 * index)
            if key in ("is_defrosting", "is_antilegionella_active"):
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
    # Exactly one valid pre-cycle minute and three post-cycle minutes.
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
async def test_sparse_cycle_history_and_missing_states(
    monkeypatch, history, expected_minutes, marker_minutes
):
    """Retain known cycle state through sparse or unavailable history."""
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
    entity_ids["is_antilegionella_active"] = "binary_sensor.cycle"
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
        states["binary_sensor.cycle"].append(
            State("binary_sensor.cycle", value, last_changed=when, last_updated=when)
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
    # A cycle ongoing at shutdown must still break integration on the first
    # valid sample after startup, even if no live active poll was observed.
    if history and history[-1][1] == "unavailable":
        service.preload_measurements(replay)
        assert replay[-1].is_discontinuity
        clock.seconds = 10000 + 6 * 60
        clock.wall = start + timedelta(minutes=6)
        hass.states.get.return_value = State(
            "sensor.power", "3000", {"unit_of_measurement": "W"}
        )
        adapter.update(
            {**raw, "water_outlet_temp": 40, "is_antilegionella_active": False}
        )
        assert service._accumulator.get_cop() == pytest.approx(
            replay[0].thermal_power / replay[0].electrical_power
        )
        quality = service._accumulator.get_quality()
        assert quality.measurements == 3
        assert quality.time_span_minutes == 1


def test_short_cycle_before_sample_cadence_still_breaks_cop():
    """Observe cycle boundaries even between scheduled COP samples."""
    clock = FakeClock()
    entry = MagicMock()
    entry.data = {CONF_POWER_ENTITY: "sensor.power"}
    hass = MagicMock()
    hass.states.get.return_value = State(
        "sensor.power", "2000", {"unit_of_measurement": "W"}
    )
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
    start = clock.wall
    for seconds, active in [
        (0, False),
        (20, True),
        (40, False),
        (60, False),
        (120, False),
    ]:
        clock.seconds = 10000 + seconds
        clock.wall = start + timedelta(seconds=seconds)
        adapter.update({**raw, "is_antilegionella_active": active})
    samples = service._accumulator.measurements
    assert [m.timestamp for m in samples if m.is_discontinuity] == [
        start + timedelta(seconds=20)
    ]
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
async def test_cycle_marker_precedes_defrost_and_cadence_filters(
    monkeypatch, cop_key, mode, defrost, polls, expected_seconds
):
    """Observe even short cycles rejected by cadence and defrost in both paths."""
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
        "is_antilegionella_active": False,
    }
    entity_ids = {key: f"sensor.{key}" for key in raw}
    entity_ids["power_entity"] = "sensor.power"
    states = {eid: [] for eid in entity_ids.values()}
    start = clock.wall
    for seconds in polls:
        clock.seconds = 10000 + seconds
        clock.wall = start + timedelta(seconds=seconds)
        raw["is_antilegionella_active"] = seconds == 20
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
