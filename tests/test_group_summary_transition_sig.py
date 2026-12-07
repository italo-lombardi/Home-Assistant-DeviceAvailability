"""A45: the per-group summary republishes entity lists on a flat-count swap."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.const import DOMAIN


def _summary_id(hass: HomeAssistant) -> str:
    reg = er.async_get(hass)
    return next(
        e.entity_id
        for e in reg.entities.values()
        if e.platform == DOMAIN and e.unique_id.endswith("_group_summary")
    )


async def test_low_battery_swap_republishes_list(mock_hass: HomeAssistant) -> None:
    """A charges as B drains in one refresh: low_battery count stays 1, the list
    must still move. MUTATION: drop _ea_statesig from the summary compare -> red.
    """
    hass = mock_hass
    hass.states.async_set("sensor.bat_a", "5")
    hass.states.async_set("sensor.bat_b", "90")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="G",
        entry_id="a45",
        data={
            "group_name": "G",
            "entities": ["binary_sensor.device_a", "binary_sensor.device_b"],
            "bad_states": ["unavailable"],
            "cooldown": 0,
            "staleness_threshold": 0,
            "battery_threshold": 20,
            "availability_windows": ["today"],
            "battery_entity_map": {
                "binary_sensor.device_a": "sensor.bat_a",
                "binary_sensor.device_b": "sensor.bat_b",
            },
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = hass.data[DOMAIN][entry.entry_id]
    sid = _summary_id(hass)
    await coord.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(sid).attributes["low_battery_entities"] == [
        "binary_sensor.device_a"
    ]

    hass.states.async_set("sensor.bat_a", "95")
    hass.states.async_set("sensor.bat_b", "3")
    await hass.async_block_till_done()
    await coord.async_refresh()
    await hass.async_block_till_done()

    attrs = hass.states.get(sid).attributes
    assert attrs["low_battery"] == 1
    assert attrs["low_battery_entities"] == ["binary_sensor.device_b"]
