"""A22/A23: stale and poor-signal edge flags survive a restart.

Without them every restart re-fires `stale` / `poor_signal` for a condition that began
before it, and a stale/poor condition that ended while HA was down never fires its
recovery pair.

MUTATION: drop `is_stale` / `prev_signal_poor` from the save dict or the load restore,
or the `signal_edge_restored` skip -> the matching test goes red.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import State
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.const import (
    CONF_ENTITIES,
    CONF_SIGNAL_ENABLED,
    CONF_SIGNAL_ENTITY_MAP,
    CONF_STALENESS_THRESHOLD,
    CONF_STALENESS_USE_LAST_UPDATED,
    DOMAIN,
    EVENT_POOR_SIGNAL,
    EVENT_SIGNAL_OK,
    EVENT_STALE,
    EVENT_STALE_RECOVERED,
)
from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)

EID = "binary_sensor.device_a"
RSSI = "sensor.device_a_rssi"


def _wire(coord: EntityAvailabilityCoordinator, saved: dict | None):
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=saved)
    coord._store.async_save = AsyncMock(
        side_effect=lambda payload: saved_box.update(p=payload)
    )
    coord._last_update = None


saved_box: dict = {}


async def _restart(hass, entry, state_setup=None):
    saved = saved_box.get("p")
    coord = EntityAvailabilityCoordinator(hass, entry)
    _wire(coord, saved)
    await coord._async_load_storage()
    coord._startup_time = None
    return coord


def _stale_entry(mock_config_data, **extra):
    cfg = {
        **mock_config_data,
        CONF_ENTITIES: [EID],
        CONF_STALENESS_THRESHOLD: 1,
        **extra,
    }
    return MockConfigEntry(
        version=1, domain=DOMAIN, title="T", data=cfg, entry_id="a22"
    )


def _set_age(hass, minutes):
    old = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    hass.states._states[EID] = State(
        EID, STATE_ON, {}, last_changed=old, last_updated=old
    )
    return old


async def test_stale_not_refired_after_restart(mock_hass, mock_config_data) -> None:
    hass = mock_hass
    stale: list = []
    hass.bus.async_listen(EVENT_STALE, stale.append)
    entry = _stale_entry(mock_config_data)
    entry.add_to_hass(hass)
    old = _set_age(hass, 5)
    saved_box.clear()
    c1 = EntityAvailabilityCoordinator(hass, entry)
    _wire(c1, None)
    await c1._async_update_data()
    c1.device_states[EID].last_changed = old
    await c1._async_update_data()
    await hass.async_block_till_done()
    assert c1.device_states[EID].is_stale and len(stale) == 1
    await c1._async_save_storage()
    c2 = await _restart(hass, entry)
    assert c2.device_states[EID].is_stale is True
    await c2._async_update_data()
    await hass.async_block_till_done()
    assert len(stale) == 1


async def test_stale_recovery_fires_when_it_ended_during_downtime(
    mock_hass, mock_config_data
) -> None:
    hass = mock_hass
    rec: list = []
    hass.bus.async_listen(EVENT_STALE_RECOVERED, rec.append)
    entry = _stale_entry(mock_config_data)
    entry.add_to_hass(hass)
    old = _set_age(hass, 5)
    saved_box.clear()
    c1 = EntityAvailabilityCoordinator(hass, entry)
    _wire(c1, None)
    await c1._async_update_data()
    c1.device_states[EID].last_changed = old
    await c1._async_update_data()
    await c1._async_save_storage()
    c2 = await _restart(hass, entry)
    hass.states.async_set(EID, STATE_ON)  # fresh again after the restart
    c2.device_states[EID].last_changed = datetime.now(timezone.utc)
    await c2._async_update_data()
    await hass.async_block_till_done()
    assert len(rec) == 1
    # The recovery still reports when the data went stale, not the fresh-update time.
    assert rec[0].data["stale_since"] == old.isoformat()


async def test_corrupt_stale_since_is_dropped(mock_hass, mock_config_data) -> None:
    hass = mock_hass
    entry = _stale_entry(mock_config_data)
    entry.add_to_hass(hass)
    old = _set_age(hass, 5)
    saved_box.clear()
    c1 = EntityAvailabilityCoordinator(hass, entry)
    _wire(c1, None)
    await c1._async_update_data()
    c1.device_states[EID].last_changed = old
    await c1._async_update_data()
    await c1._async_save_storage()
    saved_box["p"]["device_states"][EID]["stale_since"] = "not-a-date"
    c2 = await _restart(hass, entry)
    assert c2.device_states[EID].is_stale is True
    assert c2.device_states[EID].stale_since is None


async def test_naive_stale_since_gets_utc(mock_hass, mock_config_data) -> None:
    hass = mock_hass
    entry = _stale_entry(mock_config_data)
    entry.add_to_hass(hass)
    old = _set_age(hass, 5)
    saved_box.clear()
    c1 = EntityAvailabilityCoordinator(hass, entry)
    _wire(c1, None)
    await c1._async_update_data()
    c1.device_states[EID].last_changed = old
    await c1._async_update_data()
    await c1._async_save_storage()
    saved_box["p"]["device_states"][EID]["stale_since"] = "2026-01-01T00:00:00"
    c2 = await _restart(hass, entry)
    assert c2.device_states[EID].stale_since.tzinfo is not None


async def test_stale_flag_not_restored_in_last_updated_mode(
    mock_hass, mock_config_data
) -> None:
    hass = mock_hass
    entry = _stale_entry(mock_config_data, **{CONF_STALENESS_USE_LAST_UPDATED: True})
    entry.add_to_hass(hass)
    _set_age(hass, 5)
    saved_box.clear()
    c1 = EntityAvailabilityCoordinator(hass, entry)
    _wire(c1, None)
    await c1._async_update_data()
    c1.device_states[EID].is_stale = True
    await c1._async_save_storage()
    assert saved_box["p"]["device_states"][EID]["is_stale"] is True
    c2 = await _restart(hass, entry)
    assert c2.device_states[EID].is_stale is False


def _signal_entry(mock_config_entry):
    data = {
        **mock_config_entry.data,
        CONF_SIGNAL_ENABLED: True,
        CONF_SIGNAL_ENTITY_MAP: {
            EID: {"sensor": RSSI, "network_type": "wifi"},
        },
    }
    return MockConfigEntry(
        version=1, domain=DOMAIN, title="T", data=data, entry_id="a23"
    )


async def _poor_then_save(hass, entry):
    hass.states.async_set(EID, STATE_ON)
    hass.states.async_set(RSSI, "-95")
    saved_box.clear()
    c1 = EntityAvailabilityCoordinator(hass, entry)
    _wire(c1, None)
    await c1._async_update_data()
    await hass.async_block_till_done()
    assert c1.device_states[EID].prev_signal_poor is True
    await c1._async_save_storage()


async def test_poor_signal_not_refired_after_restart(
    mock_hass, mock_config_entry
) -> None:
    hass = mock_hass
    poor: list = []
    ok: list = []
    hass.bus.async_listen(EVENT_POOR_SIGNAL, poor.append)
    hass.bus.async_listen(EVENT_SIGNAL_OK, ok.append)
    entry = _signal_entry(mock_config_entry)
    await _poor_then_save(hass, entry)
    assert len(poor) == 1
    c2 = await _restart(hass, entry)
    await c2._async_update_data()
    await hass.async_block_till_done()
    assert len(poor) == 1 and ok == []


async def test_restored_poor_edge_waits_for_a_reading_then_recovers(
    mock_hass, mock_config_entry
) -> None:
    """Sensor still unavailable on the first tick after boot: no signal_ok yet; once it
    reads good the recovery fires (it ended while HA was down)."""
    hass = mock_hass
    ok: list = []
    hass.bus.async_listen(EVENT_SIGNAL_OK, ok.append)
    entry = _signal_entry(mock_config_entry)
    await _poor_then_save(hass, entry)
    hass.states.async_set(RSSI, STATE_UNAVAILABLE)
    c2 = await _restart(hass, entry)
    await c2._async_update_data()
    await hass.async_block_till_done()
    assert ok == [] and c2.device_states[EID].prev_signal_poor is True
    hass.states.async_set(RSSI, "-40")
    await c2._async_update_data()
    await hass.async_block_till_done()
    assert len(ok) == 1


async def test_restored_stale_held_while_entity_unavailable_in_startup_grace(
    mock_hass, mock_config_data
) -> None:
    """A restored stale flag is not read as a recovery while the entity is still
    unavailable right after boot (A6 treats an unreachable entity as not stale).

    MUTATION: drop the startup-grace hold -> bogus stale_recovered + stale re-fire.
    """
    hass = mock_hass
    stale: list = []
    rec: list = []
    hass.bus.async_listen(EVENT_STALE, stale.append)
    hass.bus.async_listen(EVENT_STALE_RECOVERED, rec.append)
    entry = _stale_entry(mock_config_data)
    entry.add_to_hass(hass)
    old = _set_age(hass, 5)
    saved_box.clear()
    c1 = EntityAvailabilityCoordinator(hass, entry)
    _wire(c1, None)
    await c1._async_update_data()
    c1.device_states[EID].last_changed = old
    await c1._async_update_data()
    await hass.async_block_till_done()
    await c1._async_save_storage()
    assert len(stale) == 1
    hass.states.async_set(EID, STATE_UNAVAILABLE)
    c2 = await _restart(hass, entry)
    c2._startup_time = datetime.now(timezone.utc)  # inside the grace period
    await c2._async_update_data()
    await hass.async_block_till_done()
    assert c2.device_states[EID].is_stale is True and rec == []
    _set_age(hass, 5)  # integration loaded: same old last_changed
    c2.device_states[EID].last_changed = old
    await c2._async_update_data()
    await hass.async_block_till_done()
    assert len(stale) == 1 and rec == []


async def test_restored_poor_edge_dropped_silently_if_sensor_never_returns(
    mock_hass, mock_config_entry
) -> None:
    """Review: a restored poor edge must not live forever when the signal sensor is gone;
    after the startup grace it is dropped with no event.

    MUTATION: drop the post-grace clear -> prev_signal_poor stays True, red.
    """
    hass = mock_hass
    ok: list = []
    hass.bus.async_listen(EVENT_SIGNAL_OK, ok.append)
    entry = _signal_entry(mock_config_entry)
    await _poor_then_save(hass, entry)
    hass.states.async_remove(RSSI)
    c2 = await _restart(hass, entry)
    c2._startup_time = datetime.now(timezone.utc)
    await c2._async_update_data()
    assert c2.device_states[EID].prev_signal_poor is True  # still in grace
    c2._startup_time = datetime.now(timezone.utc) - timedelta(hours=1)
    await c2._async_update_data()
    await hass.async_block_till_done()
    assert c2.device_states[EID].prev_signal_poor is False and ok == []
