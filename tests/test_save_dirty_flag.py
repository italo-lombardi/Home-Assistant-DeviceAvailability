"""A35: a change made while a save is in flight must stay dirty; a failed save retries.

MUTATION: clear `_dirty` after the write (old order) / drop the except re-mark -> red.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)


async def _coord(hass: HomeAssistant, entry) -> EntityAvailabilityCoordinator:
    with patch.object(
        EntityAvailabilityCoordinator, "_async_load_storage", new_callable=AsyncMock
    ):
        return EntityAvailabilityCoordinator(hass, entry)


async def test_change_during_save_is_saved_again(
    hass: HomeAssistant, mock_config_entry
) -> None:
    coord = await _coord(hass, mock_config_entry)
    eid = next(iter(coord._entities))
    saved: list[dict] = []

    async def fake_save(data):
        saved.append(data)
        if len(saved) == 1:
            coord.suppress_entity(eid)  # user acts while the disk write is in flight

    coord._store.async_save = fake_save
    coord._dirty = True
    await coord._async_save_storage()
    assert eid not in saved[0]["suppressed"]
    assert coord._dirty is True
    await coord.async_shutdown()
    assert len(saved) == 2
    assert eid in saved[1]["suppressed"]


async def test_failed_save_stays_dirty(hass: HomeAssistant, mock_config_entry) -> None:
    coord = await _coord(hass, mock_config_entry)
    coord._store.async_save = AsyncMock(side_effect=OSError("disk full"))
    coord._dirty = True
    with pytest.raises(OSError):
        await coord._async_save_storage()
    assert coord._dirty is True
