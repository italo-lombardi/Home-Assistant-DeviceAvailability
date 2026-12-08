"""R2: a signal reading wobbling across the good/ok edge must not rewrite the summary.

MUTATION: put ok_signal_entities back in TRANSITION_KEYS -> 10 writes, red.
"""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.const import DOMAIN


async def test_good_ok_wobble_no_summary_write(mock_hass: HomeAssistant) -> None:
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on")
    hass.states.async_set("sensor.sig_a", "210")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="G",
        entry_id="wob",
        data={
            "group_name": "G",
            "entities": ["binary_sensor.device_a"],
            "bad_states": ["unavailable"],
            "cooldown": 0,
            "staleness_threshold": 0,
            "battery_threshold": 0,
            "availability_windows": ["today"],
            "signal_enabled": True,
            "signal_entity_map": {
                "binary_sensor.device_a": {
                    "sensor": "sensor.sig_a",
                    "network_type": "zigbee_lqi",
                }
            },
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = hass.data[DOMAIN][entry.entry_id]
    reg = er.async_get(hass)
    sid = next(
        e.entity_id
        for e in reg.entities.values()
        if e.platform == DOMAIN and e.unique_id.endswith("_group_summary")
    )
    await coord.async_refresh()
    await hass.async_block_till_done()
    writes = []
    hass.bus.async_listen(
        "state_changed",
        lambda ev: writes.append(1) if ev.data["entity_id"] == sid else None,
    )
    for i in range(10):
        hass.states.async_set("sensor.sig_a", "199" if i % 2 == 0 else "202")
        await hass.async_block_till_done()
        await coord.async_refresh()
        await hass.async_block_till_done()
    assert len(writes) == 0, len(writes)
