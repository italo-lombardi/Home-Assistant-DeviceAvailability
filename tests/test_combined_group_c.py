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


async def test_services_target_combined_group_members(hass) -> None:
    """A13: the UI group picker passes a combined entry id; every action applies
    to each member group (it used to log 'not found' and silently do nothing).

    MUTATION: drop the combined-member expansion in services -> red.
    """
    hass.states.async_set("switch.a", "on")
    hass.states.async_set("switch.b", "on")
    entries = (
        _group("g1", "Alpha", ["switch.a"]),
        _group("g2", "Beta", ["switch.b"]),
        _combined("cmb", "Combo", ["g1", "g2"]),
    )
    for e in entries:
        e.add_to_hass(hass)
    assert await hass.config_entries.async_setup("g1")
    await hass.async_block_till_done()
    c1, c2 = hass.data[DOMAIN]["g1"], hass.data[DOMAIN]["g2"]

    await hass.services.async_call(
        DOMAIN, "suppress", {"group": "cmb", "duration": 5}, blocking=True
    )
    assert "switch.a" in c1._suppressed and "switch.b" in c2._suppressed
    await hass.services.async_call(
        DOMAIN, "unsuppress", {"group": "cmb"}, blocking=True
    )
    assert not c1._suppressed and not c2._suppressed
    await hass.services.async_call(
        DOMAIN, "suppress_indefinitely", {"group": "cmb"}, blocking=True
    )
    assert c1._suppressed == {"switch.a": None} and c2._suppressed == {"switch.b": None}
    await hass.services.async_call(
        DOMAIN, "unsuppress", {"entity_id": "switch.b", "group": "cmb"}, blocking=True
    )
    assert c1._suppressed == {"switch.a": None} and not c2._suppressed

    c1.device_states["switch.a"].offline_event_count = 3
    await hass.services.async_call(
        DOMAIN, "reset_statistics", {"group": "cmb"}, blocking=True
    )
    assert c1.device_states["switch.a"].offline_event_count == 0


async def test_services_target_combined_group_by_name(hass) -> None:
    """R1: a combined group's name/slug (what YAML users type) resolves to its
    members; a regular group of the same name still wins.

    MUTATION: resolve combined only by entry id -> 'not found', red.
    """
    hass.states.async_set("switch.a", "on")
    hass.states.async_set("switch.b", "on")
    entries = (
        _group("g1", "Alpha", ["switch.a"]),
        _group("g2", "Beta", ["switch.b"]),
        _combined("cmb", "My Combo", ["g1", "g2"]),
    )
    for e in entries:
        e.add_to_hass(hass)
    assert await hass.config_entries.async_setup("g1")
    await hass.async_block_till_done()
    c1, c2 = hass.data[DOMAIN]["g1"], hass.data[DOMAIN]["g2"]

    await hass.services.async_call(
        DOMAIN, "suppress_indefinitely", {"group": "My Combo"}, blocking=True
    )
    assert c1._suppressed == {"switch.a": None} and c2._suppressed == {"switch.b": None}
    await hass.services.async_call(
        DOMAIN,
        "unsuppress",
        {"entity_id": "switch.a", "group": "my_combo"},
        blocking=True,
    )
    assert not c1._suppressed and c2._suppressed == {"switch.b": None}
    # A regular group name wins over the combined lookup.
    await hass.services.async_call(
        DOMAIN, "suppress_indefinitely", {"group": "Alpha"}, blocking=True
    )
    assert c1._suppressed == {"switch.a": None}


def _shared_pair(mock_hass, b_offline: bool, a_offline: bool = False):
    """Two same-config member groups sharing SHARED; returns (combined, [ca, cb])."""
    ga = _group("g_a", "Alpha", [SHARED])
    gb = _group("g_b", "Beta", [SHARED])
    combined = _combined("c_sh", "C", ["g_a", "g_b"])
    ca = _coord(
        mock_hass, ga, {SHARED: DeviceState(entity_id=SHARED, is_offline=a_offline)}
    )
    cb = _coord(
        mock_hass, gb, {SHARED: DeviceState(entity_id=SHARED, is_offline=b_offline)}
    )
    mock_hass.data[DOMAIN] = {"g_a": ca, "g_b": cb}
    _store(mock_hass, "c_sh")
    return combined, [ca, cb]


def test_any_offline_state_matches_its_attrs_and_count(mock_hass) -> None:
    """Review: the binary's is_on reads the same merged rows as its attributes and the
    offline_count sensor (a shared entity offline only in the non-merged member group is
    not offline in the combined view).

    MUTATION: scan raw coord.device_states in is_on again -> is_on True, red.
    """
    from custom_components.entity_availability.combined_binary_sensor import (
        CombinedGroupAnyOfflineBinarySensor,
    )

    combined, coords = _shared_pair(mock_hass, b_offline=True)
    b = CombinedGroupAnyOfflineBinarySensor(
        mock_hass, combined, "C", "c", ["g_a", "g_b"]
    )
    attrs = b.extra_state_attributes
    assert attrs["offline_count"] == 0 and attrs["offline_entities"] == []
    assert b.is_on is False
    coords[0].device_states[SHARED].is_offline = True
    coords[0]._collapse_generation += 1
    assert b.is_on is True and b.extra_state_attributes["offline_count"] == 1


async def test_services_regular_group_name_wins_over_combined_for_entity_scope(
    hass,
) -> None:
    """Review: with a regular group and a combined group sharing a name, an
    entity-scoped action acts on the regular group only (README: the regular group
    wins).

    MUTATION: union the combined members into _matches_group again -> red.
    """
    hass.states.async_set("switch.a", "on")
    hass.states.async_set("switch.c", "on")
    entries = (
        _group("g1", "Alpha", ["switch.a"]),
        _group("g2", "Beta", ["switch.a"]),
        _group("g3", "Combo", ["switch.c"]),
        _combined("cmb", "Combo", ["g1", "g2"]),
    )
    for e in entries:
        e.add_to_hass(hass)
    assert await hass.config_entries.async_setup("g1")
    await hass.async_block_till_done()
    c1, c2 = hass.data[DOMAIN]["g1"], hass.data[DOMAIN]["g2"]
    c1.suppress_entity("switch.a")
    c2.suppress_entity("switch.a")
    await hass.services.async_call(
        DOMAIN, "unsuppress", {"entity_id": "switch.a", "group": "Combo"}, blocking=True
    )
    assert "switch.a" in c1._suppressed and "switch.a" in c2._suppressed
