"""A33: a device with no monitored_since at tick time gets one, so MTBF is not 0.0 forever.

MUTATION: drop the `monitored_since is None` stamp in _async_update_data -> red.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from freezegun import freeze_time
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE

from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)

E = "binary_sensor.device_a"
T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


async def _outage(hass, coord, start, minutes=5):
    hass.states.async_set(E, STATE_UNAVAILABLE)
    with freeze_time(start):
        await coord._async_update_data()
        coord.device_states[E].cooldown_start = start - timedelta(hours=1)
        await coord._async_update_data()
    assert coord.device_states[E].is_offline
    hass.states.async_set(E, STATE_ON)
    with freeze_time(start + timedelta(minutes=minutes)):
        await coord._async_update_data()
    assert not coord.device_states[E].is_offline


async def test_suppress_before_first_tick_still_gets_monitored_since(
    mock_hass, mock_config_entry
) -> None:
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(T0):
            coord.suppress_entity(E)  # creates the DeviceState with no stamp
            await coord._async_update_data()
            coord.unsuppress_entity(E)
            await coord._async_update_data()
        await _outage(mock_hass, coord, T0 + timedelta(hours=10))
        stats = coord.reliability_stats(E, T0 + timedelta(hours=20))
    assert coord.device_states[E].monitored_since is not None
    assert stats["mtbf_hours"] > 0


async def test_restored_device_without_monitored_since_gets_one(
    mock_hass, mock_config_entry
) -> None:
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(T0):
            await coord._async_update_data()
        coord.device_states[E].monitored_since = None  # legacy / corrupt load
        with freeze_time(T0 + timedelta(seconds=30)):
            await coord._async_update_data()
        await _outage(mock_hass, coord, T0 + timedelta(hours=10))
        stats = coord.reliability_stats(E, T0 + timedelta(hours=20))
    assert stats["mtbf_hours"] > 0
