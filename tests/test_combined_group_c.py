"""Group C audit regressions (combined counts)."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

import tests.test_combined_sensor as tcs  # module import: don't re-collect its tests
from custom_components.entity_availability.const import (
    CONF_AVAILABILITY_WINDOWS,
    CONF_COLLAPSE_DEVICES,
    CONF_ENTITIES,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    CONF_USE_DEVICE_NAMES,
    DEFAULT_AVAILABILITY_WINDOWS,
    DOMAIN,
    ENTRY_TYPE_GROUP,
)
from custom_components.entity_availability.models import DeviceState
from tests.test_collapse import _register_entity
from tests.test_combined_device_map_hoist import (
    _combined,
    _coord,
    _group,
    _sensor,
    _store,
)

SHARED = "binary_sensor.shared"


def test_total_entities_counts_collapsed_rows(mock_hass) -> None:
    """A27: total_entities counts rows, like native_value and the other counts.

    MUTATION: count raw merged_states again -> red (3 != 2).
    """
    _register_entity(mock_hass, "binary_sensor.dev1_a", "dev1")
    _register_entity(mock_hass, "binary_sensor.dev1_b", "dev1")
    _register_entity(mock_hass, "binary_sensor.solo", "dev2")
    ids = ["binary_sensor.dev1_a", "binary_sensor.dev1_b", "binary_sensor.solo"]
    group = _group("g_col", "Collapse Grp", ids, collapse=True)
    combined = _combined("c_col", "C", ["g_col"])
    coord = _coord(mock_hass, group, {e: DeviceState(entity_id=e) for e in ids})
    mock_hass.data[DOMAIN] = {"g_col": coord}
    _store(mock_hass, "c_col")
    sensor = _sensor(mock_hass, combined, [coord])
    a = sensor.extra_state_attributes
    parts = a["online"] + a["offline"] + a["suppressed"] + a["non_essential"]
    assert sensor.native_value == 2
    assert a["total_entities"] == parts == 2


def _recently(mock_hass, recovered: bool) -> dict:
    h = tcs.TestCombinedRecentlyCollapse()
    entry_a = h._collapse_entry("m_entry_a", "Group A", [SHARED])
    entry_b = MockConfigEntry(
        domain=DOMAIN,
        title="Group B",
        entry_id="m_entry_b",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: "Group B",
            CONF_ENTITIES: [SHARED],
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            CONF_COLLAPSE_DEVICES: False,
            CONF_USE_DEVICE_NAMES: False,
        },
    )
    t = tcs._NOW - timedelta(minutes=1)

    def ds() -> DeviceState:
        if recovered:
            return DeviceState(entity_id=SHARED, last_recovery=t)
        return DeviceState(entity_id=SHARED, is_offline=True, recently_offline_at=t)

    ca = h._coord(mock_hass, entry_a, {SHARED: ds()})
    cb = h._coord(mock_hass, entry_b, {SHARED: ds()})
    mock_hass.data[DOMAIN] = {"m_entry_a": ca, "m_entry_b": cb}
    combined = tcs._make_combined_entry("m_combined", "C", ["m_entry_a", "m_entry_b"])
    ent_reg = MagicMock()
    ent_reg.async_get.return_value = MagicMock(device_id="mixed_dev")
    dev_reg = MagicMock()
    device = MagicMock(name_by_user=None)
    device.name = "Mixed Device"
    dev_reg.async_get.return_value = device
    mk = (
        tcs._make_recently_recovered_sensor
        if recovered
        else tcs._make_recently_offline_sensor
    )
    sensor = mk(mock_hass, combined, [ca, cb])
    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.dr.async_get",
            return_value=dev_reg,
        ),
        patch("custom_components.entity_availability.combined_sensor.datetime") as mdt,
    ):
        mdt.now.return_value = tcs._NOW
        return sensor.extra_state_attributes


def test_recently_offline_count_dedups_split_rows(mock_hass) -> None:
    """A30: one entity split into two rows (divergent member config) counts once.

    MUTATION: count pairs instead of entity_ids -> red.
    """
    attrs = _recently(mock_hass, recovered=False)
    assert attrs["entities"] == [SHARED, SHARED]
    assert attrs["count"] == 1


def test_recently_recovered_count_dedups_split_rows(mock_hass) -> None:
    """A30 (recovered twin). MUTATION: count pairs -> red."""
    attrs = _recently(mock_hass, recovered=True)
    assert attrs["entities"] == [SHARED, SHARED]
    assert attrs["count"] == 1
