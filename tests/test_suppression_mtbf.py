"""Suppression is a maintenance window: its time is neither uptime nor downtime.

MTBF subtracts suppressed time (completed spans in total_suppressed_seconds + the
live span) so it agrees with availability% (no buckets while suppressed) and MTTR.

MUTATION: drop the `- suppressed` term, the live-span add, the booking at
unsuppress/expiry, the in_progress cap at suppressed_at, the monitored_since clamp
in _suppressed_span, the reset zeroing, or the save/load of the field -> red.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun import freeze_time
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE

from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)

E = "binary_sensor.device_a"
T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
H = timedelta(hours=1)


async def _coord(hass, entry):
    coord = EntityAvailabilityCoordinator(hass, entry)
    coord._last_update = None
    coord._startup_time = None
    hass.states.async_set(E, STATE_ON)
    with freeze_time(T0):
        await coord._async_update_data()
    dev = coord.device_states[E]
    dev.monitored_since = T0
    dev.offline_event_count = 1  # one completed earlier outage, 0 s booked
    dev.total_offline_seconds = 0.0
    return coord, dev


@pytest.fixture
def no_save():
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        yield


async def test_suppressed_forever_mtbf_does_not_grow(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, _ = await _coord(mock_hass, mock_config_entry)
    with freeze_time(T0 + H):
        coord.suppress_entity(E)
    early = coord.reliability_stats(E, T0 + 2 * H)["mtbf_hours"]
    late = coord.reliability_stats(E, T0 + 100 * H)["mtbf_hours"]
    assert early == late == pytest.approx(1.0)


async def test_completed_suppression_span_excluded(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, dev = await _coord(mock_hass, mock_config_entry)
    with freeze_time(T0 + H):
        coord.suppress_entity(E)
    with freeze_time(T0 + 2 * H):
        coord.unsuppress_entity(E)
    assert dev.total_suppressed_seconds == pytest.approx(3600)
    # 3 h monitored - 1 h suppressed = 2 h uptime / 1 outage.
    assert coord.reliability_stats(E, T0 + 3 * H)["mtbf_hours"] == pytest.approx(2.0)


async def test_suppression_expiry_books_span(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, dev = await _coord(mock_hass, mock_config_entry)
    with freeze_time(T0 + H):
        coord.suppress_entity(E, until=T0 + 2 * H)
    with freeze_time(T0 + 2 * H + timedelta(seconds=30)):
        await coord._async_update_data()
    assert not dev.is_suppressed
    # Booked to `until`, not to the later tick that noticed the expiry.
    assert dev.total_suppressed_seconds == pytest.approx(3600)


async def test_open_outage_while_suppressed_not_double_subtracted(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, dev = await _coord(mock_hass, mock_config_entry)
    dev.is_offline = True
    dev.offline_since = T0 + H
    dev.offline_event_count = 2  # 1 completed + the open one
    with freeze_time(T0 + 2 * H):
        coord.suppress_entity(E)
    # 5 h monitored - 1 h observed downtime (T0+1h..T0+2h) - 3 h suppressed = 1 h.
    assert coord.reliability_stats(E, T0 + 5 * H)["mtbf_hours"] == pytest.approx(1.0)


async def test_reset_mid_suppression_clamps_and_zeroes(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, dev = await _coord(mock_hass, mock_config_entry)
    dev.total_suppressed_seconds = 999.0
    with freeze_time(T0 + H):
        coord.suppress_entity(E)
    with freeze_time(T0 + 2 * H):
        coord.reset_statistics([E])
    assert dev.total_suppressed_seconds == 0.0
    # Only the post-reset hour of the ongoing suppression counts.
    assert coord._suppressed_span(dev, T0 + 3 * H) == pytest.approx(3600)
    with freeze_time(T0 + 3 * H):
        coord.unsuppress_entity(E)
    assert dev.total_suppressed_seconds == pytest.approx(3600)


async def test_backward_clock_span_floors_at_zero(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, dev = await _coord(mock_hass, mock_config_entry)
    dev.suppressed_at = T0 + H
    assert coord._suppressed_span(dev, T0) == 0.0


async def test_total_suppressed_seconds_persists(mock_hass, mock_config_entry) -> None:
    coord, dev = await _coord(mock_hass, mock_config_entry)
    dev.total_suppressed_seconds = 1234.5
    box: dict = {}
    coord._store = MagicMock()
    coord._store.async_save = AsyncMock(side_effect=lambda p: box.update(p=p))
    await coord._async_save_storage()
    saved = box["p"]
    assert saved["device_states"][E]["total_suppressed_seconds"] == 1234.5

    fresh = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    fresh._store = MagicMock()
    fresh._store.async_load = AsyncMock(return_value=saved)
    await fresh._async_load_storage()
    assert fresh.device_states[E].total_suppressed_seconds == 1234.5

    # Pre-0.8.3 file without the key -> 0.
    del saved["device_states"][E]["total_suppressed_seconds"]
    legacy = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    legacy._store = MagicMock()
    legacy._store.async_load = AsyncMock(return_value=saved)
    await legacy._async_load_storage()
    assert legacy.device_states[E].total_suppressed_seconds == 0.0


async def test_no_buckets_written_while_suppressed(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, _ = await _coord(mock_hass, mock_config_entry)
    storage = coord._availability_storage
    with freeze_time(T0 + timedelta(seconds=30)):
        await coord._async_update_data()
    with freeze_time(T0 + timedelta(seconds=30)):
        coord.suppress_entity(E)  # edge fill happens here, at the onset
    before = [(b.interval_start, b.online_seconds) for b in storage.buckets[E]]
    for i in range(1, 41):  # 20 min of ticks, crossing bucket boundaries
        with freeze_time(T0 + timedelta(seconds=30 + 30 * i)):
            await coord._async_update_data()
    after = [(b.interval_start, b.online_seconds) for b in storage.buckets[E]]
    assert after == before


async def test_suppression_expired_while_down_is_booked(
    mock_hass, mock_config_entry
) -> None:
    """Restart across expiry: span still booked (to `until`), stamp cleared."""
    coord, _ = await _coord(mock_hass, mock_config_entry)
    box: dict = {}
    coord._store = MagicMock()
    coord._store.async_save = AsyncMock(side_effect=lambda p: box.update(p=p))
    with freeze_time(T0 + H):
        coord.suppress_entity(E, until=T0 + 2 * H)
        await coord._async_save_storage()

    with freeze_time(T0 + 3 * H):  # HA was down past `until`
        fresh = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        fresh._store = MagicMock()
        fresh._store.async_load = AsyncMock(return_value=box["p"])
        fresh._store.async_save = AsyncMock()
        await fresh._async_load_storage()
        fresh._last_update = None
        fresh._startup_time = None
        await fresh._async_update_data()
    dev = fresh.device_states[E]
    assert not dev.is_suppressed
    assert dev.suppressed_at is None
    assert dev.total_suppressed_seconds == pytest.approx(3600)
    # 4 h monitored - 1 h suppressed = 3 h / 1 outage.
    assert fresh.reliability_stats(E, T0 + 4 * H)["mtbf_hours"] == pytest.approx(3.0)


async def test_unsuppress_unsuppressed_device_books_nothing(
    mock_hass, mock_config_entry, no_save
) -> None:
    """A leftover suppressed_at on a non-suppressed device is dropped, not booked."""
    coord, dev = await _coord(mock_hass, mock_config_entry)
    dev.suppressed_at = T0 + H  # stale stamp, is_suppressed False
    with freeze_time(T0 + 10 * H):
        coord.unsuppress_entity(E)
    assert dev.total_suppressed_seconds == 0.0
    assert dev.suppressed_at is None
    assert dev.reliability_booked_until is None


async def _run(hass, coord, start, end, step=30):
    t = start
    while t <= end:
        with freeze_time(t):
            await coord._async_update_data()
        t += timedelta(seconds=step)


async def test_healthy_maintenance_window_keeps_bar_at_100(
    mock_hass, mock_config_entry, no_save
) -> None:
    """Edge slots are filled with the observed (online) state: no fake downtime.

    MUTATION: drop the suppress-edge fill or the unsuppress-edge credit -> < 100.
    """
    coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._last_update = None
    coord._startup_time = None
    mock_hass.states.async_set(E, STATE_ON)
    await _run(mock_hass, coord, T0, T0 + timedelta(minutes=12))
    with freeze_time(T0 + timedelta(minutes=12, seconds=10)):
        coord.suppress_entity(E)
    await _run(
        mock_hass,
        coord,
        T0 + timedelta(minutes=12, seconds=30),
        T0 + timedelta(minutes=72),
    )
    with freeze_time(T0 + timedelta(minutes=72, seconds=10)):
        coord.unsuppress_entity(E)
    await _run(
        mock_hass,
        coord,
        T0 + timedelta(minutes=72, seconds=30),
        T0 + timedelta(minutes=90),
    )
    storage = coord._availability_storage
    assert storage.get_availability(E, "24h", T0 + timedelta(minutes=90)) == 100.0


async def test_offline_edges_stay_offline(
    mock_hass, mock_config_entry, no_save
) -> None:
    """Edge fill follows observed state: an offline device's edges are not credited."""
    coord, dev = await _coord(mock_hass, mock_config_entry)
    storage = coord._availability_storage
    dev.is_offline = True
    coord._last_update = T0 + timedelta(minutes=2)
    with freeze_time(T0 + timedelta(minutes=2, seconds=10)):
        coord.suppress_entity(E)
    online_before = storage.buckets[E][-1].online_seconds
    assert online_before < 300
    dev.suppression_gap_from = T0 + timedelta(minutes=2)
    # Gap began mid-slot (T0+2m in slot T0..T0+5m): credit only [gap_from, now].
    assert (
        coord._with_unsuppress_gap(dev, 30.0, 30.0, T0 + timedelta(minutes=4)) == 120.0
    )
    assert dev.suppression_gap_from is None  # one-shot
    # Gap began in an earlier slot: whole lead-in of this slot + elapsed.
    dev.suppression_gap_from = T0 + timedelta(minutes=2)
    later = T0 + timedelta(minutes=7)  # slot T0+5m, lead-in 120 s
    assert coord._with_unsuppress_gap(dev, 30.0, 30.0, later) == 150.0
    assert storage.buckets[E][-1].online_seconds == online_before


async def test_suppress_edge_offline_device_not_filled(
    mock_hass, mock_config_entry, no_save
) -> None:
    """Suppress-edge fill follows observed state: an offline device gets no credit."""
    coord, dev = await _coord(mock_hass, mock_config_entry)
    storage = coord._availability_storage
    with freeze_time(T0 + timedelta(seconds=30)):
        await coord._async_update_data()
    online = storage.buckets[E][-1].online_seconds
    dev.is_offline = True
    with freeze_time(T0 + timedelta(seconds=40)):
        coord.suppress_entity(E)
    assert storage.buckets[E][-1].online_seconds == online


async def test_expiry_edge_credits_gap(mock_hass, mock_config_entry, no_save) -> None:
    """Expiry path also marks the unsuppress edge, so its slot is not fake-offline."""
    coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._last_update = None
    coord._startup_time = None
    mock_hass.states.async_set(E, STATE_ON)
    await _run(mock_hass, coord, T0, T0 + timedelta(minutes=5))
    with freeze_time(T0 + timedelta(minutes=5, seconds=10)):
        coord.suppress_entity(E, until=T0 + timedelta(minutes=12))
    await _run(
        mock_hass,
        coord,
        T0 + timedelta(minutes=5, seconds=30),
        T0 + timedelta(minutes=20),
    )
    storage = coord._availability_storage
    assert storage.get_availability(E, "24h", T0 + timedelta(minutes=20)) == 100.0


async def test_late_noticed_expiry_fences_at_until(
    mock_hass, mock_config_entry, no_save
) -> None:
    """Open outage across an expiry noticed 2 h late: [until, now] is downtime,
    not uptime (booking/fence end at `until`, like the suppressed span)."""
    coord, dev = await _coord(mock_hass, mock_config_entry)
    mock_hass.states.async_set(E, STATE_UNAVAILABLE)
    dev.is_offline = True
    dev.offline_since = T0 + H / 2
    dev.offline_event_count = 2  # 1 completed + the open one
    with freeze_time(T0 + H):
        coord.suppress_entity(E, until=T0 + 2 * H)
    coord._last_update = None  # restart-like gap
    with freeze_time(T0 + 4 * H):
        await coord._async_update_data()
    assert dev.is_offline
    assert dev.reliability_booked_until == T0 + 2 * H
    assert dev.total_offline_seconds == pytest.approx(1800)
    assert dev.total_suppressed_seconds == pytest.approx(3600)
    # 4 h - 0.5 h pre - 2 h post-expiry downtime - 1 h suppressed = 0.5 h.
    assert coord.reliability_stats(E, T0 + 4 * H)["mtbf_hours"] == pytest.approx(0.5)


async def test_suppress_edge_fill_visible_immediately(
    mock_hass, mock_config_entry, no_save
) -> None:
    """The fill writes a just-completed tail bucket: the availability cache must
    not serve the pre-fill sum."""
    coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._last_update = None
    coord._startup_time = None
    mock_hass.states.async_set(E, STATE_ON)
    await _run(mock_hass, coord, T0, T0 + timedelta(minutes=12))
    storage = coord._availability_storage
    read_at = T0 + timedelta(minutes=15)
    assert storage.get_availability(E, "24h", read_at) < 100.0  # cache filled
    with freeze_time(T0 + timedelta(minutes=12, seconds=10)):
        coord.suppress_entity(E)
    assert storage.get_availability(E, "24h", read_at) == 100.0


async def test_suppress_edge_fill_never_appends_out_of_order(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, _ = await _coord(mock_hass, mock_config_entry)
    storage = coord._availability_storage
    with freeze_time(T0 + timedelta(minutes=10)):
        await coord._async_update_data()
    starts = [b.interval_start for b in storage.buckets[E]]
    coord._last_update = T0 - H  # stalled far behind the tail
    with freeze_time(T0 + timedelta(minutes=10, seconds=5)):
        coord.suppress_entity(E)
    assert [b.interval_start for b in storage.buckets[E]] == starts


async def test_leftover_suppressed_at_self_heals_on_tick(
    mock_hass, mock_config_entry, no_save
) -> None:
    coord, dev = await _coord(mock_hass, mock_config_entry)
    dev.suppressed_at = T0  # stale stamp, not suppressed
    with freeze_time(T0 + timedelta(seconds=30)):
        await coord._async_update_data()
    assert dev.suppressed_at is None


async def test_legacy_expired_suppression_without_onset_not_double_booked(
    mock_hass, mock_config_entry
) -> None:
    """Pre-0.7.6 file (no suppressed_at) + expiry while down + still offline: the
    restore fallback stamps onset=now > until; clamped so [until, now] is not
    booked twice. MUTATION: drop the clamp -> total_offline_seconds too high."""
    coord, dev = await _coord(mock_hass, mock_config_entry)
    mock_hass.states.async_set(E, STATE_UNAVAILABLE)
    dev.is_offline = True
    dev.offline_since = T0 + H / 2
    dev.offline_event_count = 2
    box: dict = {}
    coord._store = MagicMock()
    coord._store.async_save = AsyncMock(side_effect=lambda p: box.update(p=p))
    with freeze_time(T0 + H):
        coord.suppress_entity(E, until=T0 + 2 * H)
        await coord._async_save_storage()
    saved = box["p"]
    saved["device_states"][E]["suppressed_at"] = None  # legacy: never persisted
    with freeze_time(T0 + 4 * H):
        fresh = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        fresh._store = MagicMock()
        fresh._store.async_load = AsyncMock(return_value=saved)
        fresh._store.async_save = AsyncMock()
        await fresh._async_load_storage()
        fresh._last_update = None
        fresh._startup_time = None
        await fresh._async_update_data()
    d = fresh.device_states[E]
    assert d.is_offline and not d.is_suppressed
    # Observed pre-portion = [offline_since, until] (onset unknown) = 1.5 h, once.
    assert d.total_offline_seconds == pytest.approx(1.5 * 3600)
    assert d.reliability_booked_until == T0 + 2 * H
