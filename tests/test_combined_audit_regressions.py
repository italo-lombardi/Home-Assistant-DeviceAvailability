"""Real-hass regression tests for combined groups (audit A2/A3/A4/A5).

A member options edit reloads the member, which stores a NEW coordinator under
the same entry_id. Combined entities must re-subscribe to it (A2) and must not
poll (A3: polling bypassed WriteDedupMixin and wrote a recorder row whenever an
unrecorded volatile attr moved, while masking A2 for the combined sensors).
"""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.entity_availability.const import (
    CONF_SIGNAL_ENABLED,
    CONF_SIGNAL_ENTITY_MAP,
    DOMAIN,
)
from tests.test_combined_device_map_hoist import _combined, _group

ANY_OFF = "binary_sensor.entity_availability_combined_cc_any_offline"
OFF_COUNT = "sensor.entity_availability_combined_cc_offline_count"
SUMMARY = "sensor.entity_availability_combined_cc_combined_summary"


async def _setup(hass: HomeAssistant, ga_data: dict | None = None) -> None:
    ga = _group("ga", "GA", ["binary_sensor.device_a"])
    ga.add_to_hass(hass)
    if ga_data:
        hass.config_entries.async_update_entry(ga, data={**ga.data, **ga_data})
    _group("gb", "GB", ["binary_sensor.device_b"]).add_to_hass(hass)
    _combined("cc", "CC", ["ga", "gb"]).add_to_hass(hass)
    assert await hass.config_entries.async_setup("ga")  # loads the whole domain
    await hass.async_block_till_done()


async def _ticks(hass: HomeAssistant, freezer, n: int) -> None:
    for _ in range(n):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def test_combined_summary_republishes_per_group_only_change(
    mock_hass, freezer
) -> None:
    """MUTATION: drop _ea_groupssig from the dedup compare -> red.

    device_a is in both members with the same config, so it merges into one row
    kept from GA. Suppressing it in GB only changes groups['gb']; every combined
    value stays flat, and push-only sensors have no poll to catch up.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on")
    _group("ga", "GA", ["binary_sensor.device_a"]).add_to_hass(hass)
    _group(
        "gb", "GB", ["binary_sensor.device_a", "binary_sensor.device_b"]
    ).add_to_hass(hass)
    _combined("cc", "CC", ["ga", "gb"]).add_to_hass(hass)
    assert await hass.config_entries.async_setup("ga")
    await hass.async_block_till_done()
    await _ticks(hass, freezer, 3)

    await hass.services.async_call(
        DOMAIN,
        "suppress_indefinitely",
        {"entity_id": "binary_sensor.device_a", "group": "gb"},
        blocking=True,
    )
    await hass.async_block_till_done()
    await _ticks(hass, freezer, 2)

    published = hass.states.get(SUMMARY).attributes["groups"]
    assert published["gb"]["suppressed"] == 1
    assert published["ga"]["suppressed"] == 0


async def test_combined_follows_reloaded_members(mock_hass, freezer) -> None:
    """MUTATION: stop dropping dead/swapped subs (or the unload signal) -> red."""
    hass = mock_hass
    await _setup(hass)
    old = [hass.data[DOMAIN]["ga"], hass.data[DOMAIN]["gb"]]
    await hass.config_entries.async_reload("ga")
    await hass.config_entries.async_reload("gb")
    await hass.async_block_till_done()

    assert all(not c._listeners for c in old), "dead coordinators must be released"
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    await _ticks(hass, freezer, 40)

    assert (
        hass.states.get("binary_sensor.entity_availability_ga_any_offline").state
        == "on"
    )
    assert hass.states.get(ANY_OFF).state == "on"
    assert hass.states.get(OFF_COUNT).state == "1"


async def test_combined_unavailable_when_members_unloaded(mock_hass) -> None:
    """Without polling, member unload must push availability via the signal."""
    hass = mock_hass
    await _setup(hass)
    assert await hass.config_entries.async_unload("ga")
    assert hass.states.get(OFF_COUNT).state != STATE_UNAVAILABLE
    assert await hass.config_entries.async_unload("gb")
    await hass.async_block_till_done()
    assert hass.states.get(OFF_COUNT).state == STATE_UNAVAILABLE
    assert hass.states.get(ANY_OFF).state == STATE_UNAVAILABLE


async def test_combined_no_write_on_unrecorded_attr_jitter(mock_hass, freezer) -> None:
    """MUTATION: drop _attr_should_poll=False -> ~1 state_changed per tick."""
    hass = mock_hass
    hass.states.async_set("sensor.sig_a", "-50", {"unit_of_measurement": "dBm"})
    await _setup(
        hass,
        {
            CONF_SIGNAL_ENABLED: True,
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.device_a": {"sensor": "sensor.sig_a"}
            },
        },
    )
    await _ticks(hass, freezer, 4)
    assert hass.states.get(SUMMARY).attributes["signal_levels"]  # attr is live
    changed: list[str] = []
    hass.bus.async_listen(
        EVENT_STATE_CHANGED, lambda e: changed.append(e.data["entity_id"])
    )
    for i in range(10):  # value moves, stays in the 'good' band
        hass.states.async_set(
            "sensor.sig_a", str(-50 - i % 3), {"unit_of_measurement": "dBm"}
        )
        await _ticks(hass, freezer, 1)
    assert changed.count(SUMMARY) == 0


async def test_combined_lists_indefinite_suppression(mock_hass) -> None:
    """Card treats key presence as suppressed; None = indefinite (audit A5).

    MUTATION: restore `and d.suppress_until is not None` -> key missing -> red.
    """
    hass = mock_hass
    await _setup(hass)
    await hass.services.async_call(
        DOMAIN,
        "suppress_indefinitely",
        {"entity_id": "binary_sensor.device_a"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "suppress",
        {"entity_id": "binary_sensor.device_b", "duration": 30},
        blocking=True,
    )
    await hass.async_block_till_done()
    until = hass.states.get(SUMMARY).attributes["suppressed_until"]
    assert "binary_sensor.device_a" in until
    assert until["binary_sensor.device_a"] is None
    assert isinstance(until["binary_sensor.device_b"], str)


async def test_combined_ne_list_includes_suppressed_ne(mock_hass) -> None:
    """Card hides NE rows by this list; a suppressed NE must stay in it (audit A4).

    MUTATION: restore `_eids(non_essential_entities)` (excludes suppressed) -> red.
    """
    hass = mock_hass
    ga = _group(
        "ga",
        "GA",
        ["binary_sensor.device_a", "binary_sensor.device_c"],
        ne=["binary_sensor.device_c"],
    )
    ga.add_to_hass(hass)
    _group("gb", "GB", ["binary_sensor.device_b"]).add_to_hass(hass)
    _combined("cc", "CC", ["ga", "gb"]).add_to_hass(hass)
    assert await hass.config_entries.async_setup("ga")
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN,
        "suppress_indefinitely",
        {"entity_id": "binary_sensor.device_c"},
        blocking=True,
    )
    await hass.async_block_till_done()
    attrs = hass.states.get(SUMMARY).attributes
    assert attrs["non_essential_entities"] == ["binary_sensor.device_c"]
    g = hass.states.get("sensor.entity_availability_ga_group_summary").attributes
    assert g["non_essential_entities"] == attrs["non_essential_entities"]  # parity


async def test_member_signal_ignores_non_members(mock_hass) -> None:
    """Only this combined's own members trigger a re-read (no fan-out writes)."""
    from unittest.mock import MagicMock

    hass = mock_hass
    await _setup(hass)
    ent = hass.data["entity_components"]["sensor"].get_entity(SUMMARY)
    spy = MagicMock()
    ent._on_coordinator_update = spy
    ent._on_member_changed("not_a_member")
    spy.assert_not_called()
    ent._on_member_changed("ga")
    spy.assert_called_once()


async def test_member_setup_signal_resubscribes(mock_hass) -> None:
    """All members unloaded then one set up again: only the setup-time
    SIGNAL_MEMBER_CHANGED re-attaches the (non-polling) combined entities.

    MUTATION: drop the async_dispatcher_send in async_setup_entry -> stays unavailable.
    """
    hass = mock_hass
    await _setup(hass)
    assert await hass.config_entries.async_unload("ga")
    assert await hass.config_entries.async_unload("gb")
    await hass.async_block_till_done()
    assert hass.states.get(OFF_COUNT).state == STATE_UNAVAILABLE
    assert await hass.config_entries.async_setup("ga")
    await hass.async_block_till_done()
    assert hass.states.get(OFF_COUNT).state != STATE_UNAVAILABLE
    assert hass.states.get(ANY_OFF).state != STATE_UNAVAILABLE
    ent = hass.data["entity_components"]["sensor"].get_entity(OFF_COUNT)
    assert ent._subs["ga"][0] is hass.data[DOMAIN]["ga"]


async def test_combined_summary_republishes_flat_count_swap(mock_hass) -> None:
    """No poll heals the unrecorded lists any more: a swap that keeps every count
    flat (A recovers as B goes offline in one refresh) and a rename must write.

    MUTATION: drop _ea_statesig from CombinedGroupSensor._ea_dedup_attrs -> red.
    """
    hass = mock_hass
    await _setup(hass)
    ga, gb = hass.data[DOMAIN]["ga"], hass.data[DOMAIN]["gb"]
    ga.device_states["binary_sensor.device_a"].is_offline = True
    ga.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get(SUMMARY).attributes["offline_entities"] == [
        "binary_sensor.device_a"
    ]
    ga.device_states["binary_sensor.device_a"].is_offline = False
    gb.device_states["binary_sensor.device_b"].is_offline = True
    ga.async_update_listeners()
    gb.async_update_listeners()
    await hass.async_block_till_done()
    attrs = hass.states.get(SUMMARY).attributes
    assert attrs["offline"] == 1  # count flat ...
    assert attrs["offline_entities"] == ["binary_sensor.device_b"]  # ... list moved

    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "New A"})
    ga.async_update_listeners()
    await hass.async_block_till_done()
    names = hass.states.get(SUMMARY).attributes["display_names"]
    assert names["binary_sensor.device_a"] == "New A"


async def test_split_row_ne_and_suppression_are_per_row(mock_hass) -> None:
    """Same entity NE in GA, essential in GB -> two combined rows sharing one
    entity_id. NE and suppression must be identified per ROW KEY (card reads
    non_essential_rows / suppressed_until by row key).

    MUTATION: emit non_essential_rows from entity ids -> both rows NE -> red.
    """
    hass = mock_hass
    _group(
        "ga", "GA", ["binary_sensor.device_a"], ne=["binary_sensor.device_a"]
    ).add_to_hass(hass)
    _group("gb", "GB", ["binary_sensor.device_a"]).add_to_hass(hass)
    _combined("cc", "CC", ["ga", "gb"]).add_to_hass(hass)
    assert await hass.config_entries.async_setup("ga")
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN,
        "suppress_indefinitely",
        {"entity_id": "binary_sensor.device_a", "group": "ga"},
        blocking=True,
    )
    await hass.async_block_till_done()
    attrs = hass.states.get(SUMMARY).attributes
    rows = attrs["entities_collapsed"]
    assert len(rows) == 2, rows  # split
    ne_rows = attrs["non_essential_rows"]
    assert len(ne_rows) == 1 and ne_rows[0] in rows
    (essential_row,) = [r for r in rows if r not in ne_rows]
    assert essential_row not in attrs["suppressed_until"]
    assert ne_rows[0] in attrs["suppressed_until"]


async def test_device_map_cache_misses_on_reloaded_member_same_generation(
    mock_hass,
) -> None:
    """A reloaded member restarts its generation under the same entry_id; the
    shared device-map cache must not serve the dead coordinator's map when the
    generations happen to match.

    MUTATION: key the device map on entry_ids instead of coordinator objects -> red.
    """
    hass = mock_hass
    await _setup(hass)
    ent = hass.data["entity_components"]["sensor"].get_entity(SUMMARY)
    old = hass.data[DOMAIN]["ga"]
    ent._build_device_map(ent._active_coordinators())  # cache under old coord
    store = ent._dm_store()
    stale = dict(store)
    gen = old.collapse_generation

    await hass.config_entries.async_reload("ga")
    await hass.async_block_till_done()
    new = hass.data[DOMAIN]["ga"]
    new._collapse_generation = gen  # same entry_id, same generation
    new.device_states["binary_sensor.device_a"].is_offline = True
    store.clear()
    store.update(stale)  # the dead coordinator's map is what's cached

    merged = ent._build_device_map(ent._active_coordinators())
    assert merged["binary_sensor.device_a"].is_offline is True


async def test_attrs_memo_misses_on_reloaded_member_same_generation(
    mock_hass,
) -> None:
    """Raw attr reads (templates/UI) honor the memo key; it must include the
    coordinator identity for the same reason as the device-map cache.

    MUTATION: key the attrs memo on entry_ids instead of coordinator objects -> red.
    """
    hass = mock_hass
    await _setup(hass)
    ent = hass.data["entity_components"]["sensor"].get_entity(SUMMARY)
    old = hass.data[DOMAIN]["ga"]
    assert ent.extra_state_attributes["offline_entities"] == []
    memo = (ent._attrs_cache_key, ent._attrs_cache)
    gen = old.collapse_generation

    await hass.config_entries.async_reload("ga")
    await hass.async_block_till_done()
    new = hass.data[DOMAIN]["ga"]
    new._collapse_generation = gen
    new.device_states["binary_sensor.device_a"].is_offline = True
    ent._attrs_cache_key, ent._attrs_cache = memo  # dead coordinator's memo
    ent._dm_store().clear()

    assert ent.extra_state_attributes["offline_entities"] == ["binary_sensor.device_a"]


async def test_combined_ok_signal_entities_order_is_stable(mock_hass) -> None:
    """ok_signal_entities feeds the write-dedup statesig: set-iteration order
    must not leak into it (a reorder alone would force a spurious write).

    MUTATION: restore `_eids(list(ok_signal_eids))` -> unsorted -> red.
    """
    hass = mock_hass
    for e in ("binary_sensor.device_c", "binary_sensor.device_a"):
        hass.states.async_set(
            e.replace("binary_sensor.", "sensor.sig_"),
            "-70",
            {"unit_of_measurement": "dBm"},
        )
    ga = _group("ga", "GA", ["binary_sensor.device_c", "binary_sensor.device_a"])
    ga.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        ga,
        data={
            **ga.data,
            CONF_SIGNAL_ENABLED: True,
            CONF_SIGNAL_ENTITY_MAP: {
                e: {"sensor": e.replace("binary_sensor.", "sensor.sig_")}
                for e in ("binary_sensor.device_c", "binary_sensor.device_a")
            },
        },
    )
    _group("gb", "GB", ["binary_sensor.device_b"]).add_to_hass(hass)
    _combined("cc", "CC", ["ga", "gb"]).add_to_hass(hass)
    assert await hass.config_entries.async_setup("ga")
    await hass.async_block_till_done()
    ok = hass.states.get(SUMMARY).attributes["ok_signal_entities"]
    assert ok == sorted(ok) and len(ok) == 2, ok


def test_any_offline_attrs_dedup_shared_entity(mock_hass) -> None:
    """A29: an entity offline in two member groups is listed/counted once,
    matching the combined offline_count sensor.

    MUTATION: drop the dict.fromkeys dedup in the binary attrs -> red.
    """
    from custom_components.entity_availability.combined_binary_sensor import (
        CombinedGroupAnyOfflineBinarySensor,
    )
    from custom_components.entity_availability.combined_sensor import (
        CombinedOfflineCountSensor,
    )
    from custom_components.entity_availability.models import DeviceState
    from tests.test_combined_device_map_hoist import _coord

    ga, gb = _group("ga", "A", ["sensor.x"]), _group("gb", "B", ["sensor.x"])
    mock_hass.data[DOMAIN] = {
        "ga": _coord(
            mock_hass, ga, {"sensor.x": DeviceState("sensor.x", is_offline=True)}
        ),
        "gb": _coord(
            mock_hass, gb, {"sensor.x": DeviceState("sensor.x", is_offline=True)}
        ),
    }
    ce = _combined("cc", "C", ["ga", "gb"])
    attrs = CombinedGroupAnyOfflineBinarySensor(
        mock_hass, ce, "C", "c", ["ga", "gb"]
    ).extra_state_attributes
    count = CombinedOfflineCountSensor(
        mock_hass, ce, "C", "c", ["ga", "gb"]
    ).native_value
    assert attrs == {"offline_entities": ["sensor.x"], "offline_count": 1}
    assert count == 1


async def test_combined_summary_exposes_entry_id(mock_hass) -> None:
    """A15: the card's actions target the combined entry id (services expand it
    to each member). MUTATION: drop the entry_id attr -> red."""
    await _setup(mock_hass)
    assert mock_hass.states.get(SUMMARY).attributes["entry_id"] == "cc"


def test_any_offline_attrs_collapse_like_offline_count(mock_hass) -> None:
    """A collapse-active member with 2 offline entities on one device = 1 row."""
    from unittest.mock import MagicMock, patch

    from custom_components.entity_availability.combined_binary_sensor import (
        CombinedGroupAnyOfflineBinarySensor,
    )
    from custom_components.entity_availability.combined_sensor import (
        CombinedOfflineCountSensor,
    )
    from custom_components.entity_availability.models import DeviceState
    from tests.test_combined_sensor import (
        TestCombinedRecentlyCollapse,
        _make_combined_entry,
    )

    h = TestCombinedRecentlyCollapse()
    eids = ["binary_sensor.ca", "binary_sensor.cb"]
    entry_a = h._collapse_entry("c_entry_a", "Group A", eids)
    coord_a = h._coord(
        mock_hass,
        entry_a,
        {e: DeviceState(entity_id=e, is_offline=True) for e in eids},
    )
    mock_hass.data[DOMAIN] = {"c_entry_a": coord_a}
    combined = _make_combined_entry("c_combined", "Combined", ["c_entry_a"])
    ent = MagicMock(device_id="shared_dev")
    dev = MagicMock(name_by_user=None)
    dev.name = "D"
    cnt = CombinedOfflineCountSensor(
        mock_hass, combined, "Combined", "combined", ["c_entry_a"]
    )
    b = CombinedGroupAnyOfflineBinarySensor(
        mock_hass, combined, "Combined", "combined", ["c_entry_a"]
    )
    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=MagicMock(async_get=MagicMock(return_value=ent)),
        ),
        patch(
            "custom_components.entity_availability.helpers.dr.async_get",
            return_value=MagicMock(async_get=MagicMock(return_value=dev)),
        ),
    ):
        n = cnt.native_value
        attrs = b.extra_state_attributes
        cnt_entities = cnt.extra_state_attributes["entities"]
        assert b.is_on
    assert n == 1
    assert attrs["offline_count"] == n
    assert attrs["offline_entities"] == cnt_entities
