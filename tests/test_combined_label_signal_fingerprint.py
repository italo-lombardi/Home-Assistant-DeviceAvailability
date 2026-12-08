"""A28: a label group's live (auto-built) signal map drives the combined merge.

A label member's signal map is auto-detected at runtime and never stored in
entry.data, so the combined fingerprint read {} for it and split an entity shared
with a static group of identical config into two rows.

MUTATION: read entry.data[CONF_SIGNAL_ENTITY_MAP] in _device_map_of -> 2 rows (signal on);
always read coord.signal_map -> 2 rows (signal off), red.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.combined_sensor import CombinedGroupSensor
from custom_components.entity_availability.const import (
    CONF_AVAILABILITY_WINDOWS,
    CONF_BAD_STATES,
    CONF_BATTERY_ENTITY_MAP,
    CONF_BATTERY_THRESHOLD,
    CONF_COMBINED_GROUPS,
    CONF_ENTITIES,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    CONF_LABELS,
    CONF_SIGNAL_ENABLED,
    CONF_SIGNAL_ENTITY_MAP,
    DEFAULT_AVAILABILITY_WINDOWS,
    DEFAULT_BAD_STATES,
    DEFAULT_BATTERY_THRESHOLD,
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    ENTRY_TYPE_GROUP,
    ENTRY_TYPE_LABEL,
)
from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)
from custom_components.entity_availability.models import DeviceState


@pytest.mark.parametrize("signal_on", [True, False])
async def test_label_member_live_signal_map_merges_shared_row(
    hass: HomeAssistant, signal_on: bool
) -> None:
    lbl = lr.async_get(hass).async_create("L").label_id
    ent = er.async_get(hass).async_get_or_create(
        "binary_sensor", "t", "x", suggested_object_id="x"
    )
    er.async_get(hass).async_update_entity(ent.entity_id, labels={lbl})
    hass.states.async_set("sensor.x_rssi", "-70", {"device_class": "signal_strength"})
    common = {
        CONF_BAD_STATES: DEFAULT_BAD_STATES,
        CONF_BATTERY_THRESHOLD: DEFAULT_BATTERY_THRESHOLD,
        CONF_BATTERY_ENTITY_MAP: {},
        CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
        CONF_SIGNAL_ENABLED: signal_on,
    }
    lg = MockConfigEntry(
        domain=DOMAIN,
        entry_id="lg",
        title="LG",
        data={
            CONF_GROUP_NAME: "LG",
            CONF_ENTRY_TYPE: ENTRY_TYPE_LABEL,
            CONF_LABELS: [lbl],
            **common,
        },
    )
    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_load_storage", new_callable=AsyncMock
        ),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        cl = EntityAvailabilityCoordinator(hass, lg)
        sg = MockConfigEntry(
            domain=DOMAIN,
            entry_id="sg",
            title="SG",
            data={
                CONF_GROUP_NAME: "SG",
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_ENTITIES: ["binary_sensor.x"],
                CONF_SIGNAL_ENTITY_MAP: dict(cl.signal_map) if signal_on else {},
                **common,
            },
        )
        cs = EntityAvailabilityCoordinator(hass, sg)
    assert cl.signal_map  # auto-detected either way
    if signal_on:
        assert cl.signal_map == cs.signal_map
    for c in (cl, cs):
        c._device_states = {"binary_sensor.x": DeviceState(entity_id="binary_sensor.x")}
    cb = MockConfigEntry(
        domain=DOMAIN,
        entry_id="cb",
        title="CB",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "CB",
            CONF_COMBINED_GROUPS: ["lg", "sg"],
        },
    )
    s = CombinedGroupSensor(hass, cb, "CB", "cb", ["lg", "sg"])
    merged, _, _ = s._device_map_of([cl, cs])
    assert sorted(merged) == ["binary_sensor.x"]
