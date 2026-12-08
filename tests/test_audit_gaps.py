"""Test-only coverage gaps found by the audit (A20, A21, A42, A43, A44).

Each test pins behaviour the code already has but no other test guards; the
docstring names the mutation that turns it red.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.entity_availability.combined_sensor import CombinedGroupSensor
from custom_components.entity_availability.const import (
    CONF_BAD_STATES,
    CONF_BATTERY_ENTITY_MAP,
    CONF_BATTERY_THRESHOLD,
    CONF_COMBINED_GROUPS,
    CONF_COOLDOWN,
    CONF_ENTITIES,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    CONF_SIGNAL_ENABLED,
    CONF_SIGNAL_ENTITY_MAP,
    CONF_STALENESS_THRESHOLD,
    DEFAULT_COOLDOWN,
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    ENTRY_TYPE_GROUP,
    EVENT_LOW_BATTERY,
    EVENT_OFFLINE,
    EVENT_STALE,
    STARTUP_GRACE_PERIOD,
)
from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)
from custom_components.entity_availability.helpers import resolve_label_members
from custom_components.entity_availability.models import DeviceState
from tests.test_coordinator import _make_label_group


async def test_startup_grace_does_not_gate_non_offline_edges(
    mock_hass, mock_config_data
) -> None:
    """A20: startup grace gates ONLY the offline edge (BEHAVIOR_REFERENCE section 3).

    Mutation proven red: in coordinator.py `_async_update_data`, insert
    `if self._startup_time is not None and (now - self._startup_time)
    .total_seconds() < STARTUP_GRACE_PERIOD: pending_events = []` just before
    `touched = {cat for _, _, cat in pending_events}` -> the stale /
    low_battery assertions fail.
    """
    hass = mock_hass
    data = dict(mock_config_data)
    data[CONF_STALENESS_THRESHOLD] = 10
    data[CONF_BATTERY_THRESHOLD] = 20
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="G",
        data=data,
        entry_id="grace_edges",
        unique_id=f"{DOMAIN}_grace_edges",
    )
    hass.states.async_set(
        "binary_sensor.device_a", STATE_ON, {"friendly_name": "A", "battery_level": 5}
    )
    hass.states.async_set("binary_sensor.device_b", STATE_UNAVAILABLE)
    fired: dict[str, list] = {EVENT_STALE: [], EVENT_LOW_BATTERY: [], EVENT_OFFLINE: []}
    for name, bucket in fired.items():
        hass.bus.async_listen(name, lambda e, b=bucket: b.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._startup_time = datetime.now(timezone.utc)  # inside grace
        coord._last_update = None
        await coord._async_update_data()
        now = datetime.now(timezone.utc)
        coord._device_states["binary_sensor.device_a"].last_changed = now - timedelta(
            minutes=30
        )
        coord._device_states["binary_sensor.device_b"].cooldown_start = now - timedelta(
            seconds=DEFAULT_COOLDOWN + 10
        )
        await coord._async_update_data()
        await hass.async_block_till_done()

    assert [e.data["entity_id"] for e in fired[EVENT_STALE]] == [
        "binary_sensor.device_a"
    ]
    assert [e.data["entity_id"] for e in fired[EVENT_LOW_BATTERY]] == [
        "binary_sensor.device_a"
    ]
    assert fired[EVENT_OFFLINE] == []  # grace still suppresses the offline edge
    assert coord.device_states["binary_sensor.device_b"].is_offline is False


async def test_custom_bad_states_honoured(mock_hass, mock_config_data) -> None:
    """A21: a custom bad_states list drives offline detection; missing is always bad.

    Mutation proven red: coordinator.py:139 hard-wire
    `self._bad_states = DEFAULT_BAD_STATES` -> `assert coord._bad_states ==
    ["off"]` and the plug_a / plug_b assertions fail. (Missing-entity half:
    `state is None or` -> `state is not None and` at :1387/:1447 fails plug_c.)
    """
    hass = mock_hass
    data = dict(mock_config_data)
    data[CONF_ENTITIES] = ["switch.plug_a", "switch.plug_b", "switch.plug_c"]
    data[CONF_BAD_STATES] = ["off"]
    data[CONF_COOLDOWN] = 0
    hass.states.async_set("switch.plug_a", "off")
    hass.states.async_set("switch.plug_b", "unavailable")  # plug_c: no state at all
    entry = MockConfigEntry(domain=DOMAIN, title="P", data=data, entry_id="a21")
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        assert coord._bad_states == ["off"]
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        for _ in range(2):
            coord._last_update = None
            await coord._async_update_data()
        ds = coord.device_states
        assert ds["switch.plug_a"].is_offline is True  # custom 'off' is bad
        assert ds["switch.plug_b"].is_offline is False  # 'unavailable' not in list
        assert ds["switch.plug_c"].is_offline is True  # missing always bad
        hass.states.async_set("switch.plug_a", "on")
        coord._last_update = None
        await coord._async_update_data()
        assert ds["switch.plug_a"].is_offline is False


@pytest.fixture
def relay_coordinators(mock_hass: HomeAssistant):
    """Two member-group coordinators (a1 offline-able, b1) plus a combined entry."""
    coords = []
    for entry_id, name, ents in (
        ("entry_a", "Group A", ["binary_sensor.a1"]),
        ("entry_b", "Group B", ["binary_sensor.b1"]),
    ):
        entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title=name,
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: name,
                CONF_ENTITIES: ents,
            },
            entry_id=entry_id,
            unique_id=f"{DOMAIN}_{entry_id}",
        )
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord = EntityAvailabilityCoordinator(mock_hass, entry)
        coord._device_states = {e: DeviceState(entity_id=e) for e in ents}
        coord.async_add_listener = lambda cb, ctx=None: lambda: None
        coords.append(coord)
    return coords


async def test_relay_low_battery_count_not_offline_gated(
    mock_hass, relay_coordinators
) -> None:
    """A42: the combined relay's low_battery count is NOT offline-gated.

    A low-battery entity that is also offline still counts in the relayed
    `low_battery_count` / `low_battery_entities` (event-set semantics), unlike
    the offline-gated summary attribute.

    Mutation proven red: combined_sensor.py `_RELAY_PREDICATES["low_battery"]`
    `lambda d: d.is_low_battery` -> `lambda d: d.is_low_battery and not
    d.is_offline` -> count is 1, entities lacks a1.
    """
    combined_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Combined",
            CONF_COMBINED_GROUPS: ["entry_a", "entry_b"],
        },
        entry_id="combined_1",
        unique_id=f"{DOMAIN}_combined_x",
    )
    mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in relay_coordinators}
    sensor = CombinedGroupSensor(
        mock_hass, combined_entry, "Combined", "combined", ["entry_a", "entry_b"]
    )
    sensor.async_write_ha_state = lambda: None
    await sensor.async_added_to_hass()

    a1 = relay_coordinators[0]._device_states["binary_sensor.a1"]
    a1.is_low_battery = True
    a1.is_offline = True
    relay_coordinators[1]._device_states["binary_sensor.b1"].is_low_battery = True

    events = async_capture_events(mock_hass, EVENT_LOW_BATTERY)
    mock_hass.bus.async_fire(
        EVENT_LOW_BATTERY,
        {
            "entity_id": "binary_sensor.b1",
            "group": "src",
            "entry_id": "entry_b",
            "battery_level": 9,
        },
    )
    await mock_hass.async_block_till_done()

    combined = [e for e in events if e.data["entry_id"] == "combined_1"]
    assert len(combined) == 1
    assert combined[0].data["low_battery_count"] == 2
    assert set(combined[0].data["low_battery_entities"]) == {
        "binary_sensor.a1",
        "binary_sensor.b1",
    }
    # the summary attribute IS offline-gated: only b1 counts there
    assert sensor.extra_state_attributes["low_battery"] == 1


async def test_offline_poll_fires_stale_recovered_and_signal_ok(
    mock_hass, mock_config_data
) -> None:
    """A43: the poll on which an entity goes offline also fires stale_recovered
    and signal_ok (their recovery edges are not offline-gated); battery stays quiet.

    Mutation proven red (each separately), in coordinator.py
    `_async_update_data`: (M1) add `and not is_bad` to the
    `elif not is_stale and device.is_stale:` stale_recovered branch -> no
    stale_recovered; (M2) add `and not is_bad` to the
    `elif not signal_poor and was_poor:` signal_ok branch -> no signal_ok.
    """
    entity = "binary_sensor.device_a"
    hass = mock_hass
    data = dict(mock_config_data)
    data[CONF_COOLDOWN] = 0
    data[CONF_STALENESS_THRESHOLD] = 10
    data[CONF_BATTERY_ENTITY_MAP] = {entity: "sensor.a_batt"}
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {entity: {"sensor": "sensor.a_rssi"}}
    entry = MockConfigEntry(
        version=1, domain=DOMAIN, title="Test Group", data=data, entry_id="e_a43"
    )
    old = datetime.now(timezone.utc) - timedelta(minutes=30)
    hass.states._states[entity] = State(
        entity, STATE_ON, last_changed=old, last_updated=old
    )
    hass.states.async_set("sensor.a_batt", "5")
    hass.states.async_set("sensor.a_rssi", "-95", {"unit_of_measurement": "dBm"})

    fired: list[str] = []
    hass.bus.async_listen("*", lambda e: fired.append(e.event_type))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        await coord._async_update_data()
        dev = coord.device_states[entity]
        # Seed the poor-signal flag directly (skips the N=2 debounce).
        dev.prev_signal_poor = True
        dev.signal_quality = "poor"
        assert dev.is_stale and dev.is_low_battery and not dev.is_offline

        # One poll: entity, RSSI and battery all go unavailable.
        for eid in (entity, "sensor.a_batt", "sensor.a_rssi"):
            hass.states.async_set(eid, STATE_UNAVAILABLE)
        dev.last_changed = None  # the state listener would stamp the fresh change
        fired.clear()
        await coord._async_update_data()
        await hass.async_block_till_done()

    ea = {t.removeprefix(f"{DOMAIN}_") for t in fired if t.startswith(DOMAIN)}
    assert ea == {"offline", "stale_recovered", "signal_ok"}, fired
    assert dev.is_offline and not dev.is_stale and not dev.prev_signal_poor
    assert dev.is_low_battery is True  # battery quiet: no battery_ok
    assert dev.battery_level is None


async def test_label_group_multiple_monitor_labels_union(hass: HomeAssistant) -> None:
    """A44: a label group with several monitor labels monitors the UNION of
    members (order preserved, deduplicated), including a device-label B member
    and an entity carrying both labels.

    Mutation proven red: coordinator.py `resolve_label_members(self.hass,
    self._label_ids)` -> `self._label_ids[:1]` (monitored set misses B-only
    members); helpers.py `resolve_label_members` looping `labels[:1]` also
    fails the helper-level assertions.
    """
    reg = lr.async_get(hass)
    a = reg.async_create("LA").label_id
    b = reg.async_create("LB").label_id
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    cfg = MockConfigEntry(domain="t")
    cfg.add_to_hass(hass)
    dev = dev_reg.async_get_or_create(
        config_entry_id=cfg.entry_id, identifiers={("t", "d")}
    )
    dev_reg.async_update_device(dev.id, labels={b})
    ents = {}
    for key in ("e1", "e2", "e3", "e4", "e5"):
        ents[key] = ent_reg.async_get_or_create(
            "binary_sensor",
            "t",
            key,
            suggested_object_id=key,
            device_id=dev.id if key in ("e3", "e5") else None,
        ).entity_id
    ent_reg.async_update_entity(ents["e1"], labels={a})
    ent_reg.async_update_entity(ents["e2"], labels={b})
    ent_reg.async_update_entity(ents["e4"], labels={a, b})
    ent_reg.async_update_entity(ents["e5"], labels={a})  # device label B + direct A
    want = {f"binary_sensor.{k}" for k in ("e1", "e2", "e3", "e4", "e5")}

    got = resolve_label_members(hass, [a, b])
    assert set(got) == want
    assert len(got) == len(set(got))  # deduplicated (e4 / e5 match both labels)
    assert got.index("binary_sensor.e1") < got.index("binary_sensor.e2")  # A before B
    assert got.index("binary_sensor.e5") < got.index(
        "binary_sensor.e3"
    )  # direct A first
    assert set(resolve_label_members(hass, [a])) != want
    assert set(resolve_label_members(hass, [b])) != want
    assert set(_make_label_group(hass, [a, b]).monitored_entities) == want
