"""Regression coverage for electric heater COP sample admission (#426)."""

from collections import defaultdict
from datetime import timedelta
from typing import NamedTuple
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
from custom_components.hitachi_yutaki.domain.services.cop import COPService
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from tests.domain.clock import FakeClock

_READINGS = {
    "water_inlet_temp": 30,
    "water_outlet_temp": 35,
    "water_flow": 1,
    "compressor_current": 5,
    "compressor_frequency": 50,
    "operation_state": "operation_state_dhw_on",
}


class Poll(NamedTuple):
    """One gateway poll with an optional Recorder heater state change."""

    seconds: int
    heater: str | None = None
    power: str = "2000"
    defrost: bool = False


async def _live_and_replay(
    monkeypatch: pytest.MonkeyPatch,
    polls: list[Poll],
    *,
    heater: str = "dhw_heater",
    meter: bool = True,
    heating: bool = False,
) -> COPService:
    """Replay the same polls through the production entity registry lookup."""
    clock = FakeClock()
    start, elapsed = clock.wall, clock.seconds
    entry = MagicMock(
        entry_id="entry", data={CONF_POWER_ENTITY: "sensor.power"} if meter else {}
    )
    hass = MagicMock()
    live = DerivedMetricsAdapter(hass, entry, "single", has_dhw=True, clock=clock)
    states = defaultdict(list)
    active = False
    for poll in polls:
        clock.seconds = elapsed + poll.seconds
        clock.wall = start + timedelta(seconds=poll.seconds)
        data = dict(_READINGS)
        if heating:
            data["operation_state"] = "operation_state_heat_thermo_on"
        for key, value in data.items():
            eid = f"sensor.{key}"
            states[eid].append(State(eid, str(value), last_changed=clock.wall))
        if meter:
            power = State(
                "sensor.power",
                poll.power,
                {"unit_of_measurement": "W"},
                last_changed=clock.wall,
            )
            states["sensor.power"].append(power)
            hass.states.get.return_value = power
        for key, state in (
            (heater, poll.heater),
            ("defrost", "on" if poll.defrost else "off"),
        ):
            if state is not None:
                eid = f"binary_sensor.{key}"
                states[eid].append(
                    State(
                        eid, state, last_changed=clock.wall + timedelta(microseconds=37)
                    )
                )
        if poll.heater in ("on", "off"):
            active = poll.heater == "on"
        data[f"is_{heater}_active"] = active
        data["is_defrosting"] = poll.defrost
        live.update(data)

    def lookup(domain: str, integration: str, uid: str) -> str | None:
        if integration != DOMAIN or not uid.startswith("entry_"):
            return None
        eid = f"{domain}.{uid.removeprefix('entry_')}"
        return eid if eid in states else None

    registry = MagicMock()
    registry.async_get_entity_id.side_effect = lookup
    monkeypatch.setattr(er, "async_get", lambda _: registry)
    monkeypatch.setattr(
        recorder_rehydrate, "_async_fetch_history", AsyncMock(return_value=states)
    )
    restored = DerivedMetricsAdapter(hass, entry, "single", has_dhw=True, clock=clock)
    await restored.async_rehydrate_cop()
    key = "cop_heating" if heating else "cop_dhw"
    service = restored._cop_services[key]
    assert (
        service._accumulator.measurements
        == live._cop_services[key]._accumulator.measurements
    )
    return service


@pytest.mark.parametrize(
    ("heater", "meter", "breaks"),
    [
        ("dhw_heater", True, [0, 180]),
        ("space_heater", True, [0, 180]),
        ("space_heater", False, []),
    ],
)
async def test_only_measured_heater_power_is_excluded(
    monkeypatch: pytest.MonkeyPatch, heater: str, meter: bool, breaks: list[int]
) -> None:
    """Both paths admit estimates when the meter is absent or goes unavailable."""
    polls = [
        Poll(0, "on"),
        Poll(60),
        Poll(120, power="unavailable"),
        Poll(180),
        Poll(240, "off"),
    ]
    service = await _live_and_replay(
        monkeypatch, polls, heater=heater, meter=meter, heating=True
    )
    samples = service._accumulator.measurements
    start = FakeClock().wall
    assert [m.timestamp for m in samples if m.is_discontinuity] == [
        start + timedelta(seconds=s) for s in breaks
    ]
    powers = [m.electrical_power for m in samples if not m.is_discontinuity]
    estimate = 5 * 230 * 0.9 / 1000
    assert powers == pytest.approx([estimate, 2] if meter else [estimate] * 5)


@pytest.mark.parametrize(
    ("changes", "count", "span"),
    [
        ({}, 6, 5),
        ({0: "unavailable", 2: "on", 3: "unknown", 4: "off"}, 4, 2),
        ({2: "on", 3: "unavailable"}, 2, 1),
    ],
)
async def test_sparse_heater_history(
    monkeypatch: pytest.MonkeyPatch, changes: dict[int, str], count: int, span: int
) -> None:
    """Keep the last known heater status until an explicit transition."""
    polls = [Poll(i * 60, changes.get(i)) for i in range(6)]
    service = await _live_and_replay(monkeypatch, polls)
    quality = service.get_quality()
    assert quality.measurements == count
    assert quality.time_span_minutes == span


@pytest.mark.parametrize("defrost", [False, True])
async def test_short_heater_run_breaks_integration(
    monkeypatch: pytest.MonkeyPatch, defrost: bool
) -> None:
    """A run between scheduled samples breaks integration even during defrost."""
    polls = [Poll(0), Poll(20, "on", defrost=defrost), Poll(40, "off")]
    polls.extend(Poll(s, power="3000") for s in (60, 80, 100, 120, 180))
    service = await _live_and_replay(monkeypatch, polls)
    samples = service._accumulator.measurements
    assert samples[1].is_discontinuity
    assert samples[1].timestamp == FakeClock().wall + timedelta(seconds=20)
    assert service.get_quality().measurements == (3 if defrost else 4)
    assert service.get_value() == round(samples[-1].thermal_power / 3, 2)


@pytest.mark.parametrize("meter", [True, False])
def test_heater_status_does_not_change_energy_accounting(meter: bool) -> None:
    """Energy and cost still include the full heater interval."""
    entry = MagicMock(data={CONF_ELECTRICITY_PRICE_ENTITY: "sensor.price"})
    if meter:
        entry.data[CONF_POWER_ENTITY] = "sensor.power"
    hass = MagicMock()
    hass.states.get.side_effect = {
        "sensor.price": State("sensor.price", "0.40"),
        "sensor.power": State("sensor.power", "3000", {"unit_of_measurement": "W"}),
    }.get

    def totals(active: bool) -> tuple[float, float, float]:
        clock = FakeClock()
        adapter = DerivedMetricsAdapter(
            hass, entry, "single", has_dhw=True, clock=clock
        )
        for _ in range(6):
            data = {**_READINGS, "is_dhw_heater_active": active}
            adapter.update(data)
            clock.seconds += 60
            clock.wall += timedelta(minutes=1)
        return (
            data["electrical_energy_consumed"],
            data["thermal_energy_heating_total"],
            data["electricity_cost"],
        )

    baseline = totals(False)
    assert all(value > 0 for value in baseline)
    assert totals(True) == baseline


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
