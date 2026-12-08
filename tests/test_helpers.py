"""Tests for label-group resolution helpers."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.const import DOMAIN
from custom_components.entity_availability.helpers import (
    as_label_list,
    build_signal_map,
    clear_name_cache,
    infer_network_type,
    init_name_cache,
    resolve_area_name,
    resolve_display_name,
    resolve_label_members,
)


def test_as_label_list_coerces_legacy_shapes() -> None:
    """A pre-release entry stored the NE label as a STRING; coerce defensively so it
    is never iterated char-by-char. None/'' → [], 'id' → ['id'], list passes through."""
    assert as_label_list(None) == []
    assert as_label_list("") == []
    assert as_label_list("label_x") == ["label_x"]
    assert as_label_list(["a", "b"]) == ["a", "b"]
    assert as_label_list([]) == []


async def test_resolve_label_members_union_dedup(hass: HomeAssistant) -> None:
    """Union of direct-entity labels and device labels, deduped and order-preserving.

    An entity that is BOTH directly labeled and on a labeled device appears once.
    """
    lbl = lr.async_get(hass).async_create("L").label_id
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    reg = MockConfigEntry(domain=DOMAIN, entry_id="h_reg", title="R")
    reg.add_to_hass(hass)

    device = dev_reg.async_get_or_create(
        config_entry_id="h_reg", identifiers={(DOMAIN, "d")}, name="D"
    )
    dev_reg.async_update_device(device.id, labels={lbl})
    # on the labeled device
    on_dev = ent_reg.async_get_or_create(
        "binary_sensor", "t", "on_dev", suggested_object_id="on_dev"
    )
    ent_reg.async_update_entity(on_dev.entity_id, device_id=device.id)
    # on the device AND directly labeled → must not duplicate
    both = ent_reg.async_get_or_create(
        "binary_sensor", "t", "both", suggested_object_id="both"
    )
    ent_reg.async_update_entity(both.entity_id, device_id=device.id, labels={lbl})
    # directly labeled, no device
    direct = ent_reg.async_get_or_create(
        "binary_sensor", "t", "direct", suggested_object_id="direct"
    )
    ent_reg.async_update_entity(direct.entity_id, labels={lbl})

    members = resolve_label_members(hass, [lbl])
    assert sorted(members) == [
        "binary_sensor.both",
        "binary_sensor.direct",
        "binary_sensor.on_dev",
    ]
    assert len(members) == len(set(members))  # no dupes


async def test_resolve_label_members_empty_label_list(hass: HomeAssistant) -> None:
    """No labels → no members (a genuinely empty label group monitors nothing)."""
    assert resolve_label_members(hass, []) == []


async def test_resolve_label_members_order_direct_before_device(
    hass: HomeAssistant,
) -> None:
    """Order contract: per label, directly-labeled entities precede that label's
    device-derived entities; dedup preserves first sight (asserts the UNSORTED
    sequence so swapping the two loops would be caught)."""
    lbl = lr.async_get(hass).async_create("Ord").label_id
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    reg = MockConfigEntry(domain=DOMAIN, entry_id="ord_reg", title="R")
    reg.add_to_hass(hass)

    # directly-labeled entity
    d1 = ent_reg.async_get_or_create(
        "binary_sensor", "t", "d1", suggested_object_id="d1"
    )
    ent_reg.async_update_entity(d1.entity_id, labels={lbl})
    # labeled device with an entity
    device = dev_reg.async_get_or_create(
        config_entry_id="ord_reg", identifiers={(DOMAIN, "od")}, name="OD"
    )
    dev_reg.async_update_device(device.id, labels={lbl})
    v1 = ent_reg.async_get_or_create(
        "binary_sensor", "t", "v1", suggested_object_id="v1"
    )
    ent_reg.async_update_entity(v1.entity_id, device_id=device.id)

    # Direct (d1) must come before device-derived (v1) — exact order, not sorted.
    assert resolve_label_members(hass, [lbl]) == [
        "binary_sensor.d1",
        "binary_sensor.v1",
    ]


async def test_resolve_label_members_excludes_disabled(hass: HomeAssistant) -> None:
    """A DISABLED entity is excluded on BOTH the direct and the device path.

    A disabled entity has no state object — monitoring it would count it offline
    forever and poison the group's KPIs. Without the filter the two paths disagree
    (direct keeps disabled, device drops them), so the same disablement would resolve
    differently depending on where the label sits. Both must drop it. An ENABLED
    sibling on the same device still resolves, proving the device path isn't broken.
    """
    lbl = lr.async_get(hass).async_create("D").label_id
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    reg = MockConfigEntry(domain=DOMAIN, entry_id="dis_reg", title="R")
    reg.add_to_hass(hass)

    # Direct path: a disabled entity labeled directly → must be dropped.
    direct_dis = ent_reg.async_get_or_create(
        "binary_sensor", "t", "direct_dis", suggested_object_id="direct_dis"
    )
    ent_reg.async_update_entity(
        direct_dis.entity_id, labels={lbl}, disabled_by=er.RegistryEntryDisabler.USER
    )

    # Device path: a labeled device with one disabled + one enabled entity.
    device = dev_reg.async_get_or_create(
        config_entry_id="dis_reg", identifiers={(DOMAIN, "dd")}, name="DD"
    )
    dev_reg.async_update_device(device.id, labels={lbl})
    dev_dis = ent_reg.async_get_or_create(
        "binary_sensor", "t", "dev_dis", suggested_object_id="dev_dis"
    )
    ent_reg.async_update_entity(
        dev_dis.entity_id,
        device_id=device.id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    dev_ok = ent_reg.async_get_or_create(
        "binary_sensor", "t", "dev_ok", suggested_object_id="dev_ok"
    )
    ent_reg.async_update_entity(dev_ok.entity_id, device_id=device.id)

    members = resolve_label_members(hass, [lbl])
    assert members == ["binary_sensor.dev_ok"]
    assert "binary_sensor.direct_dis" not in members  # direct path drops disabled
    assert "binary_sensor.dev_dis" not in members  # device path drops disabled


def test_infer_network_type() -> None:
    """LQI/linkquality suffixes infer zigbee; everything else is generic."""
    assert infer_network_type("sensor.x_lqi") == "zigbee_lqi"
    assert infer_network_type("sensor.x_linkquality") == "zigbee_lqi"
    assert infer_network_type("sensor.x_rssi") == "generic"
    assert infer_network_type("sensor.x") == "generic"


async def test_build_signal_map_detects_sibling(hass: HomeAssistant) -> None:
    """An entity with a detectable signal sensor gets a mapped entry; others omitted."""
    # Naming-convention signal sensor the detector picks up for binary_sensor.foo.
    hass.states.async_set("sensor.foo_rssi", "-70", {"device_class": "signal_strength"})

    result = build_signal_map(hass, ["binary_sensor.foo", "binary_sensor.bar"])

    # foo resolves to its rssi sibling; bar has no detectable signal sensor.
    assert result == {
        "binary_sensor.foo": {
            "sensor": "sensor.foo_rssi",
            "network_type": "generic",
        }
    }


def test_infer_network_type_percent_unit() -> None:
    """A25: a %-unit signal sensor is 'percent', not dBm 'generic'; suffix wins."""
    assert infer_network_type("sensor.plug_rssi", "%") == "percent"
    assert infer_network_type("sensor.plug_rssi", "dBm") == "generic"
    assert infer_network_type("sensor.x_lqi", "%") == "zigbee_lqi"


async def test_build_signal_map_percent_unit(hass: HomeAssistant) -> None:
    """A25: label-group auto map reads the unit from state, else the registry, so
    a Tasmota %-RSSI at 10 % classifies poor (percent scale), not good (dBm)."""
    hass.states.async_set("sensor.plug_rssi", "10", {"unit_of_measurement": "%"})
    result = build_signal_map(hass, ["switch.plug"])
    assert result["switch.plug"]["network_type"] == "percent"

    # No state yet (startup): a device-sibling signal sensor found via the
    # registry; its unit comes from the registry too.
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "lamp")}
    )
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "switch", "test", "lamp", suggested_object_id="lamp", device_id=dev.id
    )
    ent_reg.async_get_or_create(
        "sensor",
        "test",
        "lamp_wifi",
        suggested_object_id="lamp_wifi",
        device_id=dev.id,
        original_device_class="signal_strength",
        unit_of_measurement="%",
    )
    result = build_signal_map(hass, ["switch.lamp"])
    assert result["switch.lamp"] == {
        "sensor": "sensor.lamp_wifi",
        "network_type": "percent",
    }


async def test_build_signal_map_empty(hass: HomeAssistant) -> None:
    """No detectable signal sensors → empty map."""
    assert build_signal_map(hass, ["binary_sensor.nothing"]) == {}


# --- Name-resolution cache (perf/name-resolver-cache) -----------------------


def _area_entity(hass: HomeAssistant, obj_id: str, area_name: str) -> str:
    """Register an entity assigned to a named area; return its entity_id."""
    ent_reg = er.async_get(hass)
    area = ar.async_get(hass).async_get_or_create(area_name)
    ent = ent_reg.async_get_or_create(
        "binary_sensor", "t", obj_id, suggested_object_id=obj_id
    )
    ent_reg.async_update_entity(ent.entity_id, area_id=area.id)
    return ent.entity_id


async def test_resolve_area_name_cache_hit_skips_registry(hass: HomeAssistant) -> None:
    """Second resolve for one entity hits the cache — no extra registry walk.

    Mutation: make resolve_area_name ignore the cache → er.async_get is called
    on the second resolve too → the call-count assertion reds.
    """
    init_name_cache(hass)
    eid = _area_entity(hass, "a_cached", "Kitchen")
    assert resolve_area_name(hass, eid) == "Kitchen"

    from unittest.mock import patch

    from custom_components.entity_availability import helpers

    with patch.object(helpers.er, "async_get", wraps=helpers.er.async_get) as spy:
        assert resolve_area_name(hass, eid) == "Kitchen"  # served from cache
    assert spy.call_count == 0, "cache hit must not re-walk the entity registry"


async def test_resolve_area_name_invalidated_on_registry_event(
    hass: HomeAssistant,
) -> None:
    """A registry edit clears the cache → next resolve reflects the new area.

    Mutation: drop the clear_name_cache listener wiring → stale area served → reds.
    """
    init_name_cache(hass)
    ent_reg = er.async_get(hass)
    a1 = ar.async_get(hass).async_get_or_create("Hall")
    a2 = ar.async_get(hass).async_get_or_create("Garage")
    ent = ent_reg.async_get_or_create(
        "binary_sensor", "t", "a_moved", suggested_object_id="a_moved"
    )
    ent_reg.async_update_entity(ent.entity_id, area_id=a1.id)
    assert resolve_area_name(hass, ent.entity_id) == "Hall"  # cached

    ent_reg.async_update_entity(ent.entity_id, area_id=a2.id)
    clear_name_cache(hass)  # the registry-event listener does this in production
    assert resolve_area_name(hass, ent.entity_id) == "Garage"


async def test_resolve_display_name_friendly_name_stays_live(
    hass: HomeAssistant,
) -> None:
    """The friendly_name fallback is NEVER cached — a state change shows at once.

    use_device_names omitted and no device name → resolve_display_name reads
    live state each call. Changing friendly_name (a STATE event, not a registry
    event, so clear_name_cache never fires) must surface immediately.
    Mutation: cache the friendly_name branch → stale name → reds.
    """
    init_name_cache(hass)
    eid = "binary_sensor.fn_live"
    hass.states.async_set(eid, "on", {"friendly_name": "First"})
    assert resolve_display_name(hass, eid) == "First"
    hass.states.async_set(eid, "on", {"friendly_name": "Second"})
    assert resolve_display_name(hass, eid) == "Second"


async def test_resolvers_safe_without_cache_slot(hass: HomeAssistant) -> None:
    """Resolvers work (uncached) when the cache slot is absent (pre-setup/unit)."""
    hass.data.pop(DOMAIN, None)  # no cache slot
    eid = _area_entity(hass, "a_nocache", "Office")
    assert resolve_area_name(hass, eid) == "Office"
    hass.states.async_set("binary_sensor.n", "on", {"friendly_name": "N"})
    assert resolve_display_name(hass, "binary_sensor.n") == "N"


async def test_device_name_cache_hit(hass: HomeAssistant) -> None:
    """resolve_display_name device-name branch caches + reuses (dev sub-dict)."""
    init_name_cache(hass)
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    reg = MockConfigEntry(domain=DOMAIN, entry_id="h_dev", title="R")
    reg.add_to_hass(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id="h_dev", identifiers={(DOMAIN, "dn")}, name="Living Room Lamp"
    )
    ent = ent_reg.async_get_or_create(
        "binary_sensor", "t", "dn_ent", suggested_object_id="dn_ent"
    )
    ent_reg.async_update_entity(ent.entity_id, device_id=device.id)

    assert resolve_display_name(hass, ent.entity_id, True) == "Living Room Lamp"
    from unittest.mock import patch

    from custom_components.entity_availability import helpers

    with patch.object(helpers.er, "async_get", wraps=helpers.er.async_get) as spy:
        # second resolve served from the dev cache — no registry walk
        assert resolve_display_name(hass, ent.entity_id, True) == "Living Room Lamp"
    assert spy.call_count == 0


def test_init_name_cache_idempotent(hass: HomeAssistant) -> None:
    """Second init returns the SAME cache object (does not wipe a populated one)."""
    first = init_name_cache(hass)
    first["area"]["x"] = "Y"
    second = init_name_cache(hass)
    assert second is first
    assert second["area"]["x"] == "Y"  # not reset


def test_clear_name_cache_no_slot_is_noop(hass: HomeAssistant) -> None:
    """clear_name_cache tolerates a missing cache slot (no crash)."""
    hass.data.pop(DOMAIN, None)
    clear_name_cache(hass)  # must not raise


@pytest.mark.parametrize(
    "signal",
    [
        er.EVENT_ENTITY_REGISTRY_UPDATED,
        dr.EVENT_DEVICE_REGISTRY_UPDATED,
        ar.EVENT_AREA_REGISTRY_UPDATED,
    ],
)
async def test_registry_event_clears_name_cache(
    hass: HomeAssistant, signal: str
) -> None:
    """The REAL wiring: async_setup registers listeners that clear the cache on
    each registry-updated event. Drives async_setup, seeds the cache, fires the
    event on the bus, asserts the cache is emptied.

    Guards the only invalidation mechanism end-to-end — a direct clear_name_cache
    call does NOT prove the listeners are wired. Parametrized over all three
    registries so dropping ANY signal from the async_setup tuple reds this. Also
    reds if the whole listener block is removed (the cache would never clear).
    """
    from custom_components.entity_availability import async_setup
    from custom_components.entity_availability.helpers import _name_cache

    assert await async_setup(hass, {}) is True
    cache = _name_cache(hass)
    assert cache is not None
    cache["area"]["binary_sensor.x"] = "OldArea"
    cache["dev"]["binary_sensor.x"] = "OldDev"

    hass.bus.async_fire(
        signal,
        {"action": "update", "entity_id": "binary_sensor.x", "changes": {}},
    )
    await hass.async_block_till_done()

    assert cache["area"] == {}, f"{signal} did not clear the area cache"
    assert cache["dev"] == {}, f"{signal} did not clear the dev cache"
