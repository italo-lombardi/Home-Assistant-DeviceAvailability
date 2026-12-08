"""A9: a None gap in the signal sensor must not bypass the poor-boundary debounce."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from freezegun import freeze_time
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.const import (
    CONF_SIGNAL_ENABLED,
    CONF_SIGNAL_ENTITY_MAP,
    DOMAIN,
    EVENT_POOR_SIGNAL,
    EVENT_SIGNAL_OK,
    SIGNAL_DEBOUNCE_SECONDS,
)
from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)

RSSI = "sensor.device_a_rssi"
EID = "binary_sensor.device_a"
T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


async def _setup(hass: HomeAssistant, mock_config_entry):
    poor: list = []
    ok: list = []
    hass.bus.async_listen(EVENT_POOR_SIGNAL, poor.append)
    hass.bus.async_listen(EVENT_SIGNAL_OK, ok.append)
    data = {
        **mock_config_entry.data,
        CONF_SIGNAL_ENABLED: True,
        CONF_SIGNAL_ENTITY_MAP: {EID: {"sensor": RSSI, "network_type": "wifi"}},
    }
    entry = MockConfigEntry(domain=DOMAIN, title="T", data=data, entry_id="a9")
    coord = EntityAvailabilityCoordinator(hass, entry)
    coord._last_update = None
    return coord, poor, ok


async def _tick(hass: HomeAssistant, coord, t: datetime) -> None:
    with (
        freeze_time(t),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        await coord._async_update_data()
        await hass.async_block_till_done()


async def test_poor_unavailable_flap_does_not_spam(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """MUTATION: seed every post-gap reading instantly again -> red (3x poor)."""
    hass = mock_hass
    hass.states.async_set(EID, "on")
    hass.states.async_set(RSSI, "-45")
    coord, poor, ok = await _setup(hass, mock_config_entry)
    await _tick(hass, coord, T0)
    for i in range(1, 9):  # 16 s of poor/unavailable flap, entity stays on
        hass.states.async_set(RSSI, "-90" if i % 2 else "unavailable")
        await _tick(hass, coord, T0 + timedelta(seconds=2 * i))
    assert 16 < SIGNAL_DEBOUNCE_SECONDS
    assert poor == []
    assert ok == []


async def test_post_gap_poor_commits_after_debounce(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Committed poor, 1 s gap (one documented signal_ok), poor again: held at
    None, then commits once after the debounce — not instantly."""
    hass = mock_hass
    hass.states.async_set(EID, "on")
    hass.states.async_set(RSSI, "-95")
    coord, poor, ok = await _setup(hass, mock_config_entry)
    await _tick(hass, coord, T0)  # very first reading: instant poor
    assert len(poor) == 1
    hass.states.async_set(RSSI, "unknown")
    await _tick(hass, coord, T0 + timedelta(seconds=1))
    assert len(ok) == 1
    hass.states.async_set(RSSI, "-95")
    await _tick(hass, coord, T0 + timedelta(seconds=2))
    assert coord.device_states[EID].signal_quality is None
    assert len(poor) == 1
    await _tick(hass, coord, T0 + timedelta(seconds=2 + SIGNAL_DEBOUNCE_SECONDS))
    assert coord.device_states[EID].signal_quality == "poor"
    assert len(poor) == 2


async def test_post_gap_good_seeds_instantly(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A non-poor reading after a gap still commits at once (no recorded count)."""
    hass = mock_hass
    hass.states.async_set(EID, "on")
    hass.states.async_set(RSSI, "-45")
    coord, _poor, _ok = await _setup(hass, mock_config_entry)
    await _tick(hass, coord, T0)
    hass.states.async_set(RSSI, "unavailable")
    await _tick(hass, coord, T0 + timedelta(seconds=1))
    hass.states.async_set(RSSI, "-45")
    await _tick(hass, coord, T0 + timedelta(seconds=2))
    assert coord.device_states[EID].signal_quality == "good"
