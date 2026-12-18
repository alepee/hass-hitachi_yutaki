"""Tests for the parent link of registered devices."""

from __future__ import annotations

from unittest.mock import MagicMock

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hitachi_yutaki import _via
from custom_components.hitachi_yutaki.const import DOMAIN
from homeassistant.helpers import device_registry as dr

_MODULE = "custom_components.hitachi_yutaki"


def _parent() -> MagicMock:
    parent = MagicMock()
    parent.id = "abc123"
    parent.identifiers = {("hitachi_yutaki", "entry_gateway")}
    return parent


def test_links_by_device_id():
    """The parent's registry id links the device, not its identifier."""
    assert _via(_parent()) == {"via_device_id": "abc123"}


async def test_child_is_linked_to_parent_in_registry(hass):
    """The link lands in the registry."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    registry = dr.async_get(hass)

    gateway = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "gateway")}
    )
    control_unit = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "control_unit")},
        **_via(gateway),
    )

    assert control_unit.via_device_id == gateway.id
