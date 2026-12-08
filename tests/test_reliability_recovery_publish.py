"""A11: a recovery that books downtime while suppressed still refreshes the live MTTR.

The summary's `reliability` map is unrecorded and its dedup signature only folds in
offline_events (unchanged on recovery); the recovery publishes through the
transition signature (offline_since / suppressed_until).

MUTATION: drop offline_since and suppressed_until from write_dedup.TRANSITION_KEYS ->
the recovery is not written, red.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.const import DOMAIN
from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)
from custom_components.entity_availability.models import DeviceState
from custom_components.entity_availability.sensor import GroupSummarySensor


def test_suppressed_recovery_refreshes_mttr(hass) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"name": "G", "entities": ["binary_sensor.a", "binary_sensor.b"]},
        entry_id="eid",
    )
    entry.add_to_hass(hass)
    now = datetime.now(timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
    coord._device_states = {
        "binary_sensor.a": DeviceState(
            entity_id="binary_sensor.a", monitored_since=now - timedelta(days=1)
        ),
        "binary_sensor.b": DeviceState(
            entity_id="binary_sensor.b",
            is_offline=True,
            offline_since=now - timedelta(minutes=30),
            monitored_since=now - timedelta(days=1),
            offline_event_count=1,
        ),
    }
    s = GroupSummarySensor(coord, "G", "g", "eid")
    s.hass = hass
    b = coord._device_states["binary_sensor.b"]
    with patch.object(s, "async_write_ha_state") as write:
        s._handle_coordinator_update()
        b.is_suppressed = True
        b.suppressed_until = now + timedelta(hours=2)
        coord._collapse_generation += 1
        s._handle_coordinator_update()
        before = write.call_count
        # Recovery while suppressed books 1800 s.
        b.is_offline = False
        b.offline_since = None
        b.total_offline_seconds = 1800.0
        coord._collapse_generation += 1
        s._handle_coordinator_update()
        fresh = s.extra_state_attributes["reliability"]["binary_sensor.b"][
            "mttr_minutes"
        ]
    assert fresh == 30.0
    assert write.call_count == before + 1
