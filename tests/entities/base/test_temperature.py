"""Tests for temperatures published by Home Assistant's entity platforms."""

from unittest.mock import Mock

import pytest

from custom_components.hitachi_yutaki.entities.base.climate import (
    HitachiYutakiClimate,
    HitachiYutakiClimateEntityDescription,
)
from custom_components.hitachi_yutaki.entities.base.water_heater import (
    HitachiYutakiWaterHeater,
    HitachiYutakiWaterHeaterEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM


@pytest.fixture
def coordinator() -> Mock:
    """Provide a coordinator with default entity settings and a gateway client."""
    coordinator = Mock(data={})
    coordinator.config_entry.entry_id = "test"
    coordinator.profile.entity_overrides = {}
    coordinator.api_client.can_write.return_value = False
    return coordinator


def test_climate_publishes_temperatures_in_configured_units(
    hass: HomeAssistant, coordinator: Mock
) -> None:
    """Home Assistant can still read and convert the room and target temperatures."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    api = coordinator.api_client
    api.get_circuit_current_temperature.return_value = 20
    api.get_circuit_target_temperature.return_value = 25
    api.get_circuit_power.return_value = False
    entity = HitachiYutakiClimate(
        coordinator,
        HitachiYutakiClimateEntityDescription(key="climate", translation_key="climate"),
        DeviceInfo(),
        circuit_id=1,
        multi_circuit=True,
    )
    entity.hass = hass

    attributes = entity.state_attributes
    assert attributes["current_temperature"] == 68
    assert attributes["temperature"] == 77


def test_water_heater_publishes_temperatures_in_configured_units(
    hass: HomeAssistant, coordinator: Mock
) -> None:
    """Home Assistant can still read and convert the tank and target temperatures."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    api = coordinator.api_client
    api.get_dhw_current_temperature.return_value = 45
    api.get_dhw_target_temperature.return_value = 50
    api.get_dhw_power.return_value = False
    entity = HitachiYutakiWaterHeater(
        coordinator,
        HitachiYutakiWaterHeaterEntityDescription(
            key="dhw", translation_key="water_heater"
        ),
        DeviceInfo(),
    )
    entity.hass = hass

    attributes = entity.state_attributes
    assert attributes["current_temperature"] == 113
    assert attributes["temperature"] == 122
