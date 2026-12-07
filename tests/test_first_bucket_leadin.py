"""A17: a new entity's first bucket must not count the unobserved lead-in as offline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from freezegun import freeze_time
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)

EID = "binary_sensor.device_a"
T0 = datetime(2026, 12, 7, 10, 4, 30, tzinfo=timezone.utc)  # 270 s into a slot


async def _run(hass: HomeAssistant, entry, until: datetime, setup=None):
    readings = []
    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        freeze_time(T0) as ft,
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        if setup:
            setup(coord)
        t = T0
        while t <= until:
            ft.move_to(t)
            await coord._async_update_data()
            read_at = t.replace(second=0, microsecond=0)
            readings.append(
                coord._availability_storage.get_availability(EID, "24h", read_at)
            )
            t += timedelta(seconds=30)
    return coord, readings


async def test_new_healthy_entity_reads_full_availability(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """MUTATION: drop the first-bucket lead-in credit -> red (12.5 %, then 10 %)."""
    mock_hass.states.async_set(EID, STATE_ON)
    coord, readings = await _run(
        mock_hass, mock_config_entry, T0 + timedelta(minutes=15)
    )
    assert readings and all(r == 100.0 for r in readings), readings
    first = coord._availability_storage.buckets[EID][0]
    assert first.online_seconds == first.total_seconds


async def test_existing_history_gets_no_leadin_credit(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Loaded history: the current bucket only accrues observed time."""
    mock_hass.states.async_set(EID, STATE_ON)

    def seed(coord):
        coord._availability_storage.get_or_create_bucket(EID, T0)

    coord, _ = await _run(mock_hass, mock_config_entry, T0, seed)
    assert coord._availability_storage.buckets[EID][-1].online_seconds == 30.0


async def test_offline_first_observation_gets_no_credit(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A device first seen bad books no online lead-in."""
    mock_hass.states.async_set(EID, STATE_UNAVAILABLE)
    coord, _ = await _run(mock_hass, mock_config_entry, T0)
    buckets = coord._availability_storage.buckets.get(EID) or []
    assert sum(b.online_seconds for b in buckets) <= 30.0
