"""A16: per-group binaries agree with their count sensors (gate + collapse)."""

from __future__ import annotations

import pytest

from custom_components.entity_availability.binary_sensor import (
    AnyLowBatteryBinarySensor,
    AnyLowBatteryNonEssentialBinarySensor,
    AnyOfflineBinarySensor,
    NonEssentialAnyOfflineBinarySensor,
)
from custom_components.entity_availability.models import DeviceState
from custom_components.entity_availability.sensor import (
    LowBatteryCountSensor,
    NonEssentialLowBatteryCountSensor,
    NonEssentialOfflineCountSensor,
    OfflineCountSensor,
)
from tests.test_collapse import _make_coordinator, _register_entity

LOW = ("low_battery_count", AnyLowBatteryBinarySensor, LowBatteryCountSensor)
LOW_NE = (
    "low_battery_count",
    AnyLowBatteryNonEssentialBinarySensor,
    NonEssentialLowBatteryCountSensor,
)
OFF = ("offline_count", AnyOfflineBinarySensor, OfflineCountSensor)
OFF_NE = (
    "offline_count",
    NonEssentialAnyOfflineBinarySensor,
    NonEssentialOfflineCountSensor,
)


def _pair(hass, states, kind, collapse=True):
    key, bcls, scls = kind
    coord = _make_coordinator(
        hass, collapse=collapse, use_device_names=True, states=states
    )
    b, s = bcls(coord, "G", "g", "e"), scls(coord, "G", "g", "e")
    b.hass = s.hass = hass
    return b, s, key


def test_offline_low_battery_device_is_not_low(mock_hass) -> None:
    """A low device that goes offline is offline, not low (like the count).

    MUTATION: drop `not d.is_offline` from the low-battery predicate -> red.
    """
    _register_entity(mock_hass, "sensor.a", "d1")
    states = {"sensor.a": DeviceState("sensor.a", is_offline=True, is_low_battery=True)}
    b, s, _ = _pair(mock_hass, states, LOW, collapse=False)
    assert s.native_value == 0
    assert b.is_on is False
    assert b.extra_state_attributes["low_battery_count"] == 0


@pytest.mark.parametrize(
    ("kind", "flag", "ne"),
    [
        (OFF, "is_offline", False),
        (OFF_NE, "is_offline", True),
        (LOW, "is_low_battery", False),
        (LOW_NE, "is_low_battery", True),
    ],
)
def test_binary_counts_follow_collapsed_rows(mock_hass, kind, flag, ne) -> None:
    """Two entities on one collapsed device are ONE row in binary attrs too.

    MUTATION: iterate raw device_states again in any of the four -> red.
    """
    _register_entity(mock_hass, "sensor.d_a", "dev")
    _register_entity(mock_hass, "sensor.d_b", "dev")
    states = {
        e: DeviceState(e, is_non_essential=ne, **{flag: True})
        for e in ("sensor.d_a", "sensor.d_b")
    }
    b, s, key = _pair(mock_hass, states, kind)
    assert s.native_value == 1
    assert b.is_on is True
    assert b.extra_state_attributes[key] == 1
