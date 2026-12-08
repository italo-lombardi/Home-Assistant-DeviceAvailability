"""Tests for the Entity Availability coordinator."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun import freeze_time
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.const import (
    CONF_BAD_STATES,
    CONF_BATTERY_ENTITY_MAP,
    CONF_BATTERY_THRESHOLD,
    CONF_ENTITIES,
    CONF_NON_ESSENTIAL_ENTITIES,
    CONF_STALENESS_THRESHOLD,
    CONF_STALENESS_USE_LAST_UPDATED,
    DEFAULT_BAD_STATES,
    DEFAULT_BATTERY_THRESHOLD,
    DEFAULT_COOLDOWN,
    DEFAULT_STALENESS_THRESHOLD,
    DOMAIN,
    EVENT_BATTERY_OK,
    SCAN_INTERVAL,
    STARTUP_GRACE_PERIOD,
)
from custom_components.entity_availability.coordinator import (
    SAVE_MIN_INTERVAL,
    EntityAvailabilityCoordinator,
)


@pytest.fixture
def coordinator(
    hass: HomeAssistant, mock_config_entry
) -> EntityAvailabilityCoordinator:
    """Create a coordinator with mocked storage."""
    with (
        patch.object(
            EntityAvailabilityCoordinator,
            "_async_load_storage",
            new_callable=AsyncMock,
        ),
        patch.object(
            EntityAvailabilityCoordinator,
            "_async_save_storage",
            new_callable=AsyncMock,
        ),
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    return coord


async def test_coordinator_init(hass: HomeAssistant, mock_config_entry) -> None:
    """Test coordinator initializes with correct config values."""
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    assert coord.monitored_entities == [
        "binary_sensor.device_a",
        "binary_sensor.device_b",
        "binary_sensor.device_c",
    ]
    assert coord._bad_states == DEFAULT_BAD_STATES
    assert coord._cooldown == DEFAULT_COOLDOWN
    assert coord._staleness_threshold == DEFAULT_STALENESS_THRESHOLD
    assert coord._battery_threshold == DEFAULT_BATTERY_THRESHOLD
    assert coord.group_name == "Test Group"


@pytest.mark.parametrize("flag_present", [True, False])
async def test_store_serialize_kwarg_guarded(
    hass: HomeAssistant, mock_config_entry, flag_present: bool
) -> None:
    """serialize_in_event_loop=False is passed only when Store supports it.

    HA 2025.12 added the kwarg (keyword-only); 2025.11 (our floor) rejects it with
    TypeError. The signature guard must pass it when present and omit it when absent.
    """
    import custom_components.entity_availability.coordinator as coord_mod

    mock_store = MagicMock()
    with (
        patch.object(coord_mod, "Store", mock_store),
        patch.object(coord_mod, "_STORE_HAS_SERIALIZE_FLAG", flag_present),
    ):
        EntityAvailabilityCoordinator(hass, mock_config_entry)

    assert mock_store.called
    kwargs = mock_store.call_args.kwargs
    if flag_present:
        assert kwargs.get("serialize_in_event_loop") is False
    else:
        assert "serialize_in_event_loop" not in kwargs


async def test_slow_save_warn_and_diagnostics(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Slow-save warn is CPU-based; a host stall is demoted; diagnostics record both.

    The on-loop span (prune+snapshot) is timed on BOTH clocks: thread_time (loop-thread
    CPU, our cost) drives the WARN; perf_counter (wall) only flags a host stall. Both
    are scripted so each _async_save_storage sees a known CPU and wall span. Verifies:
    (i) high CPU -> WARN, peak-gated (new worst re-warns, lower-but-still-over does
    NOT); (ii) low CPU + high wall -> NO warn, save_stall_count++ + stall scalars; (iii)
    both low -> silent; and the diagnostics cpu/wall/stall fields are stamped.
    """
    import custom_components.entity_availability.coordinator as coord_mod
    from custom_components.entity_availability.coordinator import (
        SAVE_SLOW_WARN_CPU_MS,
        SAVE_STALL_DEBUG_MS,
    )

    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_load_storage", new_callable=AsyncMock
        ),
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    # Real save path, but storage I/O stubbed: snapshot returns a tiny frozen set,
    # async_save + encode are no-ops. The two clocks supply the timings.
    coord._store.async_save = AsyncMock()
    coord._availability_storage.prune = MagicMock()
    coord._availability_storage.snapshot = MagicMock(return_value={"e": [(1, 2.0)]})

    cpu_sec = SAVE_SLOW_WARN_CPU_MS / 1000  # CPU warn threshold, seconds
    stall_sec = SAVE_STALL_DEBUG_MS / 1000  # wall stall-debug threshold, seconds

    # Per save the code reads perf_counter 4x (total0, wall0, wall_end, total_end)
    # and thread_time 2x (cpu0, cpu_end), in that interleaved order. Script each
    # clock independently: wall span = wall_end-wall0, cpu span = cpu_end-cpu0.
    def perf_script(*wall_spans_s):
        ticks = []
        for w in wall_spans_s:
            # total0, wall0, wall_end (= wall0 + span), total_end
            ticks += [0.0, 0.0, w, w + 0.001]
        return iter(ticks)

    def cpu_script(*cpu_spans_s):
        ticks = []
        for c in cpu_spans_s:
            ticks += [0.0, c]  # cpu0, cpu_end
        return iter(ticks)

    # 6 saves:
    # 1) CPU over -> WARN (first cross). wall also high but (i) wins via elif order.
    # 2) CPU lower-but-still-over -> NO re-warn (peak-gate).
    # 3) CPU new worst -> re-WARN.
    # 4) CPU ~0 but wall over stall threshold -> NO warn, stall++ + stall scalars.
    # 5) both ~0 -> silent.
    # 6) CPU over threshold (not a new peak) + wall over stall threshold -> must NOT be
    #    miscounted as a host stall (the (ii) CPU-ceiling guard): no warn (peak-gate),
    #    no stall++ (cpu > SAVE_SLOW_WARN_CPU_MS fails the ceiling).
    perf = perf_script(
        cpu_sec + 1.0,
        cpu_sec + 0.5,
        cpu_sec + 3.0,
        stall_sec + 1.0,
        0.001,
        stall_sec + 2.0,
    )
    cpu = cpu_script(
        cpu_sec + 1.0, cpu_sec + 0.5, cpu_sec + 3.0, 0.0, 0.0005, cpu_sec + 0.5
    )
    with (
        patch.object(coord_mod.time, "perf_counter", lambda: next(perf)),
        patch.object(coord_mod.time, "thread_time", lambda: next(cpu)),
        patch.object(coord_mod, "_LOGGER") as mock_log,
        # Freeze gc collection counts so no save reads a gen-1/gen-2 delta — this test
        # exercises the pure-CPU WARN path, not the GC-contaminated suppression (that is
        # test_slow_save_gc_in_span_suppresses_warn). Without this the real interpreter's
        # background GC could bump a counter mid-span and flip a save to silent.
        patch.object(
            coord_mod.gc,
            "get_stats",
            MagicMock(return_value=[{"collections": 0} for _ in range(3)]),
        ),
        patch.object(
            coord_mod.AvailabilityStorage,
            "encode_snapshot",
            MagicMock(return_value={}),
        ),
    ):
        for _ in range(6):
            await coord._async_save_storage()

    # (i) Peak-gate: WARN at save 1 (first cross) and save 3 (new worst) only.
    # Save 6 is high-cpu but not a new peak -> no re-warn.
    assert mock_log.warning.call_count == 2
    # (ii) Exactly one host-stall demotion (save 4), never a WARN; stall scalars set.
    # Save 6 (high cpu + high wall, not new peak) must NOT bump the stall count — the
    # CPU-ceiling guard keeps a genuine-CPU save out of the host-stall bucket.
    assert coord._save_stall_count == 1
    assert coord._last_stall_wall_ms == pytest.approx((stall_sec + 1.0) * 1000)
    assert coord._last_stall_at is not None
    # Diagnostics stamped from the LAST save (save 6): cpu = (cpu_sec+0.5)s,
    # wall = (stall_sec+2.0)s — both are always recorded regardless of branch.
    assert coord._last_save_onloop_cpu_ms == pytest.approx((cpu_sec + 0.5) * 1000)
    assert coord._last_save_onloop_wall_ms == pytest.approx((stall_sec + 2.0) * 1000)
    assert coord._last_save_total_ms is not None
    assert coord._last_save_bucket_count == 1  # one entity, one bucket row


async def test_slow_save_gc_in_span_suppresses_warn(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Issue #145: a high-CPU save caused by a GC firing in-span must NOT WARN.

    thread_time() cannot distinguish our prune+snapshot CPU from a Python garbage
    collection that happens to run during the span — gc runs on the loop thread and
    burns real CPU that thread_time() counts as ours. A gen-2 sweep of HA's whole
    heap can cost seconds, dwarfing our ~1ms. The fix reads gc.get_stats() collection
    counts across the span; a gen-1/gen-2 delta means the CPU figure is contaminated,
    so the (i) WARN branch is gated on `not gc_ran`. Two saves, same high CPU:
      save 1 — a gen-2 collection fired in-span  -> NO warn (suppressed, falls silent)
      save 2 — no collection fired               -> WARN (genuine slow save preserved)
    """
    import custom_components.entity_availability.coordinator as coord_mod
    from custom_components.entity_availability.coordinator import SAVE_SLOW_WARN_CPU_MS

    with patch.object(
        EntityAvailabilityCoordinator, "_async_load_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store.async_save = AsyncMock()
    coord._availability_storage.prune = MagicMock()
    coord._availability_storage.snapshot = MagicMock(return_value={"e": [(1, 2.0)]})

    cpu_sec = SAVE_SLOW_WARN_CPU_MS / 1000
    # Both saves: wall span and CPU span identically well over the warn threshold.
    # perf_counter is read 4x per save, in this order: t_total0 (before the loop over
    # device_states), t_onloop_wall0 and wall_end (around prune+snapshot), and total_end
    # (after the executor encode). So the 4-value block per save is
    # [total0, wall0, wall_end, total_end] and the `* 2` feeds both saves — all 8 are
    # consumed. onloop_wall_ms here is ~(cpu_sec+2)s (high), not 0.
    perf = iter(
        [0.0, 0.0, cpu_sec + 2.0, cpu_sec + 2.001] * 2
    )  # [total0, wall0, wall_end, total_end] per save
    cpu = iter([0.0, cpu_sec + 2.0] * 2)  # cpu0, cpu_end per save

    # gc.get_stats() is read twice per save (before, after). Save 1: gen-2 count
    # advances 0->1 between the two reads (a collection fired in-span). Save 2: counts
    # unchanged (no collection). Each list is a fresh object so the before-snapshot the
    # code took is not mutated under it.
    def stats(gen0, gen1, gen2):
        return [
            {"collections": gen0},
            {"collections": gen1},
            {"collections": gen2},
        ]

    gc_reads = iter(
        [
            stats(5, 2, 0),  # save 1 before
            stats(5, 2, 1),  # save 1 after  -> gen-2 delta = 1 -> gc_ran
            stats(5, 2, 1),  # save 2 before
            stats(5, 2, 1),  # save 2 after  -> no delta -> genuine slow save
        ]
    )

    with (
        patch.object(coord_mod.time, "perf_counter", lambda: next(perf)),
        patch.object(coord_mod.time, "thread_time", lambda: next(cpu)),
        patch.object(coord_mod.gc, "get_stats", lambda: next(gc_reads)),
        patch.object(coord_mod, "_LOGGER") as mock_log,
        patch.object(
            coord_mod.AvailabilityStorage, "encode_snapshot", MagicMock(return_value={})
        ),
    ):
        await coord._async_save_storage()  # save 1: GC in-span -> suppressed
        assert mock_log.warning.call_count == 0
        # Save 1 hit branch (iii) — suppressed, not a host stall. Pin the fall-through:
        # it must NOT be miscounted as a host stall, and it MUST bump the GC-contaminated
        # counter so the otherwise-invisible suppression is visible in diagnostics.
        assert coord._save_stall_count == 0
        assert coord._last_stall_at is None
        assert coord._gc_contaminated_save_count == 1
        await coord._async_save_storage()  # save 2: no GC -> genuine WARN
        assert mock_log.warning.call_count == 1
        # Save 2 WARNed, did not touch either non-WARN counter.
        assert coord._save_stall_count == 0
        assert coord._gc_contaminated_save_count == 1

    # The surviving WARN is the genuine-slow one from save 2.
    msg = mock_log.warning.call_args[0][0]
    assert "Slow storage save" in msg


async def test_slow_save_gen0_delta_does_not_suppress_warn(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """A gen-0 collection in-span is cheap and constant, so it must NOT suppress the
    WARN — only gen-1/gen-2 (the expensive, multi-second sweeps) mark the CPU figure
    as GC-contaminated. Guards against keying `gc_ran` off gen-0 and silencing a
    genuinely slow save on every poll (gen-0 fires constantly)."""
    import custom_components.entity_availability.coordinator as coord_mod
    from custom_components.entity_availability.coordinator import SAVE_SLOW_WARN_CPU_MS

    with patch.object(
        EntityAvailabilityCoordinator, "_async_load_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store.async_save = AsyncMock()
    coord._availability_storage.prune = MagicMock()
    coord._availability_storage.snapshot = MagicMock(return_value={"e": [(1, 2.0)]})

    cpu_sec = SAVE_SLOW_WARN_CPU_MS / 1000
    perf = iter([0.0, 0.0, cpu_sec + 2.0, cpu_sec + 2.001])
    cpu = iter([0.0, cpu_sec + 2.0])
    gc_reads = iter(
        [
            [{"collections": 5}, {"collections": 2}, {"collections": 0}],  # before
            [{"collections": 9}, {"collections": 2}, {"collections": 0}],  # gen-0 only
        ]
    )
    with (
        patch.object(coord_mod.time, "perf_counter", lambda: next(perf)),
        patch.object(coord_mod.time, "thread_time", lambda: next(cpu)),
        patch.object(coord_mod.gc, "get_stats", lambda: next(gc_reads)),
        patch.object(coord_mod, "_LOGGER") as mock_log,
        patch.object(
            coord_mod.AvailabilityStorage, "encode_snapshot", MagicMock(return_value={})
        ),
    ):
        await coord._async_save_storage()

    assert mock_log.warning.call_count == 1  # gen-0 delta alone does not suppress


async def test_save_persists_stall_block(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """A save serializes the CURRENT stall counters into the payload (hoisted above
    the payload build, so it reflects THIS save, not the previous one)."""
    import custom_components.entity_availability.coordinator as coord_mod
    from custom_components.entity_availability.coordinator import SAVE_STALL_DEBUG_MS

    with patch.object(
        EntityAvailabilityCoordinator, "_async_load_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store.async_save = AsyncMock()
    coord._availability_storage.prune = MagicMock()
    coord._availability_storage.snapshot = MagicMock(return_value={"e": [(1, 2.0)]})

    stall_sec = SAVE_STALL_DEBUG_MS / 1000
    # One save that is a host stall (cpu ~0, wall over threshold) -> count becomes 1,
    # and the payload handed to async_save must already carry count==1 (not 0).
    perf = iter(
        [0.0, 0.0, stall_sec + 1.0, stall_sec + 1.001]
    )  # total0,wall0,wall_end,total_end
    cpu = iter([0.0, 0.0])  # cpu0, cpu_end
    with (
        patch.object(coord_mod.time, "perf_counter", lambda: next(perf)),
        patch.object(coord_mod.time, "thread_time", lambda: next(cpu)),
        patch.object(
            coord_mod.AvailabilityStorage, "encode_snapshot", MagicMock(return_value={})
        ),
    ):
        await coord._async_save_storage()

    saved = coord._store.async_save.call_args[0][0]
    assert (
        saved["stall"]["count"] == 1
    )  # hoisted: reflects THIS save, not pre-increment 0
    assert saved["stall"]["last_wall_ms"] == pytest.approx((stall_sec + 1.0) * 1000)
    assert saved["stall"]["last_at"] is not None
    # The GC-contaminated counter rides in the same persisted block (0 here — this
    # save was a pure host stall, not a GC-contaminated one).
    assert saved["stall"]["gc_contaminated_count"] == 0


async def test_load_storage_restores_and_accumulates_stall(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Stall counters persist across restarts: load SEEDS from the stored block
    (monotonic accumulation), it does not reset to 0 — so a diagnostics download
    after the restart a freeze prompts still shows the stall history."""
    hass = mock_hass
    stored = {
        "availability": {},
        "suppressed": {},
        "device_states": {},
        "stall": {
            "count": 3,
            "last_wall_ms": 4200.0,
            "last_at": "2026-11-10T09:00:00+00:00",
            "gc_contaminated_count": 7,
        },
    }
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert coord._save_stall_count == 3  # seeded, not reset
    assert coord._last_stall_wall_ms == pytest.approx(4200.0)
    assert coord._last_stall_at == "2026-11-10T09:00:00+00:00"
    assert coord._gc_contaminated_save_count == 7  # seeded, not reset


async def test_load_storage_stall_block_missing_or_corrupt(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A payload with no stall block (upgrade) or a corrupt one (hand-edited /
    bit-rot) degrades to defaults and never crashes load — and a corrupt block does
    not break a later real stall's += / max()."""
    hass = mock_hass

    # (a) missing key -> defaults, no KeyError
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(
        return_value={"availability": {}, "suppressed": {}, "device_states": {}}
    )
    coord._store.async_save = AsyncMock()
    await coord._async_load_storage()
    assert coord._save_stall_count == 0
    assert coord._last_stall_wall_ms is None
    assert coord._last_stall_at is None
    assert coord._gc_contaminated_save_count == 0  # missing key -> default, no KeyError

    # (b) corrupt block: non-dict + bad types + NaN wall -> all ignored, defaults kept,
    # and the attrs stay the right types so a later += / max() can't TypeError.
    for bad in (
        [1, 2, 3],
        {
            "count": "x",
            "last_wall_ms": [9, 9],
            "last_at": 5,
            "gc_contaminated_count": "x",
        },
        {
            "count": True,
            "last_wall_ms": float("nan"),
            "last_at": None,
            "gc_contaminated_count": True,
        },
        # negative values from a hand-edited file are rejected (count/wall are
        # monotonic non-negative; a negative would poison the diagnostics)
        {
            "count": -5,
            "last_wall_ms": -100.0,
            "last_at": None,
            "gc_contaminated_count": -5,
        },
    ):
        coord2 = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord2._store = MagicMock()
        coord2._store.async_load = AsyncMock(
            return_value={
                "availability": {},
                "suppressed": {},
                "device_states": {},
                "stall": bad,
            }
        )
        coord2._store.async_save = AsyncMock()
        await coord2._async_load_storage()
        assert coord2._save_stall_count == 0  # bool True rejected, "x" rejected
        assert coord2._last_stall_wall_ms is None  # list + NaN rejected
        # gc counter rejects the same way (str / bool / negative all -> default 0)
        assert coord2._gc_contaminated_save_count == 0
        # a later real stall still works (no TypeError from a poisoned attr)
        coord2._save_stall_count += 1
        coord2._last_stall_wall_ms = max(coord2._last_stall_wall_ms or 0.0, 2500.0)
        assert coord2._save_stall_count == 1
        assert coord2._last_stall_wall_ms == pytest.approx(2500.0)


async def test_state_change_online_device(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test that online device is tracked correctly."""
    hass = mock_hass
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    # All devices are STATE_ON, so none should be offline
    for entity_id, device in coord.device_states.items():
        assert device.is_offline is False
        assert device.is_degraded is False


async def test_cooldown_device_stays_online_within_cooldown(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test device remains online during cooldown period."""
    hass = mock_hass
    # Set device_a to unavailable
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        # First update - starts cooldown
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.cooldown_start is not None
        assert device_a.is_offline is False  # Still within cooldown


async def test_cooldown_device_goes_offline_after_cooldown(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test device goes offline after cooldown expires."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        # First update - sets cooldown_start
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.is_offline is False

        # Simulate time passing beyond cooldown (60s default)
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()

        assert device_a.is_offline is True
        assert device_a.offline_since is not None


async def test_device_recovery_after_offline(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test device recovery is tracked correctly."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        # Force device offline
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=120)
        await coord._async_update_data()
        assert device_a.is_offline is True

        # Now bring it back online
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()
        assert device_a.is_offline is False
        assert device_a.last_recovery is not None
        assert device_a.last_downtime_seconds is not None
        assert device_a.cooldown_start is None


async def test_staleness_detection(mock_hass: HomeAssistant, mock_config_data) -> None:
    """Test that stale devices are detected as degraded."""
    hass = mock_hass
    # Override staleness threshold to 10 minutes
    staleness_config_data = dict(mock_config_data)
    staleness_config_data[CONF_STALENESS_THRESHOLD] = 10

    staleness_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=staleness_config_data,
        entry_id="test_entry_staleness",
        unique_id=f"{DOMAIN}_test_staleness",
    )

    # Set last_changed to 15 minutes ago
    old_time = datetime.now(timezone.utc) - timedelta(minutes=15)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, staleness_entry)
        coord._last_update = None

        # Set state then replace with a State that has old last_changed
        hass.states.async_set(
            "binary_sensor.device_a",
            STATE_ON,
            {"friendly_name": "Device A"},
        )
        hass.states._states["binary_sensor.device_a"] = State(
            "binary_sensor.device_a",
            STATE_ON,
            {"friendly_name": "Device A"},
            last_changed=old_time,
            last_updated=old_time,
        )

        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.is_degraded is True
    assert device_a.is_offline is False


async def test_battery_detection_from_attributes(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test battery level detection from entity attributes."""
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A", "battery_level": 15},
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.battery_level == 15
    assert device_a.is_degraded is True  # battery < 20 threshold


async def test_battery_detection_from_companion_entity(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test battery level detection from companion battery entity."""
    hass = mock_hass
    # No battery in attributes
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A"},
    )
    # Add companion battery entity
    hass.states.async_set("sensor.device_a_battery", "10")

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.battery_level == 10
    assert device_a.is_degraded is True


async def test_battery_cleared_when_entity_bad(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Battery retains last-known across sensor flaps while the entity is
    healthy, but drops to None once the tracked entity itself goes bad — so a
    dead-battery device (whose battery sensor reads "unknown") never shows a
    stale "100%" next to an offline row. Also guards against a spurious
    "battery recovered" event when a genuinely-low battery dies."""
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a", STATE_ON, {"friendly_name": "Device A"}
    )
    hass.states.async_set("sensor.device_a_battery", "100")

    battery_ok_events: list = []
    hass.bus.async_listen(EVENT_BATTERY_OK, lambda e: battery_ok_events.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        # (1) baseline: healthy entity + 100% battery -> level recorded
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.battery_level == 100

        # (2) battery sensor flaps to "unknown" while the ENTITY stays online
        #     -> last-known 100 retained (protects flapping RTL-SDR/MQTT sensors)
        hass.states.async_set("sensor.device_a_battery", STATE_UNKNOWN)
        coord._last_update = None
        await coord._async_update_data()
        assert device_a.battery_level == 100

        # (3) tracked entity goes bad AND is CONFIRMED offline (cooldown
        #     elapsed past grace) AND its battery reads "unknown" (dead device)
        #     -> stale level cleared to None on the offline-transition pass. The
        #     clear rides the same pass as the offline_count change (not a later
        #     quiet poll) so the write-dedup can't drop it; a transient bad state
        #     that never confirms offline keeps the last-known level (see
        #     test_battery_survives_restart).
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
        coord._last_update = None
        await coord._async_update_data()
        # Backdate cooldown so the next update confirms offline.
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(
            seconds=DEFAULT_COOLDOWN + 10
        )
        coord._last_update = None
        await coord._async_update_data()
        assert device_a.is_offline is True
        # Battery cleared on the same pass the offline transition fired.
        assert device_a.battery_level is None

    # (4) a genuinely-low battery that then dies must NOT fire a spurious
    #     "battery recovered": is_low_battery stays True, no EVENT_BATTERY_OK.
    hass.states.async_set(
        "binary_sensor.device_b", STATE_ON, {"friendly_name": "Device B"}
    )
    hass.states.async_set("sensor.device_b_battery", "5")
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord2 = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord2._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord2._last_update = None
        await coord2._async_update_data()
        device_b = coord2.device_states["binary_sensor.device_b"]
        assert device_b.is_low_battery is True

        battery_ok_events.clear()
        hass.states.async_set("binary_sensor.device_b", STATE_UNAVAILABLE)
        hass.states.async_set("sensor.device_b_battery", STATE_UNKNOWN)
        coord2._last_update = None
        await coord2._async_update_data()
        # Backdate cooldown so the device is confirmed offline; the battery
        # clears on the same pass the offline transition fires.
        device_b.cooldown_start = datetime.now(timezone.utc) - timedelta(
            seconds=DEFAULT_COOLDOWN + 10
        )
        coord2._last_update = None
        await coord2._async_update_data()
        await hass.async_block_till_done()
        assert device_b.is_offline is True
        assert device_b.battery_level is None
        assert device_b.is_low_battery is True
        assert battery_ok_events == []


async def test_battery_survives_restart(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Regression for #111: after an HA restart the tracked entity is
    transiently unavailable before its first poll (is_bad=True, battery sensor
    reads nothing) while device.is_offline is still False (restored from
    storage). The restored battery_level must survive — not get wiped — until
    the battery sensor reports again. Battery-clear is gated on is_offline, so
    a not-offline device keeps its last-known level through the transient."""
    from custom_components.entity_availability.models import DeviceState

    hass = mock_hass
    # Entity restored from storage but still unavailable on first update.
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

        # Simulate _async_load_storage: healthy device (not offline) with a
        # persisted battery_level.
        restored = DeviceState(entity_id="binary_sensor.device_a")
        restored.is_offline = False
        restored.battery_level = 87
        coord._device_states["binary_sensor.device_a"] = restored

        # Fresh startup — inside the grace window.
        coord._startup_time = datetime.now(timezone.utc)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        # Battery NOT wiped by the transient unavailable state.
        assert device_a.battery_level == 87
        assert device_a.is_offline is False


async def test_battery_retained_when_offline_but_reading_alive(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A device whose battery sensor is still reporting while the tracked entity
    goes offline keeps its last-known level — the offline-edge clear fires only
    when there is no fresh reading (dead device). This is the retain contract
    smoke-covered by EC59; here it pins the offline-edge branch that skips the
    clear when fresh_level is not None."""
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a", STATE_ON, {"friendly_name": "Device A"}
    )
    # Battery reported via the auto-detected companion sensor so it stays
    # readable even when the tracked entity flips unavailable.
    hass.states.async_set("sensor.device_a_battery", "82")

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.battery_level == 82

        # Entity goes unavailable but the battery sensor keeps reporting 82.
        hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
        coord._last_update = None
        await coord._async_update_data()
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(
            seconds=DEFAULT_COOLDOWN + 10
        )
        coord._last_update = None
        await coord._async_update_data()
        assert device_a.is_offline is True
        # Reading still alive (fresh_level=82) -> level retained, not cleared.
        assert device_a.battery_level == 82


async def test_load_storage_clears_battery_for_restored_offline_device(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Upgrade-path guard (#111 follow-up): storage written by <=0.5.5 can hold
    a device persisted is_offline=True together with a stale numeric
    battery_level (the old code cleared on is_bad, not at the offline edge). On
    the first boot after the fix such a device never re-hits the offline
    transition (already offline => no edge), so the edge-clear can't fire; the
    restore must drop the stale level so no misleading % lingers. A restored
    online device keeps its level (the #111 retention path)."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": (
                    datetime.now(timezone.utc) - timedelta(hours=23)
                ).isoformat(),
                "cooldown_start": None,
                "battery_level": 100,
                "last_changed": (
                    datetime.now(timezone.utc) - timedelta(hours=23)
                ).isoformat(),
            },
            "binary_sensor.device_b": {
                "is_offline": False,
                "offline_since": None,
                "cooldown_start": None,
                "battery_level": 55,
                "last_changed": datetime.now(timezone.utc).isoformat(),
            },
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    # Offline device: stale battery dropped on restore.
    assert coord._device_states["binary_sensor.device_a"].battery_level is None
    # Online device: battery retained.
    assert coord._device_states["binary_sensor.device_b"].battery_level == 55


async def test_suppression_skips_availability_tracking(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test that suppressed devices are skipped during update."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        # Initialize device states
        await coord._async_update_data()

        # Suppress device_a
        coord.suppress_entity(
            "binary_sensor.device_a",
            datetime.now(timezone.utc) + timedelta(hours=1),
        )

        # Now update again - device_a should be skipped
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.is_suppressed is True


async def test_suppression_expiry(mock_hass: HomeAssistant, mock_config_entry) -> None:
    """Test that suppression expires when time is reached."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        await coord._async_update_data()

        # Suppress with a time in the past
        past_time = datetime.now(timezone.utc) - timedelta(seconds=1)
        coord.suppress_entity("binary_sensor.device_a", past_time)
        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.is_suppressed is True

        # Next update should clear suppression
        await coord._async_update_data()
        assert device_a.is_suppressed is False
        assert device_a.suppress_until is None


async def test_suppress_and_unsuppress(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test suppress and unsuppress methods."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        future_time = datetime.now(timezone.utc) + timedelta(hours=2)
        coord.suppress_entity("binary_sensor.device_b", future_time)
        assert coord.device_states["binary_sensor.device_b"].is_suppressed is True

        coord.unsuppress_entity("binary_sensor.device_b")
        assert coord.device_states["binary_sensor.device_b"].is_suppressed is False
        assert coord.device_states["binary_sensor.device_b"].suppress_until is None


async def test_suppress_nonexistent_entity(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test suppress on unknown entity does nothing."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        # Should not raise
        coord.suppress_entity("sensor.does_not_exist", None)
        coord.unsuppress_entity("sensor.does_not_exist")


async def test_state_none_is_bad(mock_hass: HomeAssistant, mock_config_data) -> None:
    """Test that entity with no state (None) is considered bad."""
    hass = mock_hass
    # Add an entity to the config that doesn't exist in states
    none_config_data = dict(mock_config_data)
    none_config_data[CONF_ENTITIES] = ["binary_sensor.nonexistent"]

    none_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=none_config_data,
        entry_id="test_entry_none",
        unique_id=f"{DOMAIN}_test_none",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, none_entry)
        coord._last_update = None
        await coord._async_update_data()

        device = coord.device_states["binary_sensor.nonexistent"]
        # First update: cooldown_start is set, but device is not yet offline
        assert device.cooldown_start is not None
        assert device.is_offline is False

        # After cooldown
        device.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()
        assert device.is_offline is True


async def test_unknown_state_is_bad(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test that 'unknown' state is treated as bad."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNKNOWN)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.cooldown_start is not None


async def test_battery_detection_from_device_registry(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test battery level detection via device registry lookup."""
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A"},
    )
    hass.states.async_set("sensor.device_a_bat_level", "42")

    mock_ent_entry = MagicMock()
    mock_ent_entry.device_id = "device_123"

    mock_bat_entry = MagicMock()
    mock_bat_entry.entity_id = "sensor.device_a_bat_level"
    mock_bat_entry.original_device_class = "battery"
    mock_bat_entry.device_class = "battery"

    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
        patch(
            "custom_components.entity_availability.coordinator.er.async_entries_for_device"
        ) as mock_entries,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = mock_ent_entry
        mock_er.return_value = mock_ent_reg
        mock_entries.return_value = [mock_bat_entry]

        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.battery_level == 42


class TestParseBatteryState:
    """Tests for _parse_battery_state static method."""

    def test_numeric_string(self):
        """Test numeric string returns int."""
        assert EntityAvailabilityCoordinator._parse_battery_state("85") == 85

    def test_float_string(self):
        """Test float string returns int."""
        assert EntityAvailabilityCoordinator._parse_battery_state("42.7") == 42

    def test_low_string(self):
        """Test 'low' returns 0."""
        assert EntityAvailabilityCoordinator._parse_battery_state("low") == 0

    def test_low_uppercase(self):
        """Test 'Low' returns 0."""
        assert EntityAvailabilityCoordinator._parse_battery_state("Low") == 0

    def test_invalid_string(self):
        """Test invalid string returns None."""
        assert EntityAvailabilityCoordinator._parse_battery_state("full") is None

    def test_empty_string(self):
        """Test empty string returns None."""
        assert EntityAvailabilityCoordinator._parse_battery_state("") is None


async def test_battery_low_text_state(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test battery entity with 'low' text state is treated as 0."""
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A"},
    )
    hass.states.async_set("sensor.device_a_battery", "low")

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.battery_level == 0
    assert device_a.is_degraded is True


async def test_startup_grace_blocks_new_offline_transitions(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """During startup grace period, new offline transitions are suppressed."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        # Simulate startup: set startup_time to now (still within grace period)
        coord._startup_time = datetime.now(timezone.utc)
        coord._last_update = None

        # Run cooldown well past threshold by backdating cooldown_start
        await coord._async_update_data()

        coord._device_states["binary_sensor.device_a"].cooldown_start = datetime.now(
            timezone.utc
        ) - timedelta(seconds=DEFAULT_COOLDOWN + 10)
        await coord._async_update_data()

    # Grace period active — transition must be blocked
    assert coord.device_states["binary_sensor.device_a"].is_offline is False


async def test_startup_grace_allows_transition_after_expiry(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """After grace period expires, offline transitions proceed normally."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        # Startup time in the past — grace period expired
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None
        await coord._async_update_data()
        coord._device_states["binary_sensor.device_a"].cooldown_start = datetime.now(
            timezone.utc
        ) - timedelta(seconds=DEFAULT_COOLDOWN + 10)
        await coord._async_update_data()

    assert coord.device_states["binary_sensor.device_a"].is_offline is True


async def test_debounce_cancel_on_rapid_state_changes(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Rapid state changes cancel the previous debounce timer, scheduling only one refresh."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        cancel_calls = []

        def make_cancel():
            called = []

            def cancel():
                called.append(True)
                cancel_calls.append(True)

            return cancel, called

        first_cancel, first_called = make_cancel()
        second_cancel, _ = make_cancel()

        with patch(
            "custom_components.entity_availability.coordinator.async_call_later",
            side_effect=[first_cancel, second_cancel],
        ):
            entity_id = "binary_sensor.test"

            def make_event(eid):
                evt = MagicMock()
                evt.data.get.side_effect = lambda key, default=None: (
                    eid if key == "entity_id" else None
                )
                return evt

            # First state change — schedules the group-wide timer, no previous cancel
            coord._handle_state_change(make_event(entity_id))
            assert coord._refresh_timer is first_cancel
            assert len(cancel_calls) == 0

            # Second rapid state change (any entity) — cancels first, re-arms
            coord._handle_state_change(make_event("binary_sensor.other"))
            assert coord._refresh_timer is second_cancel
            assert len(cancel_calls) == 1  # first timer was cancelled


async def test_burst_coalesces_to_single_refresh(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """N state changes inside the debounce window trigger exactly ONE refresh.

    This is the fix for the O(N²) fan-out: previously each of N entities armed
    its own timer, each firing a full refresh (N refreshes for one burst).
    """
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        captured = []

        def fake_call_later(h, delay, callback):
            captured.append(callback)
            return lambda: None

        def make_event(eid):
            evt = MagicMock()
            evt.data.get.side_effect = lambda key, default=None: (
                eid if key == "entity_id" else None
            )
            return evt

        with patch(
            "custom_components.entity_availability.coordinator.async_call_later",
            side_effect=fake_call_later,
        ):
            # 50 entities flap in one window — only the last-armed timer survives
            for i in range(50):
                coord._handle_state_change(make_event(f"binary_sensor.e{i}"))

        # async_call_later was invoked once per event (re-arm), but only ONE
        # timer is live; firing it schedules exactly one coalesced refresh.
        assert len(captured) == 50
        with patch.object(coord, "async_refresh", new_callable=AsyncMock) as ref:
            captured[-1](None)  # last-armed timer fires
            await hass.async_block_till_done()
        assert ref.await_count == 1


async def test_event_during_refresh_triggers_trailing_rerun(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """An event arriving mid-refresh re-runs the refresh once (no lost update)."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        refresh_calls = []

        async def fake_refresh():
            refresh_calls.append(True)
            # First refresh: simulate an event landing while we're running
            if len(refresh_calls) == 1:
                coord._refresh_again = True

        with patch.object(coord, "async_refresh", side_effect=fake_refresh):
            await coord._run_coalesced_refresh()

        # Ran twice: the initial run + one trailing re-run for the mid-flight event
        assert len(refresh_calls) == 2
        assert coord._refresh_again is False
        assert coord._refresh_task is None


async def test_debounced_group_refresh_flags_when_task_in_flight(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """When a refresh task is already running, the timer only sets the re-run flag."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    running = MagicMock()
    running.done.return_value = False
    coord._refresh_task = running

    with patch.object(hass, "async_create_task") as mock_task:
        coord._debounced_group_refresh(None)

    assert coord._refresh_again is True
    mock_task.assert_not_called()


async def test_recovery_attributes_across_multiple_cycles(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """last_recovery and last_downtime_seconds update correctly across multiple offline/online cycles."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None

        # --- Cycle 1: go offline then recover ---
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=120)
        await coord._async_update_data()
        assert device_a.is_offline is True

        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()
        assert device_a.is_offline is False
        first_recovery = device_a.last_recovery
        first_downtime = device_a.last_downtime_seconds
        assert first_recovery is not None
        assert first_downtime is not None and first_downtime > 0

        # --- Cycle 2: go offline again then recover ---
        hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
        await coord._async_update_data()
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=120)
        await coord._async_update_data()
        assert device_a.is_offline is True

        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()
        assert device_a.is_offline is False

        # second recovery must be a newer timestamp than first
        assert device_a.last_recovery is not None
        assert device_a.last_recovery >= first_recovery
        assert device_a.last_downtime_seconds is not None


async def test_suppressed_entity_skips_availability_storage(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Suppressed entity does not record online/offline time in availability storage."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        coord.suppress_entity(
            "binary_sensor.device_a",
            datetime.now(timezone.utc) + timedelta(hours=1),
        )

        # Patch storage methods to detect if they're called for device_a
        record_online_calls = []
        record_offline_calls = []
        original_online = coord._availability_storage.record_online
        original_offline = coord._availability_storage.record_offline

        def tracking_online(entity_id, *args, **kwargs):
            if entity_id == "binary_sensor.device_a":
                record_online_calls.append(entity_id)
            return original_online(entity_id, *args, **kwargs)

        def tracking_offline(entity_id, *args, **kwargs):
            if entity_id == "binary_sensor.device_a":
                record_offline_calls.append(entity_id)
            return original_offline(entity_id, *args, **kwargs)

        coord._availability_storage.record_online = tracking_online
        coord._availability_storage.record_offline = tracking_offline

        await coord._async_update_data()

    assert record_online_calls == [], "suppressed entity should not record online time"
    assert record_offline_calls == [], (
        "suppressed entity should not record offline time"
    )


async def test_async_shutdown_cancels_refresh_timer(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """async_shutdown cancels the pending refresh timer and clears the re-run flag."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        cancel_called = []

        def fake_cancel():
            cancel_called.append(True)

        coord._refresh_timer = fake_cancel
        coord._refresh_again = True

        await coord.async_shutdown()

    assert len(cancel_called) == 1
    assert coord._refresh_timer is None
    assert coord._refresh_again is False


async def test_async_update_data_save_error_logs_warning(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """When _async_save_storage raises, a warning is logged (no crash, retries next tick)."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ) as mock_save:
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        # First tick (_last_save is None) hits the save path; make it raise.
        mock_save.side_effect = RuntimeError("disk full")

        with patch(
            "custom_components.entity_availability.coordinator._LOGGER"
        ) as mock_logger:
            await coord._async_update_data()

        mock_logger.warning.assert_called_once()
        # Save failed, so _last_save was never stamped — still None, retries next tick.
        assert coord._last_save is None


async def test_device_state_persistence_prevents_restart_retrigger(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Offline state persisted and restored — no False→True transition on restart."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    offline_since = datetime.now(timezone.utc) - timedelta(hours=1)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

        # Simulate what _async_load_storage restores: device was already offline
        from custom_components.entity_availability.models import DeviceState

        restored = DeviceState(entity_id="binary_sensor.device_a")
        restored.is_offline = True
        restored.offline_since = offline_since
        coord._device_states["binary_sensor.device_a"] = restored

        # Grace period expired (simulating past startup)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    # Still offline — no transition — no automation trigger
    assert device_a.is_offline is True
    # offline_since preserved from storage, not reset
    assert device_a.offline_since == offline_since


async def test_elapsed_capped_after_long_gap(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Elapsed time is capped at SCAN_INTERVAL*2 to prevent availability gaps after HA sleep."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        # Simulate 10-minute gap (e.g. after HA restart or sleep)
        coord._last_update = datetime.now(timezone.utc) - timedelta(minutes=10)
        # Existing history: the first-bucket lead-in credit (A17) must not apply.
        for eid in coord.entry.data[CONF_ENTITIES]:
            coord._availability_storage.get_or_create_bucket(
                eid, datetime.now(timezone.utc)
            )

        recorded_seconds = []
        original = coord._availability_storage.record_online

        def capturing_record_online(entity_id, seconds, now):
            recorded_seconds.append(seconds)
            return original(entity_id, seconds, now)

        coord._availability_storage.record_online = capturing_record_online

        await coord._async_update_data()

    assert recorded_seconds, "record_online should have been called"
    assert all(s <= SCAN_INTERVAL * 2 for s in recorded_seconds), (
        f"elapsed not capped: {recorded_seconds}"
    )


async def test_offline_since_equals_cooldown_start(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """offline_since is set to cooldown_start (first detection), not now (transition time)."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None

        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]

        backdate = datetime.now(timezone.utc) - timedelta(seconds=DEFAULT_COOLDOWN + 10)
        device_a.cooldown_start = backdate

        await coord._async_update_data()

    assert device_a.is_offline is True
    assert device_a.offline_since == backdate, (
        "offline_since must equal cooldown_start, not now"
    )


async def test_periodic_save_wall_clock_gate(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Storage saves at most once per SAVE_MIN_INTERVAL (wall-clock), not per tick.

    First dirty tick saves immediately (seeds _last_save); further ticks within
    the interval do NOT save; a tick past the interval saves again.
    """
    hass = mock_hass

    save_calls = []

    async def counting_save(self_inner):
        # Mirror the real method's stamp so the gate can advance.
        save_calls.append(True)
        self_inner._last_save = datetime.now(timezone.utc)
        self_inner._dirty = False

    with patch.object(
        EntityAvailabilityCoordinator,
        "_async_save_storage",
        new=counting_save,
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        # First tick: _last_save is None -> saves immediately (seed).
        await coord._async_update_data()
        assert len(save_calls) == 1, "first dirty tick should save (seed)"

        # Several more ticks within the interval -> no further save.
        for _ in range(5):
            await coord._async_update_data()
        assert len(save_calls) == 1, "ticks within SAVE_MIN_INTERVAL must not save"

        # Backdate _last_save beyond the interval -> next tick saves.
        coord._last_save = datetime.now(timezone.utc) - timedelta(
            seconds=SAVE_MIN_INTERVAL + 1
        )
        await coord._async_update_data()
        assert len(save_calls) == 2, "a tick past SAVE_MIN_INTERVAL should save"


async def test_shutdown_save_only_when_dirty(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """async_shutdown saves storage only when dirty flag is set."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ) as mock_save:
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

        # Not dirty — shutdown should not save
        coord._dirty = False
        await coord.async_shutdown()
        mock_save.assert_not_called()

        # Dirty — shutdown should save
        coord._dirty = True
        await coord.async_shutdown()
        mock_save.assert_called_once()


async def test_battery_map_falsy_returns_none(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Battery map entry of None or empty string returns None (entity skipped)."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)

    for falsy_value in [None, ""]:
        config = dict(mock_config_data)
        config[CONF_BATTERY_ENTITY_MAP] = {"binary_sensor.device_a": falsy_value}

        entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Test Group",
            data=config,
            entry_id=f"test_entry_falsy_{falsy_value}",
            unique_id=f"{DOMAIN}_test_falsy_{falsy_value}",
        )

        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord = EntityAvailabilityCoordinator(hass, entry)
            coord._last_update = None
            await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.battery_level is None, (
            f"falsy map value {falsy_value!r} should produce battery_level=None"
        )


# ---------------------------------------------------------------------------
# Storage load/save — recently_offline_at persistence
# ---------------------------------------------------------------------------


async def test_load_storage_restores_recently_offline_at_within_window(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """recently_offline_at is restored when the timestamp is within the recovery window."""
    hass = mock_hass
    recent_ts = datetime.now(timezone.utc) - timedelta(minutes=2)

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": (
                    datetime.now(timezone.utc) - timedelta(minutes=5)
                ).isoformat(),
                "cooldown_start": None,
                "recently_offline_at": recent_ts.isoformat(),
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.recently_offline_at is not None
    # Should be within 1 second of the stored timestamp
    diff = abs((device.recently_offline_at - recent_ts).total_seconds())
    assert diff < 1


async def test_load_storage_discards_recently_offline_at_outside_window(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """recently_offline_at is discarded when the timestamp exceeds the recovery window."""
    hass = mock_hass
    # Timestamp is 10 minutes ago — outside the default 5-minute window
    old_ts = datetime.now(timezone.utc) - timedelta(minutes=10)

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": None,
                "cooldown_start": None,
                "recently_offline_at": old_ts.isoformat(),
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    # Should be cleared because it is outside the window
    assert device.recently_offline_at is None


async def test_load_storage_ignores_bad_recently_offline_at_string(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Invalid ISO string for recently_offline_at is silently ignored."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "offline_since": None,
                "cooldown_start": None,
                "recently_offline_at": "not-a-valid-iso-string",
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    # Should not raise
    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.recently_offline_at is None


# ---------------------------------------------------------------------------
# Storage load — indefinite suppression (until_str is None)
# ---------------------------------------------------------------------------


async def test_load_storage_restores_indefinite_suppression(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Indefinite suppression (until=None) is restored after a restart."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": None,  # indefinite — no expiry
        },
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    # The entity must appear in _suppressed with None as the value
    assert "binary_sensor.device_a" in coord._suppressed
    assert coord._suppressed["binary_sensor.device_a"] is None


async def test_load_storage_restores_indefinite_suppression_via_update(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """After loading indefinite suppression, the device shows as suppressed on next update."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": None,
        },
        "device_states": {},
    }

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._store = MagicMock()
        coord._store.async_load = AsyncMock(return_value=stored_data)

        await coord._async_load_storage()

        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.is_suppressed is True
    assert device_a.suppress_until is None


# ---------------------------------------------------------------------------
# recovery_window_minutes reads live from entry.data
# ---------------------------------------------------------------------------


async def test_recovery_window_minutes_reads_live_from_entry_data(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """recovery_window_minutes always reflects the current entry.data value."""
    from custom_components.entity_availability.const import CONF_RECOVERY_WINDOW

    hass = mock_hass
    config = dict(mock_config_data)
    config[CONF_RECOVERY_WINDOW] = 15

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="test_entry_recovery",
        unique_id=f"{DOMAIN}_test_recovery",
    )
    # Register the entry so async_update_entry can find it
    entry.add_to_hass(hass)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)

    # Value set in config
    assert coord.recovery_window_minutes == 15

    # Simulate live update to entry.data (e.g., options flow)
    new_data = dict(entry.data)
    new_data[CONF_RECOVERY_WINDOW] = 30
    hass.config_entries.async_update_entry(entry, data=new_data)

    # Property reads from entry.data directly — no stale cache
    assert coord.recovery_window_minutes == 30


async def test_recovery_window_minutes_uses_default_when_absent(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """recovery_window_minutes falls back to DEFAULT_RECOVERY_WINDOW when key absent."""
    from custom_components.entity_availability.const import DEFAULT_RECOVERY_WINDOW

    hass = mock_hass
    # config without CONF_RECOVERY_WINDOW key
    config = dict(mock_config_data)
    config.pop("recovery_window", None)

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="test_entry_recovery_default",
        unique_id=f"{DOMAIN}_test_recovery_default",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)

    assert coord.recovery_window_minutes == DEFAULT_RECOVERY_WINDOW


# ---------------------------------------------------------------------------
# Storage load/save — stale entity pruning after group edit
# ---------------------------------------------------------------------------


async def test_load_storage_skips_removed_entities(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Entities removed from config are not restored from storage."""
    hass = mock_hass

    # Storage contains device_a (in config) and device_removed (no longer in config)
    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": (
                    datetime.now(timezone.utc) - timedelta(minutes=5)
                ).isoformat(),
                "cooldown_start": None,
                "recently_offline_at": None,
            },
            "binary_sensor.device_removed": {
                "is_offline": True,
                "offline_since": (
                    datetime.now(timezone.utc) - timedelta(minutes=5)
                ).isoformat(),
                "cooldown_start": None,
                "recently_offline_at": None,
            },
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert "binary_sensor.device_a" in coord._device_states
    assert "binary_sensor.device_removed" not in coord._device_states


async def test_save_storage_skips_removed_entities(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Entities not in current config are excluded from saved storage."""
    from custom_components.entity_availability.models import DeviceState

    hass = mock_hass

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock()

    # Inject a stale entity into device_states (simulates pre-fix state)
    stale = DeviceState(entity_id="binary_sensor.device_removed")
    stale.is_offline = True
    coord._device_states["binary_sensor.device_removed"] = stale

    await coord._async_save_storage()

    saved = coord._store.async_save.call_args[0][0]
    assert "binary_sensor.device_removed" not in saved["device_states"]


async def test_load_storage_skips_suppression_for_removed_entities(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Suppression entries for entities no longer in config are not restored."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": None,
            "binary_sensor.device_removed": None,
        },
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert "binary_sensor.device_a" in coord._suppressed
    assert "binary_sensor.device_removed" not in coord._suppressed


async def test_save_storage_skips_suppression_for_removed_entities(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Suppression entries for entities not in current config are excluded from save."""
    hass = mock_hass

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock()

    coord._suppressed["binary_sensor.device_removed"] = None

    await coord._async_save_storage()

    saved = coord._store.async_save.call_args[0][0]
    assert "binary_sensor.device_removed" not in saved["suppressed"]


async def test_load_storage_naive_offline_since_gets_utc(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Naive offline_since ISO string is restored with tzinfo=UTC."""
    hass = mock_hass
    naive_ts = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(tzinfo=None)

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": naive_ts.isoformat(),
                "cooldown_start": None,
                "recently_offline_at": None,
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.offline_since is not None
    assert device.offline_since.tzinfo is not None


async def test_load_storage_naive_cooldown_start_gets_utc(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Naive cooldown_start ISO string is restored with tzinfo=UTC."""
    hass = mock_hass
    naive_ts = (datetime.now(timezone.utc) - timedelta(seconds=30)).replace(tzinfo=None)

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "offline_since": None,
                "cooldown_start": naive_ts.isoformat(),
                "recently_offline_at": None,
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.cooldown_start is not None
    assert device.cooldown_start.tzinfo is not None


# ---------------------------------------------------------------------------
# Battery detection — device_class=battery entity reads own state
# ---------------------------------------------------------------------------


async def test_battery_detection_from_own_state_device_class(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Entity with device_class=battery uses its own state as battery level."""
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a",
        "72",
        {"friendly_name": "Phone Battery", "device_class": "battery"},
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.battery_level == 72


async def test_battery_map_takes_priority_over_device_class(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Explicit battery map wins over an entity's own device_class=battery state.

    The user owns the mapping field, so a configured mapping is authoritative even
    when the monitored entity reports its own battery via device_class=battery.
    """
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a",
        "55",
        {"friendly_name": "Phone Battery", "device_class": "battery"},
    )
    hass.states.async_set("sensor.some_other_battery", "10")

    config = dict(mock_config_data)
    config[CONF_BATTERY_ENTITY_MAP] = {
        "binary_sensor.device_a": "sensor.some_other_battery"
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="test_entry_map_priority",
        unique_id=f"{DOMAIN}_test_map_priority",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.battery_level == 10


# ---------------------------------------------------------------------------
# Offline duration — cooldown_start uses state.last_changed
# ---------------------------------------------------------------------------


async def test_cooldown_start_uses_last_changed_when_earlier(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """cooldown_start is set to state.last_changed when entity was already offline before coordinator first saw it."""
    hass = mock_hass
    earlier = datetime.now(timezone.utc) - timedelta(hours=3)

    # Simulate entity that went unavailable 3 hours ago
    state = State(
        "binary_sensor.device_a",
        STATE_UNAVAILABLE,
        attributes={"friendly_name": "Device A"},
        last_changed=earlier,
        last_updated=earlier,
    )
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_UNAVAILABLE,
        {"friendly_name": "Device A"},
    )
    # Directly inject the state with backdated last_changed
    hass.states._states["binary_sensor.device_a"] = state

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.cooldown_start is not None
    assert device_a.cooldown_start == earlier


async def test_staleness_detection_tz_naive_last_changed(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Staleness detection handles tz-naive last_changed without TypeError."""
    hass = mock_hass
    config = dict(mock_config_data)
    config[CONF_STALENESS_THRESHOLD] = 10

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="test_entry_tz_naive",
        unique_id=f"{DOMAIN}_test_tz_naive",
    )

    # Inject a State with tz-naive last_changed (no tzinfo)
    old_time_naive = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        minutes=15
    )
    state = State(
        "binary_sensor.device_a",
        "on",
        {"friendly_name": "Device A"},
        last_changed=old_time_naive,
        last_updated=old_time_naive,
    )
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})
    hass.states._states["binary_sensor.device_a"] = state

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        # Should not raise TypeError even with tz-naive last_changed
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.is_degraded is True


async def test_cooldown_start_tz_naive_last_changed(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """cooldown_start is set correctly when state.last_changed is tz-naive."""
    hass = mock_hass
    naive_time = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)

    state = State(
        "binary_sensor.device_a",
        "unavailable",
        {"friendly_name": "Device A"},
        last_changed=naive_time,
        last_updated=naive_time,
    )
    hass.states.async_set("binary_sensor.device_a", "unavailable")
    hass.states._states["binary_sensor.device_a"] = state

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None
        # Should not raise TypeError
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.cooldown_start is not None


# ---------------------------------------------------------------------------
# async_config_entry_first_refresh (lines 135-148)
# ---------------------------------------------------------------------------


async def test_async_config_entry_first_refresh_calls_setup(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """async_config_entry_first_refresh loads storage and sets up state listeners."""
    hass = mock_hass
    mock_config_entry.add_to_hass(hass)

    with (
        patch.object(
            EntityAvailabilityCoordinator,
            "_async_load_storage",
            new_callable=AsyncMock,
        ) as mock_load,
        patch.object(
            EntityAvailabilityCoordinator,
            "_setup_state_listeners",
        ) as mock_listeners,
        patch(
            "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.async_config_entry_first_refresh",
            new_callable=AsyncMock,
        ),
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        await coord.async_config_entry_first_refresh()

    mock_load.assert_called_once()
    mock_listeners.assert_called_once()
    assert coord._startup_time is not None


# ---------------------------------------------------------------------------
# async_shutdown — cancels unsub_state_change and debounce (lines 154-155, 157-158)
# ---------------------------------------------------------------------------


async def test_shutdown_cancels_state_change_listener(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """async_shutdown cancels the state change listener when it exists."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    unsub_called = []

    def unsub():
        unsub_called.append(True)

    coord._unsub_state_change = unsub
    coord._dirty = False
    await coord.async_shutdown()

    assert len(unsub_called) == 1
    assert coord._unsub_state_change is None


async def test_shutdown_cancels_debounce(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """async_shutdown cancels the pending group-wide refresh timer."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    debounce_called = []

    def debounce_cancel():
        debounce_called.append(True)

    coord._refresh_timer = debounce_cancel
    coord._dirty = False
    await coord.async_shutdown()

    assert len(debounce_called) == 1
    assert coord._refresh_timer is None


# ---------------------------------------------------------------------------
# _async_load_storage — timed suppression restore (lines 187-198)
# ---------------------------------------------------------------------------


async def test_load_storage_restores_naive_recently_offline_at(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Naive (no tzinfo) recently_offline_at within recovery window is restored."""
    hass = mock_hass
    # Naive isoformat — within default 5-minute window
    naive_ts = (datetime.now(timezone.utc) - timedelta(minutes=2)).replace(tzinfo=None)

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": None,
                "cooldown_start": None,
                "recently_offline_at": naive_ts.isoformat(),
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.recently_offline_at is not None
    assert device.recently_offline_at.tzinfo is not None


async def test_load_storage_restores_future_timed_suppression(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Timed suppression with a future expiry is restored from storage."""
    hass = mock_hass
    future_ts = datetime.now(timezone.utc) + timedelta(hours=2)

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": future_ts.isoformat(),
        },
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert "binary_sensor.device_a" in coord._suppressed
    restored = coord._suppressed["binary_sensor.device_a"]
    assert restored is not None
    # Stored value should be close to future_ts
    diff = abs((restored - future_ts).total_seconds())
    assert diff < 1


async def test_load_storage_expired_timed_suppression_ends_on_first_tick(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Timed suppression that expired while HA was down ends on the first tick
    (restored so the expiry branch books its span), not left active."""
    hass = mock_hass
    past_ts = datetime.now(timezone.utc) - timedelta(hours=1)

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": past_ts.isoformat(),
        },
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()
    coord._last_update = None
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    await coord._async_update_data()

    assert "binary_sensor.device_a" not in coord._suppressed
    assert not coord.device_states["binary_sensor.device_a"].is_suppressed


async def test_load_storage_restores_naive_timed_suppression(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Naive (no tzinfo) suppress_until ISO string is treated as UTC and restored."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": "2099-01-01T12:00:00",  # naive — far future
        },
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert "binary_sensor.device_a" in coord._suppressed
    restored = coord._suppressed["binary_sensor.device_a"]
    assert restored is not None
    assert restored.tzinfo is not None


async def test_load_storage_ignores_invalid_suppression_timestamp(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Invalid ISO string for timed suppression is silently ignored."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": "not-a-valid-iso",
        },
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    # Should not raise
    await coord._async_load_storage()
    assert "binary_sensor.device_a" not in coord._suppressed


# ---------------------------------------------------------------------------
# _async_load_storage — invalid offline_since / cooldown_start (lines 209-210, 217-218)
# ---------------------------------------------------------------------------


async def test_load_storage_handles_invalid_offline_since(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Invalid offline_since ISO string defaults to None without raising."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": "not-a-date",
                "cooldown_start": None,
                "recently_offline_at": None,
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.offline_since is None


async def test_load_storage_handles_invalid_cooldown_start(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Invalid cooldown_start ISO string defaults to None without raising."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "offline_since": None,
                "cooldown_start": "bad-date",
                "recently_offline_at": None,
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.cooldown_start is None


# ---------------------------------------------------------------------------
# _async_save_storage — saves offline devices (lines 244-245)
# ---------------------------------------------------------------------------


async def test_save_storage_includes_offline_device(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Offline devices are included in saved device_states."""
    from custom_components.entity_availability.models import DeviceState

    hass = mock_hass
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock()

    offline_since = datetime.now(timezone.utc) - timedelta(minutes=10)
    device = DeviceState(entity_id="binary_sensor.device_a")
    device.is_offline = True
    device.offline_since = offline_since
    coord._device_states["binary_sensor.device_a"] = device

    await coord._async_save_storage()

    saved = coord._store.async_save.call_args[0][0]
    assert "binary_sensor.device_a" in saved["device_states"]
    assert saved["device_states"]["binary_sensor.device_a"]["is_offline"] is True


async def test_save_storage_encodes_availability_via_executor(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """The availability dict is built in the executor (off the event loop).

    Guards Bug 2's fix: the expensive isoformat/dict build must NOT run on the
    loop. We assert _async_save_storage hands AvailabilityStorage.encode_snapshot
    to async_add_executor_job, and that the resulting persisted `availability`
    matches a direct to_dict for the same instant (off-load produces identical
    output).
    """
    from unittest.mock import patch

    hass = mock_hass
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock()

    # Seed some availability buckets for a monitored entity.
    now = datetime.now(timezone.utc)
    eid = coord._entities[0]
    coord._availability_storage.record_online(eid, 300.0, now - timedelta(minutes=10))
    coord._availability_storage.record_online(eid, 150.0, now)

    with patch.object(
        hass, "async_add_executor_job", wraps=hass.async_add_executor_job
    ) as spy:
        await coord._async_save_storage()

    # encode_snapshot was dispatched to the executor (not run on the loop).
    assert any(
        call.args and getattr(call.args[0], "__name__", "") == "encode_snapshot"
        for call in spy.call_args_list
    ), "encode_snapshot must be offloaded via async_add_executor_job"

    # Off-load output equals a direct same-instant to_dict (identical serialization).
    saved = coord._store.async_save.call_args[0][0]
    assert eid in saved["availability"]["entities"]
    assert all(
        v is None or isinstance(v, (int, float))
        for v in saved["availability"]["entities"][eid]
    )


async def test_save_storage_captures_all_fields_pre_await(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """suppressed is captured BEFORE the executor await — a mid-encode change is excluded.

    The encode runs via an await (executor hop). This injects a suppress mutation
    DURING that await and asserts the persisted `suppressed` reflects the PRE-await
    state, not the mid-encode change — proving the single-instant capture and
    guarding the skew fix against a refactor that reads self._suppressed post-await.
    """
    hass = mock_hass
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock()

    now = datetime.now(timezone.utc)
    eid = coord._entities[0]
    coord._availability_storage.record_online(eid, 300.0, now)
    pre_until = now + timedelta(hours=1)
    coord._suppressed[eid] = pre_until  # state at save time

    # During the executor hop, CHANGE the suppress `until` of an ALREADY-MONITORED
    # entity (eid). If _suppressed were read after the await, the save would persist
    # this later value. A new unmonitored key would be filtered by `entity_id in
    # self._entities` regardless of timing (so it proves nothing) — mutating a
    # monitored entity's value is what actually exercises the pre-vs-post-await read.
    mid_until = now + timedelta(hours=9)
    real_exec = hass.async_add_executor_job

    async def _exec_then_mutate(func, *args):
        coord._suppressed[eid] = mid_until
        return await real_exec(func, *args)

    with patch.object(hass, "async_add_executor_job", side_effect=_exec_then_mutate):
        await coord._async_save_storage()

    saved = coord._store.async_save.call_args[0][0]
    # The persisted `until` must be the PRE-await value, not the mid-encode mutation
    # — proving suppressed was captured before the executor hop (single-instant save).
    assert saved["suppressed"][eid] == pre_until.isoformat()
    assert saved["suppressed"][eid] != mid_until.isoformat()
    assert eid in saved["availability"]["entities"]


async def test_save_storage_includes_cooldown_device(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Devices with active cooldown_start are included in saved device_states."""
    from custom_components.entity_availability.models import DeviceState

    hass = mock_hass
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock()

    cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=30)
    device = DeviceState(entity_id="binary_sensor.device_a")
    device.is_offline = False
    device.cooldown_start = cooldown_start
    coord._device_states["binary_sensor.device_a"] = device

    await coord._async_save_storage()

    saved = coord._store.async_save.call_args[0][0]
    assert "binary_sensor.device_a" in saved["device_states"]


# ---------------------------------------------------------------------------
# _setup_state_listeners — re-registration cancels previous (lines 279-287)
# ---------------------------------------------------------------------------


def test_setup_state_listeners_cancels_existing(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_setup_state_listeners cancels an existing listener before re-registering."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    cancel_calls = []

    def existing_unsub():
        cancel_calls.append(True)

    coord._unsub_state_change = existing_unsub

    with patch(
        "custom_components.entity_availability.coordinator.async_track_state_change_event",
        return_value=lambda: None,
    ):
        coord._setup_state_listeners()

    # The previous listener should have been cancelled
    assert len(cancel_calls) == 1


def test_setup_state_listeners_tracks_battery_and_signal_sensors(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Mapped battery + signal sensors are added to the tracked entity list."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_data)
    data[CONF_BATTERY_ENTITY_MAP] = {"binary_sensor.device_a": "sensor.device_a_batt"}
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.device_a_rssi"}
    }
    entry = MockConfigEntry(
        version=1, domain=DOMAIN, title="Test Group", data=data, entry_id="e_track"
    )
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)

    tracked_arg = []
    with patch(
        "custom_components.entity_availability.coordinator.async_track_state_change_event",
        side_effect=lambda hass, tracked, cb: (
            tracked_arg.extend(tracked) or (lambda: None)
        ),
    ):
        coord._setup_state_listeners()

    assert "sensor.device_a_batt" in tracked_arg
    assert "sensor.device_a_rssi" in tracked_arg


# ---------------------------------------------------------------------------
# _handle_state_change debounced_refresh callback
# ---------------------------------------------------------------------------


async def test_debounced_refresh_callback_creates_task(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """The debounced refresh callback clears the timer and schedules a refresh."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    # Capture the debounced callback
    captured_callbacks = []

    def fake_call_later(h, delay, callback):
        captured_callbacks.append(callback)
        return lambda: None

    with patch(
        "custom_components.entity_availability.coordinator.async_call_later",
        side_effect=fake_call_later,
    ):
        coord._handle_state_change(MagicMock())

    assert len(captured_callbacks) == 1

    # Now invoke the callback: timer cleared and a coalesced refresh task created
    with patch.object(
        hass, "async_create_task", side_effect=lambda coro: coro.close()
    ) as mock_task:
        captured_callbacks[0](None)  # simulate the timer firing

    assert coord._refresh_timer is None
    mock_task.assert_called_once()


# ---------------------------------------------------------------------------
# battery_threshold == 0 — battery lookup skipped entirely
# ---------------------------------------------------------------------------


async def test_battery_not_populated_when_threshold_zero(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """When battery_threshold=0, _get_battery_level is never called and battery_level stays None."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})
    # Z-Wave style auto-discovered battery
    hass.states.async_set("sensor.device_a_battery", "42")

    config = dict(mock_config_data)
    config[CONF_BATTERY_THRESHOLD] = 0
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="bat_threshold_zero_entry",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        with patch.object(
            coord, "_get_battery_level", wraps=coord._get_battery_level
        ) as mock_get:
            await coord._async_update_data()

    assert mock_get.call_count == 0
    assert coord.device_states["binary_sensor.device_a"].battery_level is None


# _get_battery_level — battery map entity present with valid state (lines 509-520)
# ---------------------------------------------------------------------------


async def test_battery_via_map_valid_state(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Battery level is read from the mapped entity when its state is valid."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})
    hass.states.async_set("sensor.custom_battery", "55")

    from custom_components.entity_availability.const import CONF_BATTERY_ENTITY_MAP

    config = dict(mock_config_data)
    config[CONF_BATTERY_ENTITY_MAP] = {
        "binary_sensor.device_a": "sensor.custom_battery"
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="bat_map_valid_entry",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()

    assert coord.device_states["binary_sensor.device_a"].battery_level == 55


async def test_battery_via_map_entity_unavailable_returns_none(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Battery level returns None when mapped entity is unavailable."""
    from homeassistant.const import STATE_UNAVAILABLE

    from custom_components.entity_availability.const import CONF_BATTERY_ENTITY_MAP

    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})
    hass.states.async_set("sensor.custom_battery", STATE_UNAVAILABLE)

    config = dict(mock_config_data)
    config[CONF_BATTERY_ENTITY_MAP] = {
        "binary_sensor.device_a": "sensor.custom_battery"
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="bat_map_unavail_entry",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()

    assert coord.device_states["binary_sensor.device_a"].battery_level is None


# ---------------------------------------------------------------------------
# _get_battery_level — binary_sensor battery map (on=low, off=ok)
# ---------------------------------------------------------------------------


async def test_battery_via_binary_sensor_map_on_is_low(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Mapped binary_sensor in 'on' state → battery_level=0 (low)."""
    from custom_components.entity_availability.const import CONF_BATTERY_ENTITY_MAP

    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})
    hass.states.async_set("binary_sensor.device_a_battery_low", "on", {})

    config = dict(mock_config_data)
    config[CONF_BATTERY_ENTITY_MAP] = {
        "binary_sensor.device_a": "binary_sensor.device_a_battery_low"
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="bat_bs_on_entry",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()

    assert coord.device_states["binary_sensor.device_a"].battery_level == 0
    assert coord.device_states["binary_sensor.device_a"].is_low_battery is True


async def test_battery_via_binary_sensor_map_off_is_ok(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Mapped binary_sensor in 'off' state → battery_level=100 (normal), not low."""
    from custom_components.entity_availability.const import CONF_BATTERY_ENTITY_MAP

    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})
    hass.states.async_set("binary_sensor.device_a_battery_low", "off", {})

    config = dict(mock_config_data)
    config[CONF_BATTERY_ENTITY_MAP] = {
        "binary_sensor.device_a": "binary_sensor.device_a_battery_low"
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="bat_bs_off_entry",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()

    assert coord.device_states["binary_sensor.device_a"].battery_level == 100
    assert coord.device_states["binary_sensor.device_a"].is_low_battery is False


# ---------------------------------------------------------------------------
# _get_battery_level — guessed battery entity (line 586)
# ---------------------------------------------------------------------------


async def test_battery_via_guessed_entity(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Battery level falls back to sensor.<entity_name>_battery when no map/attr."""
    hass = mock_hass
    # Entity with no battery attribute and no map
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})
    # Guessed entity: sensor.device_a_battery
    hass.states.async_set("sensor.device_a_battery", "72")

    # Ensure no battery_entity_map is set (empty dict is the default in conftest)
    # and no battery attribute on the entity itself
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    assert coord.device_states["binary_sensor.device_a"].battery_level == 72


# ---------------------------------------------------------------------------
# _get_battery_from_device_registry — returns None when no match (line 600)
# ---------------------------------------------------------------------------


async def test_battery_from_device_registry_no_battery_entity(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_get_battery_from_device_registry returns None when device has no battery entity."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})

    mock_ent_entry = MagicMock()
    mock_ent_entry.device_id = "device_no_bat"

    # Device has one non-battery entity
    mock_non_bat_entry = MagicMock()
    mock_non_bat_entry.entity_id = "sensor.device_a_temperature"
    mock_non_bat_entry.original_device_class = "temperature"
    mock_non_bat_entry.device_class = "temperature"

    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
        patch(
            "custom_components.entity_availability.coordinator.er.async_entries_for_device"
        ) as mock_entries,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = mock_ent_entry
        mock_er.return_value = mock_ent_reg
        mock_entries.return_value = [mock_non_bat_entry]

        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        result = coord._get_battery_from_device_registry("binary_sensor.device_a")

    assert result is None


# ---------------------------------------------------------------------------
# _get_battery_from_device_registry — skips self (line 586)
# ---------------------------------------------------------------------------


async def test_battery_from_device_registry_skips_self_entity(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_get_battery_from_device_registry skips the entity itself when iterating."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on", {"friendly_name": "Device A"})
    hass.states.async_set("sensor.device_a_bat_level", "65")

    mock_ent_entry = MagicMock()
    mock_ent_entry.device_id = "device_with_self"

    # The entity registry returns the monitored entity itself first, then a battery entity
    mock_self_entry = MagicMock()
    mock_self_entry.entity_id = (
        "binary_sensor.device_a"  # same entity — should be skipped
    )
    mock_self_entry.original_device_class = None
    mock_self_entry.device_class = None

    mock_bat_entry = MagicMock()
    mock_bat_entry.entity_id = "sensor.device_a_bat_level"
    mock_bat_entry.original_device_class = "battery"
    mock_bat_entry.device_class = "battery"

    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
        patch(
            "custom_components.entity_availability.coordinator.er.async_entries_for_device"
        ) as mock_entries,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = mock_ent_entry
        mock_er.return_value = mock_ent_reg
        # Returns both: the entity itself (should be skipped) and a battery entity
        mock_entries.return_value = [mock_self_entry, mock_bat_entry]

        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        result = coord._get_battery_from_device_registry("binary_sensor.device_a")

    # Despite the self-entry being in the list, the battery is still found
    assert result == 65


# ---------------------------------------------------------------------------
# Branch coverage: unsuppress_entity when entity NOT in _device_states (line 130)
# ---------------------------------------------------------------------------


async def test_unsuppress_entity_not_in_device_states(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """unsuppress_entity is a no-op when entity has no device_state entry."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    # Inject a suppression entry with no matching device_state
    coord._suppressed["binary_sensor.phantom"] = None
    # Should not raise, should just pop from _suppressed
    coord.unsuppress_entity("binary_sensor.phantom")
    assert "binary_sensor.phantom" not in coord._suppressed


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage returns None (line 170)
# ---------------------------------------------------------------------------


async def test_load_storage_returns_none(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_async_load_storage is a no-op when store returns None."""
    hass = mock_hass

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)

    await coord._async_load_storage()

    # Nothing should have been populated
    assert coord._suppressed == {}


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage suppress entry with None until (line 178)
# ---------------------------------------------------------------------------


async def test_load_storage_restores_indefinite_suppression_branch(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Indefinite suppression (until=None) is restored from storage."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": None,
        },
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert "binary_sensor.device_a" in coord._suppressed
    assert coord._suppressed["binary_sensor.device_a"] is None


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage device_state entity not in _entities (line 223/248)
# ---------------------------------------------------------------------------


async def test_load_storage_ignores_device_state_for_unknown_entity(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """device_states entries for entities not in _entities are ignored."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.not_monitored": {"is_offline": True},
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert "binary_sensor.not_monitored" not in coord._device_states


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage tz-aware offline_since (line 182/212)
# ---------------------------------------------------------------------------


async def test_load_storage_device_state_tz_aware_offline_since(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """offline_since with tzinfo is not double-localised."""
    hass = mock_hass

    ts = datetime.now(timezone.utc) - timedelta(hours=1)

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": ts.isoformat(),
            },
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states.get("binary_sensor.device_a")
    assert device is not None
    assert device.offline_since is not None
    assert device.offline_since.tzinfo is not None


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage tz-aware cooldown_start (line 204/222)
# ---------------------------------------------------------------------------


async def test_load_storage_device_state_tz_aware_cooldown_start(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """cooldown_start with tzinfo is not double-localised."""
    hass = mock_hass

    ts = datetime.now(timezone.utc) - timedelta(minutes=5)

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "cooldown_start": ts.isoformat(),
            },
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states.get("binary_sensor.device_a")
    assert device is not None
    assert device.cooldown_start is not None
    assert device.cooldown_start.tzinfo is not None


# ---------------------------------------------------------------------------
# Branch coverage: _async_save_storage skips entity not in _entities (line 257)
# ---------------------------------------------------------------------------


async def test_save_storage_skips_entity_not_in_entities(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_async_save_storage skips device_states entries not in _entities."""
    hass = mock_hass

    from custom_components.entity_availability.models import DeviceState

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_save = AsyncMock()

    # Inject a device_state for an entity NOT in _entities
    phantom = DeviceState(entity_id="binary_sensor.phantom")
    phantom.is_offline = True
    coord._device_states["binary_sensor.phantom"] = phantom

    await coord._async_save_storage()

    saved = coord._store.async_save.call_args[0][0]
    assert "binary_sensor.phantom" not in saved.get("device_states", {})


# ---------------------------------------------------------------------------
# Branch coverage: _setup_state_listeners when _unsub_state_change is None (line 296)
# ---------------------------------------------------------------------------


def test_setup_state_listeners_no_existing_unsub(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_setup_state_listeners with no prior listener does not call None."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    assert coord._unsub_state_change is None

    with patch(
        "custom_components.entity_availability.coordinator.async_track_state_change_event",
        return_value=lambda: None,
    ):
        # Should not raise
        coord._setup_state_listeners()

    assert coord._unsub_state_change is not None


# ---------------------------------------------------------------------------
# Branch coverage: _async_update_data below save threshold (line 479)
# ---------------------------------------------------------------------------


async def test_update_within_interval_does_not_save(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Storage is NOT saved when the last save was within SAVE_MIN_INTERVAL."""
    hass = mock_hass

    save_calls = []

    async def counting_save():
        save_calls.append(True)

    with patch.object(
        EntityAvailabilityCoordinator,
        "_async_save_storage",
        side_effect=counting_save,
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        # Pretend we saved just now -> the gate must not fire on this tick.
        coord._last_save = datetime.now(timezone.utc)
        await coord._async_update_data()

    assert len(save_calls) == 0


# ---------------------------------------------------------------------------
# Branch coverage: cooldown elapsed + startup grace period still active (line 450)
# ---------------------------------------------------------------------------


async def test_cooldown_elapsed_but_grace_period_active(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Cooldown elapsed but startup grace blocks the offline transition."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        # Still within startup grace
        coord._startup_time = datetime.now(timezone.utc)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        # Backdate cooldown_start past cooldown threshold
        backdate = datetime.now(timezone.utc) - timedelta(seconds=DEFAULT_COOLDOWN + 10)
        device_a.cooldown_start = backdate

        await coord._async_update_data()

    # Grace active — should NOT have gone offline
    assert device_a.is_offline is False


# ---------------------------------------------------------------------------
# Branch coverage: _get_battery_from_device_registry — battery state unavailable (line 626->619)
# ---------------------------------------------------------------------------


async def test_battery_from_device_registry_unavailable_state(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Registry battery entity found but state is unavailable — loop continues, returns None."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on")
    hass.states.async_set("sensor.device_a_bat", STATE_UNAVAILABLE)

    mock_ent_entry = MagicMock()
    mock_ent_entry.device_id = "dev_1"

    mock_bat_entry = MagicMock()
    mock_bat_entry.entity_id = "sensor.device_a_bat"
    mock_bat_entry.original_device_class = "battery"
    mock_bat_entry.device_class = "battery"

    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
        patch(
            "custom_components.entity_availability.coordinator.er.async_entries_for_device"
        ) as mock_entries,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = mock_ent_entry
        mock_er.return_value = mock_ent_reg
        mock_entries.return_value = [mock_bat_entry]

        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        result = coord._get_battery_from_device_registry("binary_sensor.device_a")

    assert result is None


# ---------------------------------------------------------------------------
# Branch coverage: _get_battery_from_device_registry — battery state parse returns None (line 632)
# ---------------------------------------------------------------------------


async def test_battery_from_device_registry_parse_returns_none(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Registry battery entity found but state is unparseable — returns None."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on")
    hass.states.async_set("sensor.device_a_bat", "not_a_number")

    mock_ent_entry = MagicMock()
    mock_ent_entry.device_id = "dev_1"

    mock_bat_entry = MagicMock()
    mock_bat_entry.entity_id = "sensor.device_a_bat"
    mock_bat_entry.original_device_class = "battery"
    mock_bat_entry.device_class = "battery"

    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
        patch(
            "custom_components.entity_availability.coordinator.er.async_entries_for_device"
        ) as mock_entries,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = mock_ent_entry
        mock_er.return_value = mock_ent_reg
        mock_entries.return_value = [mock_bat_entry]

        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        result = coord._get_battery_from_device_registry("binary_sensor.device_a")

    assert result is None


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage — suppressed entry with timed until (178->182)
# already covered by test_load_storage_restores_future_timed_suppression above,
# but 178->182 specifically means until_str IS non-None → enter the else branch.
# This test ensures a naive (no tz) future timestamp hits line 192 (tz replace).
# The existing test_load_storage_restores_naive_timed_suppression covers 192 already
# but let's add a tz-aware path to cover 182->204 (tzinfo not None → skip replace).
# ---------------------------------------------------------------------------


async def test_load_storage_suppressed_timed_tz_aware(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Timed suppression with tz-aware timestamp — tzinfo branch (line 192) skipped.

    Covers: 178->182 (non-None until_str → parse) and 182->204 (tzinfo present → no replace).
    """
    hass = mock_hass
    future_ts = datetime.now(timezone.utc) + timedelta(hours=3)

    stored_data = {
        "availability": {},
        "suppressed": {
            "binary_sensor.device_a": future_ts.isoformat(),  # tz-aware ISO string
        },
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert "binary_sensor.device_a" in coord._suppressed
    assert coord._suppressed["binary_sensor.device_a"] is not None


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage — stored dict has no device_states key (204->exit)
# ---------------------------------------------------------------------------


async def test_load_storage_no_device_states_key(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Stored data without device_states key — branch at 204 exits without iterating.

    Covers: 204->exit (no device_states key → if block skipped entirely).
    """
    hass = mock_hass

    stored_data = {
        "availability": {},
        "suppressed": {},
        # no "device_states" key
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert coord._device_states == {}


# ---------------------------------------------------------------------------
# Branch coverage: _async_save_storage all entities in _entities (257->254)
# The continue branch fires when entity NOT in _entities.
# The non-continue branch (257->254 means loop continues to next entity after condition)
# is when ALL entities are in _entities — the continue never fires but loop body runs.
# ---------------------------------------------------------------------------


async def test_save_storage_all_entities_saved(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """All device_states entities are in _entities — no continue skip, all saved.

    Covers: 257->254 (loop continues after full body executes, no skip).
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_save = AsyncMock()
    coord._last_update = None

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        await coord._async_update_data()

    # Real save — all _device_states entities are in _entities, none skipped
    await EntityAvailabilityCoordinator._async_save_storage(coord)

    # Verify save was called with device_states data
    coord._store.async_save.assert_called_once()
    saved = coord._store.async_save.call_args[0][0]
    assert "device_states" in saved


# ---------------------------------------------------------------------------
# Branch coverage: _async_update_data save threshold reached (479->483)
# Normal save path — counter reaches threshold and save succeeds.
# ---------------------------------------------------------------------------


async def test_update_data_save_triggered_past_interval(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Storage save triggered when the last save was longer ago than SAVE_MIN_INTERVAL."""
    hass = mock_hass

    save_calls = []

    async def real_counting_save(self_inner=None):
        save_calls.append(True)

    with patch.object(
        EntityAvailabilityCoordinator,
        "_async_save_storage",
        side_effect=real_counting_save,
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        # Last save is older than the interval -> this tick must save.
        coord._last_save = datetime.now(timezone.utc) - timedelta(
            seconds=SAVE_MIN_INTERVAL + 1
        )
        await coord._async_update_data()

    assert len(save_calls) == 1


# ---------------------------------------------------------------------------
# Branch coverage: _get_battery_level guessed entity — state absent (584->598)
# ---------------------------------------------------------------------------


async def test_battery_guessed_entity_state_absent(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Guessed sensor.<slug>_battery has no state — returns None (line 598).

    Covers: 584->598 (guessed entity not in hass.states → bat_state is None → skip return).
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", "on")
    # No sensor.device_a_battery state set

    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = None  # no registry entry
        mock_er.return_value = mock_ent_reg

        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    # No battery found — should be None
    assert coord.device_states["binary_sensor.device_a"].battery_level is None


# ---------------------------------------------------------------------------
# Branch coverage: cooldown elapsed in grace — in_grace True (450->492)
# Already covered by test_cooldown_elapsed_but_grace_period_active above.
# Adding explicit assertion on recently_offline_at to confirm in_grace branch.
# ---------------------------------------------------------------------------


async def test_cooldown_elapsed_grace_does_not_set_recently_offline(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Grace period active when cooldown elapses — in_grace branch taken, no offline mark.

    Covers: 450->492 confirming the elif in_grace branch sets no recently_offline_at.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = datetime.now(timezone.utc)  # still in grace
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        backdate = datetime.now(timezone.utc) - timedelta(seconds=DEFAULT_COOLDOWN + 10)
        device_a.cooldown_start = backdate

        await coord._async_update_data()

    assert device_a.is_offline is False
    assert device_a.recently_offline_at is None


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage — no 'availability' key (178->182)
# ---------------------------------------------------------------------------


async def test_load_storage_no_availability_key(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Stored data with no 'availability' key — availability block skipped (178->182)."""
    hass = mock_hass

    stored_data = {
        # no 'availability' key
        "suppressed": {},
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    # No crash, availability storage not overwritten
    assert coord._suppressed == {}


# ---------------------------------------------------------------------------
# Branch coverage: _async_load_storage — no 'suppressed' key (182->204)
# ---------------------------------------------------------------------------


async def test_load_storage_no_suppressed_key(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Stored data with no 'suppressed' key — suppressed block skipped (182->204)."""
    hass = mock_hass

    stored_data = {
        "availability": {},
        # no 'suppressed' key
        "device_states": {},
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    assert coord._suppressed == {}


# ---------------------------------------------------------------------------
# Branch coverage: cooldown elapsed, device already offline, not in grace (450->492)
# elif in_grace: → False path (device IS offline, no grace, no state change)
# ---------------------------------------------------------------------------


async def test_cooldown_elapsed_device_already_offline_no_transition(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Cooldown elapsed, device already offline, not in grace — elif in_grace False (450->492)."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None

        # First update: sets cooldown_start
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]

        # Force offline via expired cooldown
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(
            seconds=DEFAULT_COOLDOWN + 10
        )
        await coord._async_update_data()
        assert device_a.is_offline is True

        # Second offline update: cooldown_start set again (device still bad state)
        # In this update device.is_offline=True so 'not device.is_offline' is False
        # and in_grace is also False → elif in_grace is False → 450->492 path taken
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(
            seconds=DEFAULT_COOLDOWN + 10
        )
        await coord._async_update_data()

    assert device_a.is_offline is True


# ---------------------------------------------------------------------------
# Branch coverage: _async_update_data save triggered (479->483) — already offline path
# (479->483 means threshold reached and save is called — already tested, but let's confirm
# the specific normal success path without the side_effect override)
# ---------------------------------------------------------------------------


async def test_update_data_save_triggered_first_tick_seed(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """First dirty tick saves immediately (seeds _last_save) — success path."""
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ) as mock_save:
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        # _last_save starts None -> first tick must save.
        assert coord._last_save is None
        await coord._async_update_data()

    mock_save.assert_called()


# ---------------------------------------------------------------------------
# Branch coverage: recovery with no offline_since (479->483 False path)
# ---------------------------------------------------------------------------


async def test_device_recovery_with_no_offline_since(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Device recovers but offline_since is None — downtime_seconds not updated (479->483).

    Covers: 479->483 (if device.offline_since: → False).
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        # Force offline without offline_since
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(
            seconds=DEFAULT_COOLDOWN + 10
        )
        await coord._async_update_data()
        assert device_a.is_offline is True

        # Clear offline_since before recovery
        device_a.offline_since = None

        # Bring online
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()

    assert device_a.is_offline is False
    assert (
        device_a.last_downtime_seconds is None
    )  # not updated when offline_since was None


async def test_bus_events_fired_on_transitions(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """entity_availability_offline / _recovered fire on transitions."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    events: list = []
    hass.bus.async_listen("entity_availability_offline", lambda e: events.append(e))
    hass.bus.async_listen("entity_availability_recovered", lambda e: events.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()
        assert device_a.is_offline is True
        assert device_a.offline_event_count == 1

        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()
        await hass.async_block_till_done()

    types = [e.event_type for e in events]
    assert "entity_availability_offline" in types
    assert "entity_availability_recovered" in types
    offline_evt = next(
        e for e in events if e.event_type == "entity_availability_offline"
    )
    assert offline_evt.data["entity_id"] == "binary_sensor.device_a"
    assert offline_evt.data["group"] == "Test Group"
    assert offline_evt.data["offline_count"] == 1
    assert "binary_sensor.device_a" in offline_evt.data["offline_entities"]
    recovered_evt = next(
        e for e in events if e.event_type == "entity_availability_recovered"
    )
    assert recovered_evt.data["downtime_seconds"] is not None
    assert recovered_evt.data["offline_count"] == 0
    assert recovered_evt.data["offline_entities"] == []


async def test_bus_events_multi_entity_offline_count(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """offline_count and offline_entities reflect all offline devices at fire time."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    hass.states.async_set("binary_sensor.device_b", STATE_UNAVAILABLE)

    offline_events: list = []
    recovered_events: list = []
    hass.bus.async_listen(
        "entity_availability_offline", lambda e: offline_events.append(e)
    )
    hass.bus.async_listen(
        "entity_availability_recovered", lambda e: recovered_events.append(e)
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        device_b = coord.device_states["binary_sensor.device_b"]

        # Force both cooldowns to elapsed so both go offline on the same update
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        device_b.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert device_a.is_offline is True
        assert device_b.is_offline is True
        assert len(offline_events) == 2

        # Both offline events fired in entity insertion order (device_a first)
        # Both entities fired an offline event. Event FIRING order is not a
        # contract — consumers key on the entity_id in each payload, not on
        # position — so assert the SET of entities, order-agnostic. (Asserting
        # offline_events[0]==device_a was order-dependent and flaked under
        # randomized test ordering.)
        fired_ids = {e.data["entity_id"] for e in offline_events}
        assert fired_ids == {"binary_sensor.device_a", "binary_sensor.device_b"}
        first_evt = offline_events[0]
        second_evt = offline_events[1]

        # Counts are stamped after the full sweep, so every event in one sweep
        # reflects the FINAL offline set (both devices) rather than whichever
        # partial mid-loop state existed when that transition was appended.
        # Compare as a set — the entity-list order is device_states insertion
        # order, not a contract, and flaked under randomized test ordering.
        both = {"binary_sensor.device_a", "binary_sensor.device_b"}
        assert first_evt.data["offline_count"] == 2
        assert set(first_evt.data["offline_entities"]) == both
        assert isinstance(first_evt.data["offline_entities"], list)

        assert second_evt.data["offline_count"] == 2
        assert set(second_evt.data["offline_entities"]) == both
        assert isinstance(second_evt.data["offline_entities"], list)

        # Recover device_a only
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert len(recovered_events) == 1
        rec_evt = recovered_events[0]
        assert rec_evt.data["entity_id"] == "binary_sensor.device_a"
        # device_a recovered; device_b still offline
        assert rec_evt.data["offline_count"] == 1
        assert rec_evt.data["offline_entities"] == ["binary_sensor.device_b"]
        assert isinstance(rec_evt.data["offline_entities"], list)


async def test_bus_events_multi_entity_recovery_final_count(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """>1 same-category recovery in one sweep: every event carries final count.

    This is the flapping direction the bug reporter hit — entities cycling
    unavailable/unknown recover in bursts. Both EVENT_RECOVERED payloads in a
    single sweep must reflect the FINAL (post-sweep) offline set (empty), not
    the partial mid-loop value each recovery observed as it was appended.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    hass.states.async_set("binary_sensor.device_b", STATE_UNAVAILABLE)

    recovered_events: list = []
    hass.bus.async_listen(
        "entity_availability_recovered", lambda e: recovered_events.append(e)
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        device_b = coord.device_states["binary_sensor.device_b"]

        # Both offline in one sweep
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        device_b.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert device_a.is_offline is True
        assert device_b.is_offline is True

        # Recover BOTH in the SAME sweep
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        hass.states.async_set("binary_sensor.device_b", STATE_ON)
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert device_a.is_offline is False
        assert device_b.is_offline is False
        assert len(recovered_events) == 2

        # Both device_a and device_b recovered — assert the SET, not the order.
        # Firing order within a single sweep is not contractually guaranteed
        # (it follows dict iteration, which can differ across environments), and
        # this test's real guard is the FINAL-count check below, not ordering.
        first_evt, second_evt = recovered_events
        assert {first_evt.data["entity_id"], second_evt.data["entity_id"]} == {
            "binary_sensor.device_a",
            "binary_sensor.device_b",
        }

        # Both events see the FINAL offline set: empty. If the count were stamped
        # mid-loop, device_a's recovery event would report offline_count == 1
        # (device_b not yet recovered) — that is the bug this guards against.
        for evt in (first_evt, second_evt):
            assert evt.data["offline_count"] == 0
            assert evt.data["offline_entities"] == []
            assert isinstance(evt.data["offline_entities"], list)


async def test_bus_events_multi_entity_battery_ok_final_count(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """>1 battery recovering in one sweep: every battery_ok event has final count."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    hass.states.async_set("binary_sensor.device_b", STATE_ON)

    ok_events: list = []
    hass.bus.async_listen(
        "entity_availability_battery_ok", lambda e: ok_events.append(e)
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        device_b = coord.device_states["binary_sensor.device_b"]

        # Both low battery in one sweep
        device_a.battery_level = 10
        device_b.battery_level = 12
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert device_a.is_low_battery is True
        assert device_b.is_low_battery is True

        # Recover BOTH batteries in the SAME sweep
        device_a.battery_level = 90
        device_b.battery_level = 95
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert device_a.is_low_battery is False
        assert device_b.is_low_battery is False
        assert len(ok_events) == 2

        # Both events reflect the FINAL low-battery set (empty), not mid-loop.
        for evt in ok_events:
            assert evt.data["low_battery_count"] == 0
            assert evt.data["low_battery_entities"] == []
            assert isinstance(evt.data["low_battery_entities"], list)


async def test_bus_events_suppressed_entity_excluded(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Suppressed entities are excluded from offline_count and offline_entities."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    hass.states.async_set("binary_sensor.device_b", STATE_UNAVAILABLE)

    offline_events: list = []
    hass.bus.async_listen(
        "entity_availability_offline", lambda e: offline_events.append(e)
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        device_b = coord.device_states["binary_sensor.device_b"]

        # Force device_a offline first
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert device_a.is_offline is True
        # Now suppress device_a
        coord.suppress_entity("binary_sensor.device_a")
        assert device_a.is_suppressed is True

        # Force device_b offline — fires event while device_a is suppressed
        device_b.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert device_b.is_offline is True

        # Last offline event is for device_b
        last_evt = offline_events[-1]
        assert last_evt.data["entity_id"] == "binary_sensor.device_b"
        # Suppressed device_a must not appear
        assert last_evt.data["offline_count"] == 1
        assert last_evt.data["offline_entities"] == ["binary_sensor.device_b"]


async def test_bus_events_low_battery_transition(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """entity_availability_low_battery fires when battery drops below threshold."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)

    low_battery_events: list = []
    battery_ok_events: list = []
    hass.bus.async_listen(
        "entity_availability_low_battery", lambda e: low_battery_events.append(e)
    )
    hass.bus.async_listen(
        "entity_availability_battery_ok", lambda e: battery_ok_events.append(e)
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.is_low_battery is False

        # Simulate battery dropping below threshold
        device_a.battery_level = 10
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert device_a.is_low_battery is True
        assert len(low_battery_events) == 1
        data = low_battery_events[0].data
        assert data["entity_id"] == "binary_sensor.device_a"
        assert data["group"] == "Test Group"
        assert data["entry_id"] == mock_config_entry.entry_id
        assert data["battery_level"] == 10
        assert data["low_battery_count"] == 1
        assert "binary_sensor.device_a" in data["low_battery_entities"]
        assert battery_ok_events == []

        # Simulate battery recovering above threshold
        device_a.battery_level = 80
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert device_a.is_low_battery is False
        assert len(battery_ok_events) == 1
        ok_data = battery_ok_events[0].data
        assert ok_data["entity_id"] == "binary_sensor.device_a"
        assert ok_data["battery_level"] == 80
        assert ok_data["low_battery_count"] == 0
        assert ok_data["low_battery_entities"] == []


async def test_bus_events_low_battery_no_refire_when_unchanged(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """No low-battery event fires when battery stays low across updates."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)

    events: list = []
    hass.bus.async_listen("entity_availability_low_battery", lambda e: events.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        device_a.battery_level = 10
        # First update: fires the event
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert len(events) == 1
        # Second update with same low battery: no second event
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert len(events) == 1


async def test_bus_events_low_battery_suppressed_excluded(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Suppressed entities do not appear in low_battery_entities payload."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    hass.states.async_set("binary_sensor.device_b", STATE_ON)

    events: list = []
    hass.bus.async_listen("entity_availability_low_battery", lambda e: events.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        device_b = coord.device_states["binary_sensor.device_b"]

        # Suppress device_a, then both go low battery
        coord.suppress_entity("binary_sensor.device_a")
        device_a.battery_level = 5
        device_b.battery_level = 8

        await coord._async_update_data()
        await hass.async_block_till_done()

        assert device_b.is_low_battery is True
        # Only device_b fires an event; suppressed device_a is excluded
        assert len(events) == 1
        data = events[0].data
        assert data["entity_id"] == "binary_sensor.device_b"
        assert "binary_sensor.device_a" not in data["low_battery_entities"]


async def test_bus_events_low_battery_multi_entity_count(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """low_battery_count reflects all low-battery devices at fire time."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    hass.states.async_set("binary_sensor.device_b", STATE_ON)

    events: list = []
    hass.bus.async_listen("entity_availability_low_battery", lambda e: events.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]
        device_b = coord.device_states["binary_sensor.device_b"]
        device_a.battery_level = 10
        device_b.battery_level = 12

        await coord._async_update_data()
        await hass.async_block_till_done()

        assert len(events) == 2
        # Counts are stamped after the full sweep, so both events reflect the
        # FINAL low-battery set (both devices), not the partial mid-loop state.
        # Event FIRING order is not a contract (follows dict iteration), so assert
        # the SET of entities; the real guard is the FINAL-count check per event.
        both = {"binary_sensor.device_a", "binary_sensor.device_b"}
        first, second = events
        assert {first.data["entity_id"], second.data["entity_id"]} == both
        for evt in (first, second):
            assert evt.data["low_battery_count"] == 2
            assert set(evt.data["low_battery_entities"]) == both


async def test_bus_events_mixed_categories_single_sweep(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Multiple categories transitioning in one sweep get correctly-routed lists.

    Guards the post-loop per-category stamp: an offline event must carry the
    offline list, a stale event the stale list, a low-battery event the
    low-battery list — never cross-contaminated.
    """
    hass = mock_hass
    config = dict(mock_config_data)
    config[CONF_ENTITIES] = [
        "binary_sensor.off_dev",
        "binary_sensor.stale_dev",
        "binary_sensor.batt_dev",
    ]
    config[CONF_STALENESS_THRESHOLD] = 1
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="mixed_cat_test",
        unique_id=f"{DOMAIN}_mixed_cat",
    )
    entry.add_to_hass(hass)

    offline_events: list = []
    stale_events: list = []
    battery_events: list = []
    hass.bus.async_listen(
        "entity_availability_offline", lambda e: offline_events.append(e)
    )
    hass.bus.async_listen("entity_availability_stale", lambda e: stale_events.append(e))
    hass.bus.async_listen(
        "entity_availability_low_battery", lambda e: battery_events.append(e)
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._startup_time = datetime.now(timezone.utc) - timedelta(
            seconds=STARTUP_GRACE_PERIOD + 10
        )
        coord._last_update = None
        hass.states.async_set("binary_sensor.off_dev", STATE_ON)
        hass.states.async_set("binary_sensor.stale_dev", STATE_ON)
        hass.states.async_set("binary_sensor.batt_dev", STATE_ON)
        await coord._async_update_data()

        # Arrange all three transitions to land in ONE sweep:
        hass.states.async_set("binary_sensor.off_dev", STATE_UNAVAILABLE)
        coord.device_states["binary_sensor.off_dev"].cooldown_start = datetime.now(
            timezone.utc
        ) - timedelta(seconds=61)
        coord.device_states["binary_sensor.stale_dev"].last_changed = datetime.now(
            timezone.utc
        ) - timedelta(minutes=5)
        coord.device_states["binary_sensor.batt_dev"].battery_level = 5

        await coord._async_update_data()
        await hass.async_block_till_done()

        assert len(offline_events) == 1
        assert len(stale_events) == 1
        assert len(battery_events) == 1

        # Each event carries ONLY its own category's list — no cross-contamination.
        assert offline_events[0].data["offline_entities"] == ["binary_sensor.off_dev"]
        assert offline_events[0].data["offline_count"] == 1
        assert "stale_entities" not in offline_events[0].data
        assert "low_battery_entities" not in offline_events[0].data

        assert stale_events[0].data["stale_entities"] == ["binary_sensor.stale_dev"]
        assert stale_events[0].data["stale_count"] == 1
        assert "offline_entities" not in stale_events[0].data

        assert battery_events[0].data["low_battery_entities"] == [
            "binary_sensor.batt_dev"
        ]
        assert battery_events[0].data["low_battery_count"] == 1
        assert "offline_entities" not in battery_events[0].data


async def test_suppressed_entity_clears_offline_while_suppressed(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """is_offline cleared silently when entity recovers while suppressed."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    events: list = []
    hass.bus.async_listen("entity_availability_offline", lambda e: events.append(e))
    hass.bus.async_listen("entity_availability_recovered", lambda e: events.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

        device_a = coord.device_states["binary_sensor.device_a"]

        # Step 1: entity goes offline
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert device_a.is_offline is True
        events.clear()  # discard the offline event

        # Step 2: suppress the entity
        coord.suppress_entity("binary_sensor.device_a")
        assert device_a.is_suppressed is True

        # Step 3: entity recovers in HA while still suppressed
        hass.states.async_set("binary_sensor.device_a", STATE_ON)

        # Step 4: coordinator update — suppressed, so loop continues early
        await coord._async_update_data()
        await hass.async_block_till_done()
        # is_offline must be cleared silently — no event fired
        assert device_a.is_offline is False
        assert device_a.offline_since is None
        assert device_a.cooldown_start is None
        assert events == []

        # Step 5: unsuppress — next update should not fire a spurious recovery
        coord.unsuppress_entity("binary_sensor.device_a")
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert device_a.is_offline is False
        assert events == []


async def test_counters_accumulate(mock_hass: HomeAssistant, mock_config_entry) -> None:
    """total_offline_seconds accumulates across events."""
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        device_a.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=61)
        await coord._async_update_data()
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()
        assert device_a.offline_event_count == 1
        assert device_a.total_offline_seconds > 0


def test_reliability_stats(mock_hass: HomeAssistant, mock_config_entry) -> None:
    """reliability_stats computes MTBF/MTTR from counters."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    now = datetime.now(timezone.utc)
    from custom_components.entity_availability.models import DeviceState

    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        offline_event_count=2,
        total_offline_seconds=3600.0,
        monitored_since=now - timedelta(hours=24),
    )
    stats = coord.reliability_stats("binary_sensor.device_a", now)
    assert stats["offline_events"] == 2
    assert stats["mttr_minutes"] == 30.0
    assert stats["mtbf_hours"] == 11.5


def test_reliability_stats_no_events(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """No events → None stats."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    from custom_components.entity_availability.models import DeviceState

    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a"
    )
    stats = coord.reliability_stats(
        "binary_sensor.device_a", datetime.now(timezone.utc)
    )
    assert stats["mtbf_hours"] is None
    assert stats["mttr_minutes"] is None
    assert stats["offline_events"] == 0


def test_reliability_stats_unknown_entity(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Unknown entity → zeroed stats, no crash."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    stats = coord.reliability_stats("binary_sensor.missing", datetime.now(timezone.utc))
    assert stats["offline_events"] == 0


def test_reliability_stats_no_monitored_since(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Events but no monitored_since anchor → uptime 0 → mtbf 0."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    from custom_components.entity_availability.models import DeviceState

    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        offline_event_count=1,
        total_offline_seconds=60.0,
    )
    stats = coord.reliability_stats(
        "binary_sensor.device_a", datetime.now(timezone.utc)
    )
    assert stats["mtbf_hours"] == 0.0


def test_reliability_stats_open_outage_excluded(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """An in-progress (never-recovered-yet) outage must not skew MTTR/MTBF.

    offline_event_count bumps at outage OPEN but total_offline_seconds only
    books at RECOVERY, so a currently-open outage would inflate the denominator
    with no matching numerator. reliability_stats must divide by COMPLETED
    outages and fold the open outage's elapsed downtime consistently.
    """
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    now = datetime.now(timezone.utc)
    from custom_components.entity_availability.models import DeviceState

    # One completed 12-min outage (720s) + one outage open for 8 min now.
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        offline_event_count=2,
        total_offline_seconds=720.0,
        is_offline=True,
        offline_since=now - timedelta(minutes=8),
        monitored_since=now - timedelta(hours=10),
    )
    stats = coord.reliability_stats("binary_sensor.device_a", now)
    # completed=1 (the open one excluded from the divisor); MTTR reflects the
    # completed outage, NOT halved by the open one.
    assert stats["mttr_minutes"] == 12.0
    assert stats["offline_events"] == 2
    # uptime subtracts BOTH the completed 720s and the open 480s so ongoing
    # downtime isn't counted as uptime: (36000 - 1200) / 1 / 3600 = 9.67h.
    assert stats["mtbf_hours"] == 9.7


def test_reliability_stats_never_recovered_is_none(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A device with only an OPEN outage (no completed one) reports None, not
    MTTR=0.0 — honoring the 'None until a full offline→recovery' contract. The
    old guard keyed on offline_event_count (already ≥1 mid-outage) and leaked 0.0.
    """
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    now = datetime.now(timezone.utc)
    from custom_components.entity_availability.models import DeviceState

    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        offline_event_count=1,
        total_offline_seconds=0.0,
        is_offline=True,
        offline_since=now - timedelta(hours=10),
        monitored_since=now - timedelta(hours=20),
    )
    stats = coord.reliability_stats("binary_sensor.device_a", now)
    assert stats["mtbf_hours"] is None
    assert stats["mttr_minutes"] is None
    assert stats["offline_events"] == 1


async def test_reliability_stats_in_progress_clamped_to_monitored(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F1: an outage whose offline_since (backdated to cooldown_start=last_changed)
    predates monitored_since must book ONLY the in-window portion, not the
    pre-monitoring span. Drives a real offline→recover with last_changed well before
    the first poll and asserts total_offline_seconds is the in-window duration.

    This exercises the recovery BOOKING clamp (the observable one) — the
    reliability_stats in_progress clamp alone is masked by the max(uptime,0) floor
    (uptime is already negative once an open outage's offline_since<monitored_since),
    so the booking path is where F1's clamp actually changes a reported number.
    """
    hass = mock_hass
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    # Entity already unavailable, last_changed 2h BEFORE monitoring starts.
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_UNAVAILABLE,
        {"friendly_name": "device_a"},
    )
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()  # first poll → monitored_since=t0
            device_a = coord.device_states["binary_sensor.device_a"]
            # offline_since backdated to 2h before monitoring began.
            device_a.cooldown_start = t0 - timedelta(hours=2)
            await coord._async_update_data()  # outage opens, offline_since=t0-2h
        assert device_a.is_offline is True
        assert device_a.offline_since == t0 - timedelta(hours=2)  # true start kept
        # Recover 10 min after monitoring began.
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 + timedelta(minutes=10)):
            await coord._async_update_data()
    # Booked downtime = in-window [monitored_since=t0, recover=t0+10m] = 600s,
    # NOT the 2h+10m from the true offline_since. Without the F1 clamp this would
    # book ~7800s (the pre-monitoring 2h included).
    assert device_a.total_offline_seconds == pytest.approx(600.0, abs=2.0)
    # But the event payload downtime_seconds (last_downtime_seconds) stays FULL
    # physical: ~2h10m from the true offline_since.
    assert device_a.last_downtime_seconds == pytest.approx(7800.0, abs=3.0)


def test_reliability_in_progress_no_clamp_when_offline_after_monitored(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F1 in_progress clamp, the non-binding side: when offline_since >=
    monitored_since the clamp does NOT move eff_start (covers the
    `monitored_since > eff_start` False branch in reliability_stats).
    """
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    now = datetime.now(timezone.utc)
    from custom_components.entity_availability.models import DeviceState

    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        offline_event_count=2,
        total_offline_seconds=600.0,
        is_offline=True,
        offline_since=now - timedelta(minutes=8),
        monitored_since=now - timedelta(hours=10),
    )
    stats = coord.reliability_stats("binary_sensor.device_a", now)
    # eff_start = offline_since (monitored_since older → clamp doesn't bind).
    # in_progress = 480s. uptime = 36000 - 600 - 480 = 34920 → MTBF 9.7h.
    assert stats["mttr_minutes"] == 10.0
    assert stats["mtbf_hours"] == pytest.approx(9.7, abs=0.1)
    # And the monitored_since-None short-circuit: in_progress still computes from
    # offline_since, uptime stays 0 (no monitored window) → MTBF 0.0.
    coord._device_states["binary_sensor.device_b"] = DeviceState(
        entity_id="binary_sensor.device_b",
        offline_event_count=2,
        total_offline_seconds=600.0,
        is_offline=True,
        offline_since=now - timedelta(minutes=8),
        monitored_since=None,
    )
    stats_b = coord.reliability_stats("binary_sensor.device_b", now)
    assert stats_b["mttr_minutes"] == 10.0
    assert stats_b["mtbf_hours"] == 0.0
    # And the clamp-BINDS side in reliability_stats: offline_since predates
    # monitored_since → eff_start moves up to monitored_since (covers the True
    # branch of the in_progress clamp).
    coord._device_states["binary_sensor.device_c"] = DeviceState(
        entity_id="binary_sensor.device_c",
        offline_event_count=2,
        total_offline_seconds=600.0,
        is_offline=True,
        offline_since=now - timedelta(hours=2),
        monitored_since=now - timedelta(minutes=30),
    )
    stats_c = coord.reliability_stats("binary_sensor.device_c", now)
    # eff_start clamps to monitored_since: in_progress=1800s, uptime=1800-600-1800
    # =-600→max(0)=0 → MTBF 0.0; MTTR still the completed 600s = 10.0.
    assert stats_c["mttr_minutes"] == 10.0
    assert stats_c["mtbf_hours"] == 0.0


def test_reliability_mttr_never_negative(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F4 (:mttr output guard): a pre-negative total_offline_seconds (corrupt/
    restored) must never surface as a negative MTTR — the max(0,...) guard holds.
    """
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    now = datetime.now(timezone.utc)
    from custom_components.entity_availability.models import DeviceState

    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        offline_event_count=1,
        total_offline_seconds=-500.0,
        monitored_since=now - timedelta(hours=5),
    )
    stats = coord.reliability_stats("binary_sensor.device_a", now)
    assert stats["mttr_minutes"] == 0.0


async def test_reliability_backward_clock_floors_downtime(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F4: a backward wall-clock jump during an outage must book 0 downtime, not a
    negative that would inflate MTBF / produce negative MTTR.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(seconds=61)
            await coord._async_update_data()  # opens outage, offline_since≈t0-61s
        # Clock jumps BACK 1h, then the device recovers.
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 - timedelta(hours=1)):
            await coord._async_update_data()
    assert device_a.offline_event_count == 1
    assert device_a.total_offline_seconds == 0.0  # floored, not negative


async def test_reliability_resuppress_keeps_original_onset(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2: re-suppressing an already-suppressed entity must NOT reset suppressed_at
    (covers the `if not device.is_suppressed` false branch) — the original onset is
    load-bearing for observed-portion booking.
    """
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with freeze_time(t1):
        coord.suppress_entity("binary_sensor.device_a")
    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.suppressed_at == t1
    # Re-suppress (e.g. extend `until`) 1h later — onset must stay t1.
    with freeze_time(t1 + timedelta(hours=1)):
        coord.suppress_entity("binary_sensor.device_a", t1 + timedelta(hours=2))
    assert device_a.suppressed_at == t1  # unchanged


async def test_reliability_suppressed_recovery_books_observed(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2: a device that recovers while suppressed books the OBSERVED (pre-
    suppression) portion of the outage and keeps its count — not a 0-second phantom.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(seconds=61)
            await coord._async_update_data()  # outage opens, offline_since=t0-61s
        assert device_a.is_offline is True
        offline_since = device_a.offline_since
        # Observed 10 min after t0, THEN suppress.
        with freeze_time(t0 + timedelta(minutes=10)):
            coord.suppress_entity("binary_sensor.device_a")
        assert device_a.suppressed_at is not None
        # Recovers while still suppressed, 2h later.
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 + timedelta(hours=2)):
            await coord._async_update_data()
    assert device_a.is_offline is False
    assert device_a.offline_event_count == 1  # count kept
    # Observed = suppressed_at(t0+10m) - eff_start. eff_start clamps to
    # monitored_since (=t0, first poll) per F1 — the 61s before t0 is pre-monitoring
    # and excluded — so observed = 10min = 600s, NOT the full 2h and NOT 661s.
    assert device_a.total_offline_seconds == pytest.approx(600.0, abs=2.0)
    assert offline_since is not None  # real backdated start kept on the device


async def test_reliability_reset_mid_outage_carries_outage(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F3 (finish-B): reset_statistics while offline keeps the live outage as
    post-reset outage #1 — its recovery books post-reset seconds against count=1,
    not orphan seconds against count=0.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(seconds=61)
            await coord._async_update_data()  # outage opens
        assert device_a.is_offline is True
        # Reset while offline.
        with freeze_time(t0 + timedelta(minutes=5)):
            coord.reset_statistics(["binary_sensor.device_a"])
        assert device_a.offline_event_count == 1  # live outage carried as #1
        assert device_a.total_offline_seconds == 0.0
        # Recover 30 min after reset.
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 + timedelta(minutes=35)):
            await coord._async_update_data()
    # Post-reset outage #1 booked ~30 min, with its owning count.
    assert device_a.offline_event_count == 1
    assert device_a.total_offline_seconds == pytest.approx(1800.0, abs=2.0)
    stats = coord.reliability_stats(
        "binary_sensor.device_a", t0 + timedelta(minutes=35)
    )
    assert stats["mttr_minutes"] == 30.0  # not inflated by orphan seconds


async def test_reliability_reset_then_recover_suppressed_drops_outage(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2↔F3 coupling: reset a down-AND-suppressed device, then it recovers still
    suppressed. Its re-clocked outage was never observed unsuppressed → count
    decrements (floored) back to 0, MTBF/MTTR return to None. No phantom.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(seconds=61)
            await coord._async_update_data()  # outage opens
        # Suppress AFTER the outage opened.
        with freeze_time(t0 + timedelta(minutes=5)):
            coord.suppress_entity("binary_sensor.device_a")
        # Reset while down+suppressed: re-clocks offline_since to now, count=1.
        with freeze_time(t0 + timedelta(minutes=10)):
            coord.reset_statistics(["binary_sensor.device_a"])
        assert device_a.offline_event_count == 1
        # Recover while still suppressed. suppressed_at (t0+5m) <= re-clocked
        # offline_since (t0+10m) → entirely-within-suppression → decrement.
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 + timedelta(minutes=30)):
            await coord._async_update_data()
    assert device_a.offline_event_count == 0  # floored decrement, no phantom
    assert device_a.total_offline_seconds == 0.0
    stats = coord.reliability_stats(
        "binary_sensor.device_a", t0 + timedelta(minutes=30)
    )
    assert stats["mttr_minutes"] is None


async def test_reliability_recover_after_suppression_expires_books_observed_only(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Finding 1 (expiry variant): outage opens, suppression starts mid-outage,
    suppression EXPIRES while still offline, then the device recovers. Only the
    observed portions [open, suppress] + [expiry, recover] are booked — the
    suppressed span is excluded (the normal-recovery path must NOT book it).
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()  # monitored_since=t0
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(
                seconds=61
            )  # offline_since backdated
            await coord._async_update_data()  # outage opens
        assert device_a.is_offline is True
        # Suppress at t0+5m, expiring at t0+15m.
        with freeze_time(t0 + timedelta(minutes=5)):
            coord.suppress_entity("binary_sensor.device_a", t0 + timedelta(minutes=15))
        # A tick at t0+20m: suppression has expired; device still unavailable →
        # expiry books observed pre-portion [t0, t0+5m]=300s + advances the marker.
        with freeze_time(t0 + timedelta(minutes=20)):
            await coord._async_update_data()
        assert device_a.is_suppressed is False
        assert device_a.total_offline_seconds == pytest.approx(300.0, abs=5.0)
        assert device_a.reliability_booked_until is not None
        # Still offline post-expiry; recover at t0+25m → books remainder
        # [t0+15m (until), t0+25m]=600s. Suppressed [t0+5m, t0+15m] excluded; the
        # window ends at `until`, not at the t0+20m tick that noticed it.
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 + timedelta(minutes=25)):
            await coord._async_update_data()
    assert device_a.is_offline is False
    assert device_a.offline_event_count == 1  # one event throughout
    # 300 (pre) + 600 (post-until) = 900, NOT the full 25min (1500s) incl the
    # suppressed span.
    assert device_a.total_offline_seconds == pytest.approx(900.0, abs=15.0)
    assert device_a.reliability_booked_until is None  # cleared at recovery


async def test_reliability_recover_after_unsuppress_books_observed_only(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Finding 1 (explicit-unsuppress variant): same as the expiry case but
    suppression is lifted via unsuppress_entity (out-of-loop) while still offline.
    The pre-portion is booked at unsuppress; the suppressed span is excluded.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(
                seconds=61
            )  # offline_since backdated
            await coord._async_update_data()  # outage opens
        with freeze_time(t0 + timedelta(minutes=5)):
            coord.suppress_entity("binary_sensor.device_a")  # suppressed_at=t0+5m
        # Unsuppress at t0+20m while still offline → books [t0, t0+5m]=300s.
        with freeze_time(t0 + timedelta(minutes=20)):
            coord.unsuppress_entity("binary_sensor.device_a")
        assert device_a.total_offline_seconds == pytest.approx(300.0, abs=5.0)
        assert device_a.reliability_booked_until is not None
        assert device_a.offline_since == t0 - timedelta(seconds=61)  # true start kept
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 + timedelta(minutes=25)):
            await coord._async_update_data()  # books [t0+20m, t0+25m]=300s
    assert device_a.offline_event_count == 1
    assert device_a.total_offline_seconds == pytest.approx(600.0, abs=15.0)
    # Event payload downtime_seconds stays FULL physical (t0-61s..t0+25m ≈ 1561s).
    assert device_a.last_downtime_seconds == pytest.approx(1561.0, abs=15.0)


@pytest.mark.parametrize("end", ["unsuppress", "expiry"])
async def test_reliability_outage_opened_during_suppression_books_post_only(
    mock_hass: HomeAssistant, mock_config_entry, end: str
) -> None:
    """A8: the device goes bad WHILE suppressed. Once suppression ends the outage
    opens with offline_since backdated to last_changed (inside the suppressed
    span); only the observed post-suppression part may be booked (§11).

    MUTATION: drop the not-offline fence in _book_observed_pre_suppression -> red.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        until = t0 + timedelta(minutes=60) if end == "expiry" else None
        with freeze_time(t0 + timedelta(minutes=1)):
            coord.suppress_entity("binary_sensor.device_a", until)
        with freeze_time(t0 + timedelta(minutes=10)):
            hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
            await coord._async_update_data()
        assert device_a.is_offline is False  # suppressed: no outage yet
        with freeze_time(t0 + timedelta(minutes=60, seconds=30)):
            if end == "unsuppress":
                coord.unsuppress_entity("binary_sensor.device_a")
            await coord._async_update_data()  # suppression over -> outage opens
        assert device_a.is_suppressed is False
        assert device_a.is_offline is True
        assert device_a.offline_since == t0 + timedelta(minutes=10)  # physical start
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 + timedelta(minutes=70, seconds=30)):
            await coord._async_update_data()
    assert device_a.offline_event_count == 1
    # Booked = [suppression end, recovery] = 600 s (expiry: from `until`, so +30 s
    # to the noticing tick), not the 3630 s incl. suppressed.
    expected = 630.0 if end == "expiry" else 600.0
    assert device_a.total_offline_seconds == pytest.approx(expected, abs=5.0)
    # Event payload downtime stays the full physical outage.
    assert device_a.last_downtime_seconds == pytest.approx(3630.0, abs=15.0)


async def test_reliability_cooldown_before_suppression_books_pre_and_post(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A8: bad (in cooldown, not yet offline) BEFORE suppression. Booked =
    observed pre-suppression bad time + post-suppression time, never the
    suppressed span (§11: outage start backdated to the cooldown start).

    MUTATION: drop the `pre` back-off of the fence -> red (pre part lost).
    """
    hass = mock_hass
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        coord._cooldown = 600
        with freeze_time(t0):
            hass.states.async_set("binary_sensor.device_a", STATE_ON)
            await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        with freeze_time(t0 + timedelta(minutes=10)):
            hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
            await coord._async_update_data()  # cooldown starts at t0+10m
        assert device_a.is_offline is False
        with freeze_time(t0 + timedelta(minutes=13)):
            coord.suppress_entity("binary_sensor.device_a")  # 180 s observed bad
        with freeze_time(t0 + timedelta(minutes=60)):
            coord.unsuppress_entity("binary_sensor.device_a")
            await coord._async_update_data()  # outage opens, since t0+10m
        assert device_a.is_offline is True
        assert device_a.offline_since == t0 + timedelta(minutes=10)
        # Open-outage stats accrue from the fence too (no suppressed span).
        with freeze_time(t0 + timedelta(minutes=65)):
            hass.states.async_set("binary_sensor.device_a", STATE_ON)
            await coord._async_update_data()
    assert device_a.offline_event_count == 1
    assert device_a.total_offline_seconds == pytest.approx(180.0 + 300.0, abs=5.0)


async def test_reliability_pre_suppression_part_clamped_to_monitoring_start(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A8: the pre-suppression bad time never reaches back before monitoring
    began (F1), even though cooldown_start is backdated to last_changed.

    MUTATION: drop the monitored_since clamp on the pre part -> red.
    """
    hass = mock_hass
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with freeze_time(t0 - timedelta(hours=1)):
        hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        coord._startup_time = t0  # startup grace holds the offline edge
        with freeze_time(t0 + timedelta(seconds=10)):
            await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.is_offline is False
        assert device_a.cooldown_start == t0 - timedelta(hours=1)
        with freeze_time(t0 + timedelta(seconds=20)):
            coord.suppress_entity("binary_sensor.device_a")
        with freeze_time(t0 + timedelta(minutes=30)):
            coord.unsuppress_entity("binary_sensor.device_a")
            await coord._async_update_data()
        assert device_a.is_offline is True
        with freeze_time(t0 + timedelta(minutes=35)):
            hass.states.async_set("binary_sensor.device_a", STATE_ON)
            await coord._async_update_data()
    # [monitored_since t0+10s, suppressed t0+20s] = 10 s + post 300 s.
    assert device_a.total_offline_seconds == pytest.approx(310.0, abs=5.0)


async def test_reliability_open_outage_stats_exclude_suppressed_span(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A8: while the outage that began during suppression is still open, MTBF's
    in-progress downtime starts at the fence, as the recovery booking will, and
    the suppressed span is excluded from uptime (maintenance window).

    MUTATION: drop the reliability_booked_until clamp, or the suppressed-seconds
    subtraction, in reliability_stats -> red.
    """
    hass = mock_hass
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            hass.states.async_set("binary_sensor.device_a", STATE_ON)
            await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        device_a.offline_event_count = 1  # one completed earlier outage
        device_a.total_offline_seconds = 0.0
        with freeze_time(t0 + timedelta(minutes=60)):
            coord.suppress_entity("binary_sensor.device_a")
        with freeze_time(t0 + timedelta(minutes=70)):
            hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
        with freeze_time(t0 + timedelta(minutes=600)):
            coord.unsuppress_entity("binary_sensor.device_a")
            await coord._async_update_data()
        assert device_a.is_offline is True
        stats = coord.reliability_stats(
            "binary_sensor.device_a", t0 + timedelta(minutes=610)
        )
    # uptime = 610 min monitored - 540 min suppressed - 10 min post-suppression
    # downtime = 60 min (pre-0.8.3 counted the suppressed 540 min: 10.0 h).
    assert device_a.total_suppressed_seconds == pytest.approx(540 * 60, abs=5)
    assert stats["mtbf_hours"] == pytest.approx(1.0, abs=0.05)


async def test_reliability_healthy_unsuppress_leaves_no_fence(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A8: unsuppressing a HEALTHY device sets no booking fence, and a fence from
    an outage that never opened is cleared once the device is seen healthy — a
    leftover fence would swallow a later outage after a backward clock jump.

    MUTATION: fence unconditionally / drop the healthy-tick clear -> red.
    """
    hass = mock_hass
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            hass.states.async_set("binary_sensor.device_a", STATE_ON)
            await coord._async_update_data()
        device_a = coord.device_states["binary_sensor.device_a"]
        with freeze_time(t0 + timedelta(minutes=1)):
            coord.suppress_entity("binary_sensor.device_a")
        with freeze_time(t0 + timedelta(minutes=2)):
            coord.unsuppress_entity("binary_sensor.device_a")
        assert device_a.reliability_booked_until is None
        # Bad at suppression end, but recovers inside the cooldown: fence cleared.
        with freeze_time(t0 + timedelta(minutes=3)):
            coord.suppress_entity("binary_sensor.device_a")
            hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
        with freeze_time(t0 + timedelta(minutes=4)):
            coord.unsuppress_entity("binary_sensor.device_a")
        assert device_a.reliability_booked_until is not None
        with freeze_time(t0 + timedelta(minutes=4, seconds=10)):
            hass.states.async_set("binary_sensor.device_a", STATE_ON)
            await coord._async_update_data()
    assert device_a.is_offline is False
    assert device_a.reliability_booked_until is None


async def test_reliability_second_suppress_in_same_bad_spell_not_rebooked(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A8/R4: two suppress cycles inside one long cooldown book only the
    unsuppressed bad time — the 2nd cycle's pre-suppression part starts at the
    1st cycle's fence, not at cooldown_start (which re-booked 10:10-10:20).

    MUTATION: drop the reliability_booked_until floor -> 1500 s, red.
    """
    hass = mock_hass
    eid = "binary_sensor.device_a"
    t0 = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)
    hass.states.async_set(eid, STATE_ON)
    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        freeze_time(t0) as ft,
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._startup_time = None
        coord._cooldown = 1800
        await coord._async_update_data()
        d = coord.device_states[eid]
        coord.suppress_entity(eid)  # S1 10:00
        ft.move_to(t0 + timedelta(minutes=10))  # bad inside S1
        hass.states.async_set(eid, STATE_UNAVAILABLE)
        await coord._async_update_data()
        ft.move_to(t0 + timedelta(minutes=20))
        await coord._async_update_data()
        coord.unsuppress_entity(eid)  # E1 10:20
        ft.move_to(t0 + timedelta(minutes=21))
        await coord._async_update_data()
        ft.move_to(t0 + timedelta(minutes=25))
        coord.suppress_entity(eid)  # S2 10:25
        ft.move_to(t0 + timedelta(minutes=60))
        coord.unsuppress_entity(eid)  # E2 11:00
        ft.move_to(t0 + timedelta(minutes=61))
        await coord._async_update_data()
        assert d.is_offline
        ft.move_to(t0 + timedelta(minutes=70))
        hass.states.async_set(eid, STATE_ON)
        await coord._async_update_data()
    # observed unsuppressed bad: 10:20-10:25 + 11:00-11:10
    assert d.total_offline_seconds == 900


async def test_reliability_booked_until_survives_restart(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Finding 1 persist: a restart AFTER a mid-outage unsuppress (pre-portion
    booked, device still offline) restores reliability_booked_until so the post-
    restart recovery books only the remainder, never re-adding the pre-portion.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    onset = "2026-01-01T12:00:00+00:00"
    booked = "2026-01-01T12:20:00+00:00"
    stored = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": onset,
                "monitored_since": onset,
                "reliability_booked_until": booked,  # pre-portion already booked
                "offline_event_count": 1,
                "total_offline_seconds": 300.0,  # the booked pre-portion
            }
        },
    }
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored)
    coord._store.async_save = AsyncMock()
    await coord._async_load_storage()
    device_a = coord._device_states["binary_sensor.device_a"]
    assert device_a.reliability_booked_until == datetime.fromisoformat(booked)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord._last_update = None
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(datetime(2026, 1, 1, 12, 25, 0, tzinfo=timezone.utc)):
            await coord._async_update_data()  # recover → books [12:20, 12:25]=300s
    # 300 restored + 300 remainder = 600; the pre-portion is NOT re-walked from
    # offline_since (which would give 300 + 1500 = 1800).
    assert device_a.total_offline_seconds == pytest.approx(600.0, abs=15.0)


async def test_reliability_multi_cycle_resuppress_no_double_book(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Finding 1 multi-cycle: within ONE outage, suppress→unsuppress→re-suppress→
    recover-while-suppressed must book only the two OBSERVED gaps, never re-walking
    the first observed span or the first suppressed span. Reds without the
    reliability_booked_until fence on the observed computation (both the helper and
    the in-loop suppressed-recovery block).
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()  # monitored_since=t0
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(
                seconds=61
            )  # offline_since backdated
            await coord._async_update_data()  # outage opens
        assert device_a.is_offline is True
        # Cycle 1: suppress t0+5m, unsuppress t0+10m (books observed [t0, t0+5m]=300).
        with freeze_time(t0 + timedelta(minutes=5)):
            coord.suppress_entity("binary_sensor.device_a")
        with freeze_time(t0 + timedelta(minutes=10)):
            coord.unsuppress_entity("binary_sensor.device_a")
        assert device_a.total_offline_seconds == pytest.approx(300.0, abs=5.0)
        # Cycle 2: re-suppress t0+20m (observed gap [t0+10m, t0+20m]=600), then
        # recover WHILE suppressed at t0+30m. The in-loop block must book only
        # [booked_until=t0+10m, suppressed_at=t0+20m]=600, NOT [t0, t0+20m].
        with freeze_time(t0 + timedelta(minutes=20)):
            coord.suppress_entity("binary_sensor.device_a")
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        with freeze_time(t0 + timedelta(minutes=30)):
            await coord._async_update_data()
    assert device_a.is_offline is False
    assert device_a.offline_event_count == 1
    # Observed only: [t0,t0+5m]=300 + [t0+10m,t0+20m]=600 = 900. The suppressed
    # spans [t0+5m,t0+10m] and [t0+20m,t0+30m] excluded. Without the fence the
    # cycle-2 booking would re-walk from t0 → 300 + 1200 = 1500 (wrong).
    assert device_a.total_offline_seconds == pytest.approx(900.0, abs=15.0)


async def test_reliability_multi_cycle_second_unsuppress_no_double_book(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Finding 1 multi-cycle via the HELPER path: suppress→unsuppress→re-suppress→
    unsuppress (both ends via unsuppress_entity) must fence the SECOND helper
    booking by reliability_booked_until — covers the helper's
    `reliability_booked_until > eff_start` True branch.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(seconds=61)
            await coord._async_update_data()  # outage opens
        assert device_a.is_offline is True
        # Cycle 1: suppress t0+5m → unsuppress t0+10m (books [t0, t0+5m]=300).
        with freeze_time(t0 + timedelta(minutes=5)):
            coord.suppress_entity("binary_sensor.device_a")
        with freeze_time(t0 + timedelta(minutes=10)):
            coord.unsuppress_entity("binary_sensor.device_a")
        assert device_a.total_offline_seconds == pytest.approx(300.0, abs=5.0)
        # Cycle 2: re-suppress t0+20m → unsuppress t0+25m. The helper's SECOND
        # booking must start from reliability_booked_until (t0+10m), not t0, so it
        # books only [t0+10m, t0+20m]=600 — exercising the helper clamp's True side.
        with freeze_time(t0 + timedelta(minutes=20)):
            coord.suppress_entity("binary_sensor.device_a")
        with freeze_time(t0 + timedelta(minutes=25)):
            coord.unsuppress_entity("binary_sensor.device_a")
    # 300 + 600 = 900; without the helper fence the 2nd booking re-walks from t0 →
    # [t0, t0+20m]=1200 → 300+1200=1500 (wrong, re-adds [t0,t0+10m]).
    assert device_a.total_offline_seconds == pytest.approx(900.0, abs=15.0)
    assert device_a.reliability_booked_until == t0 + timedelta(minutes=25)


async def test_reliability_unsuppress_observed_nonpositive_no_double_book(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Finding 1 helper edge: unsuppress while offline when suppressed_at <= eff_start
    (reset re-clocked offline_since past the suppression onset) books NOTHING but
    still advances the marker — covers the observed<=0 branch and the
    monitored_since-not-greater clamp side of _book_observed_pre_suppression.
    """
    from custom_components.entity_availability.models import DeviceState

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    # offline_since AFTER monitored_since (so the monitored_since>eff_start clamp is
    # False), and suppressed_at BEFORE offline_since (so observed<=0).
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        is_offline=True,
        offline_since=t0 + timedelta(minutes=10),
        monitored_since=t0,
        suppressed_at=t0 + timedelta(minutes=5),
        is_suppressed=True,
        offline_event_count=1,
        total_offline_seconds=0.0,
    )
    coord._suppressed["binary_sensor.device_a"] = None
    with freeze_time(t0 + timedelta(minutes=20)):
        coord.unsuppress_entity("binary_sensor.device_a")
    d = coord._device_states["binary_sensor.device_a"]
    assert d.total_offline_seconds == 0.0  # observed<=0 → nothing booked
    assert d.reliability_booked_until == t0 + timedelta(minutes=20)  # marker advanced
    assert d.suppressed_at is None  # cleared


async def test_reliability_suppressed_at_survives_restart(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2 persist/restore + :576 gate: the suppression onset survives a restart, so
    observed-portion booking after restart uses the TRUE onset, not restart-time.
    """
    hass = mock_hass
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    device_states_captured: dict = {}

    async def _capture_save(self) -> None:
        for eid, device in self._device_states.items():
            device_states_captured[eid] = {
                "is_offline": device.is_offline,
                "offline_since": device.offline_since.isoformat()
                if device.offline_since
                else None,
                "monitored_since": device.monitored_since.isoformat()
                if device.monitored_since
                else None,
                "suppressed_at": device.suppressed_at.isoformat()
                if device.suppressed_at
                else None,
                "offline_event_count": device.offline_event_count,
                "total_offline_seconds": device.total_offline_seconds,
            }

    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", _capture_save
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.cooldown_start = t0 - timedelta(seconds=61)
            await coord._async_update_data()  # outage opens at t0-61s
        with freeze_time(t0 + timedelta(minutes=10)):
            coord.suppress_entity("binary_sensor.device_a")  # onset = t0+10m
        await coord._async_save_storage()
    # suppressed_at persisted + in the gate-written dict.
    assert device_states_captured["binary_sensor.device_a"]["suppressed_at"] is not None
    restored_onset = datetime.fromisoformat(
        device_states_captured["binary_sensor.device_a"]["suppressed_at"]
    )
    assert restored_onset == t0 + timedelta(minutes=10)


async def test_reliability_restore_prefers_persisted_onset(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2 restore: a persisted suppressed_at is read back and PREFERRED over the
    :968 fallback — covers the restore read and the `suppressed_at is None` False
    branch (device rebuilt with the onset already set, so reapply does NOT re-stamp).
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
    onset = "2026-01-01T12:10:00+00:00"
    stored = {
        "availability": {},
        "suppressed": {"binary_sensor.device_a": None},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": True,
                "offline_since": "2026-01-01T12:00:00+00:00",
                "monitored_since": "2026-01-01T12:00:00+00:00",
                "suppressed_at": onset,
                "offline_event_count": 1,
                "total_offline_seconds": 0.0,
            }
        },
    }
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored)
    coord._store.async_save = AsyncMock()
    await coord._async_load_storage()
    device_a = coord._device_states["binary_sensor.device_a"]
    assert device_a.suppressed_at == datetime.fromisoformat(onset)
    # A refresh re-applies suppression (is_suppressed was not persisted on the
    # device) but must NOT overwrite the restored onset with `now`.
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord._last_update = None
        with freeze_time(datetime(2026, 1, 1, 13, 0, 0, tzinfo=timezone.utc)):
            await coord._async_update_data()
    assert device_a.is_suppressed is True
    assert device_a.suppressed_at == datetime.fromisoformat(onset)  # kept, not now


async def test_reliability_restore_suppressed_at_naive_and_missing(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2 restore branches: a tz-naive persisted suppressed_at gets UTC attached,
    and a device row with no suppressed_at key restores it as None — covers the
    tzinfo guard and the missing-key else of the suppressed_at restore block. Same
    three variants for reliability_booked_until (Finding 1 fix persist).
    """
    hass = mock_hass
    stored = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "monitored_since": "2026-01-01T12:00:00+00:00",
                "suppressed_at": "2026-01-01T12:10:00",  # NAIVE (no offset)
                "reliability_booked_until": "2026-01-01T12:20:00",  # NAIVE
                "offline_event_count": 0,
                "total_offline_seconds": 0.0,
            },
            "binary_sensor.device_b": {
                "is_offline": False,
                "monitored_since": "2026-01-01T12:00:00+00:00",
                # no suppressed_at / reliability_booked_until keys at all
                "offline_event_count": 0,
                "total_offline_seconds": 0.0,
            },
            "binary_sensor.device_c": {
                "is_offline": False,
                "monitored_since": "2026-01-01T12:00:00+00:00",
                "suppressed_at": "not-a-timestamp",  # malformed → except → None
                "reliability_booked_until": "also-bad",  # malformed → except → None
                "offline_event_count": 0,
                "total_offline_seconds": 0.0,
            },
        },
    }
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored)
    coord._store.async_save = AsyncMock()
    await coord._async_load_storage()
    a = coord._device_states["binary_sensor.device_a"]
    b = coord._device_states["binary_sensor.device_b"]
    c = coord._device_states["binary_sensor.device_c"]
    assert a.suppressed_at == datetime(2026, 1, 1, 12, 10, 0, tzinfo=timezone.utc)
    assert b.suppressed_at is None
    assert c.suppressed_at is None  # malformed value swallowed by except
    assert a.reliability_booked_until == datetime(
        2026, 1, 1, 12, 20, 0, tzinfo=timezone.utc
    )
    assert b.reliability_booked_until is None
    assert c.reliability_booked_until is None  # malformed swallowed by except


async def test_reliability_cold_restore_fallback_stamps_onset(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2 fallback: a device suppressed in self._suppressed but with NO persisted
    suppressed_at (suppression predates the field) gets stamped `now` on the cold
    re-apply — covers the `if device.suppressed_at is None` fallback branch.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        # Suppression known in the map, but no suppressed_at persisted on the device.
        coord._suppressed["binary_sensor.device_a"] = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.is_suppressed is True
    assert device_a.suppressed_at == t0  # fallback stamp used restart-time


async def test_reliability_suppressed_recovery_no_offline_since(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2 defensive: a device is_offline=True but suppressed_at=None (corrupt
    restore) recovering while suppressed must not crash and must book nothing —
    covers the `suppressed_at is not None` false branch (observed = 0.0).
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        coord._suppressed["binary_sensor.device_a"] = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.is_offline = True
            device_a.offline_since = t0 - timedelta(minutes=5)
            device_a.offline_event_count = 1
            device_a.suppressed_at = None  # corrupt: suppressed but no onset stamp
            await coord._async_update_data()  # suppressed recovery, suppressed_at None
    assert device_a.is_offline is False
    assert device_a.total_offline_seconds == 0.0  # observed=0.0, nothing booked
    assert device_a.offline_event_count == 0  # observed<=0 → decrement path


async def test_reliability_suppressed_recovery_offline_since_none(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """F2 defensive: is_offline=True with offline_since=None (corrupt restore)
    recovering while suppressed skips booking entirely and clears the flag —
    covers the `if device.offline_since is not None` false branch.
    """
    hass = mock_hass
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        coord._suppressed["binary_sensor.device_a"] = None
        with freeze_time(t0):
            await coord._async_update_data()
            device_a = coord.device_states["binary_sensor.device_a"]
            device_a.is_offline = True
            device_a.offline_since = None  # corrupt: offline flag without a start
            await coord._async_update_data()
    assert device_a.is_offline is False
    assert device_a.total_offline_seconds == 0.0


def test_reset_statistics(mock_hass: HomeAssistant, mock_config_entry) -> None:
    """reset_statistics clears buckets and counters, marks dirty."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    from custom_components.entity_availability.models import DeviceState

    now = datetime.now(timezone.utc)
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        offline_event_count=5,
        total_offline_seconds=999.0,
        last_downtime_seconds=10.0,
    )
    coord._availability_storage.record_online("binary_sensor.device_a", 30.0, now)
    coord._dirty = False

    coord.reset_statistics(["binary_sensor.device_a"])

    d = coord._device_states["binary_sensor.device_a"]
    assert d.offline_event_count == 0
    assert d.total_offline_seconds == 0.0
    assert d.last_downtime_seconds is None
    assert d.monitored_since is not None
    assert "binary_sensor.device_a" not in coord._availability_storage.buckets
    assert coord._dirty is True


def test_reset_statistics_all_with_data_refresh(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """reset_statistics(None) resets all and refreshes when data present."""
    from custom_components.entity_availability.models import (
        DeviceState,
        EntityAvailabilityData,
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a", offline_event_count=3
    )
    coord.data = EntityAvailabilityData()
    coord.reset_statistics(None)
    assert coord._device_states["binary_sensor.device_a"].offline_event_count == 0


def test_reset_statistics_missing_device(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """reset target with no DeviceState is skipped, no crash."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord.reset_statistics(["binary_sensor.device_a"])
    assert coord._dirty is True


async def test_load_storage_restores_reliability_counters(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """monitored_since (naive) + counters restored from storage."""
    hass = mock_hass
    naive_ms = (datetime.now(timezone.utc) - timedelta(hours=10)).replace(tzinfo=None)
    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "monitored_since": naive_ms.isoformat(),
                "offline_event_count": 7,
                "total_offline_seconds": 123.0,
            },
        },
    }
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    d = coord._device_states["binary_sensor.device_a"]
    assert d.monitored_since is not None
    assert d.monitored_since.tzinfo is not None
    assert d.offline_event_count == 7
    assert d.total_offline_seconds == 123.0


async def test_load_storage_ignores_bad_monitored_since(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Invalid monitored_since string → None, no crash."""
    hass = mock_hass
    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "monitored_since": "not-a-date",
                "offline_event_count": 1,
            },
        },
    }
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    d = coord._device_states["binary_sensor.device_a"]
    assert d.monitored_since is None
    assert d.offline_event_count == 1


def test_reset_statistics_skips_non_coordinator(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Non-coordinator values in hass.data are skipped during reset loop."""
    from custom_components.entity_availability.models import DeviceState

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a", offline_event_count=2
    )
    coord.data = None
    mock_hass.data.setdefault(DOMAIN, {})
    mock_hass.data[DOMAIN]["_card_installed"] = True  # non-coordinator sentinel
    mock_hass.data[DOMAIN][mock_config_entry.entry_id] = coord

    coord.reset_statistics(["binary_sensor.device_a"])
    assert coord._device_states["binary_sensor.device_a"].offline_event_count == 0


def test_reset_statistics_offline_entity_restarts_clock(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Resetting an offline entity restarts its downtime clock and carries the live
    outage as post-reset outage #1 (count=1), so its eventual recovery books
    post-reset seconds against an owning event (F3 finish-B)."""
    from custom_components.entity_availability.models import DeviceState

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    old = datetime.now(timezone.utc) - timedelta(hours=3)
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        is_offline=True,
        offline_since=old,
        offline_event_count=1,
        total_offline_seconds=500.0,
    )
    coord.reset_statistics(["binary_sensor.device_a"])
    d = coord._device_states["binary_sensor.device_a"]
    assert d.is_offline is True  # still offline — not a fake recovery
    assert d.total_offline_seconds == 0.0
    assert d.offline_event_count == 1  # live outage carried as post-reset #1
    assert d.offline_since is not None
    assert d.offline_since > old  # clock restarted to ~now


# ---------------------------------------------------------------------------
# Staleness timestamp source (#24): last_changed (default) vs last_updated.
# An entity that keeps reporting the same value has a stale last_changed but a
# fresh last_updated; the chosen source decides whether it is flagged stale.
# ---------------------------------------------------------------------------


def _staleness_source_entry(mock_config_data, use_last_updated: bool):
    data = dict(mock_config_data)
    data[CONF_STALENESS_THRESHOLD] = 10
    data[CONF_STALENESS_USE_LAST_UPDATED] = use_last_updated
    return MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_staleness_source",
        unique_id=f"{DOMAIN}_test_staleness_source",
    )


async def _run_staleness_source(hass, entry):
    """Set device_a with old last_changed but fresh last_updated, run one cycle."""
    now = datetime.now(timezone.utc)
    old_changed = now - timedelta(minutes=15)  # value frozen 15 min (> 10 threshold)
    fresh_updated = now - timedelta(minutes=1)  # but reported 1 min ago (< threshold)
    hass.states.async_set(
        "binary_sensor.device_a", STATE_ON, {"friendly_name": "Device A"}
    )
    hass.states._states["binary_sensor.device_a"] = State(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A"},
        last_changed=old_changed,
        last_updated=fresh_updated,
    )
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()
    return coord.device_states["binary_sensor.device_a"]


async def test_staleness_uses_last_changed_by_default(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Default (last_changed): frozen value past threshold is stale even if still reporting."""
    device_a = await _run_staleness_source(
        mock_hass, _staleness_source_entry(mock_config_data, use_last_updated=False)
    )
    assert device_a.is_stale is True


async def test_staleness_uses_last_updated_when_enabled(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """last_updated mode: a device still reporting (fresh last_updated) is NOT stale."""
    device_a = await _run_staleness_source(
        mock_hass, _staleness_source_entry(mock_config_data, use_last_updated=True)
    )
    assert device_a.is_stale is False


# ---------------------------------------------------------------------------
# is_low_battery computation (regression for #25): the coordinator must set
# is_low_battery only when battery is genuinely below threshold, independent
# of staleness. These run _async_update_data() so they guard the computation
# itself (the sensor-level tests only set the flag by hand).
# ---------------------------------------------------------------------------


def _staleness_entry(mock_config_data) -> MockConfigEntry:
    """Config entry with a 10-minute staleness threshold."""
    data = dict(mock_config_data)
    data[CONF_STALENESS_THRESHOLD] = 10
    return MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_low_battery",
        unique_id=f"{DOMAIN}_test_low_battery",
    )


async def _run_update(hass, entry):
    """Run one coordinator update cycle and return device_a's state."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()
    return coord.device_states["binary_sensor.device_a"]


async def test_stale_healthy_battery_not_low_battery(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """#25: stale entity with battery above threshold is degraded but NOT low battery."""
    hass = mock_hass
    old_time = datetime.now(timezone.utc) - timedelta(minutes=15)
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A", "battery_level": 50},
    )
    hass.states._states["binary_sensor.device_a"] = State(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A", "battery_level": 50},
        last_changed=old_time,
        last_updated=old_time,
    )

    device_a = await _run_update(hass, _staleness_entry(mock_config_data))

    assert device_a.battery_level == 50
    assert device_a.is_stale is True
    assert device_a.is_degraded is True
    assert device_a.is_low_battery is False


async def test_genuine_low_battery_sets_flag(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Battery below threshold: coordinator sets is_low_battery True."""
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A", "battery_level": 5},
    )

    device_a = await _run_update(hass, mock_config_entry)

    assert device_a.battery_level == 5
    assert device_a.is_low_battery is True
    assert device_a.is_degraded is True


async def test_low_battery_and_stale_both_flagged(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Low battery AND stale: both flags set by the coordinator."""
    hass = mock_hass
    old_time = datetime.now(timezone.utc) - timedelta(minutes=15)
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A", "battery_level": 5},
    )
    hass.states._states["binary_sensor.device_a"] = State(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A", "battery_level": 5},
        last_changed=old_time,
        last_updated=old_time,
    )

    device_a = await _run_update(hass, _staleness_entry(mock_config_data))

    assert device_a.is_stale is True
    assert device_a.is_low_battery is True
    assert device_a.is_degraded is True


async def test_low_battery_flag_persists_when_device_goes_offline(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """#33: is_low_battery stays True after device goes offline AND cooldown expires.

    Covers: battery_low computed before is_offline guard removed — flag persists.
    Cycle 2 is still in cooldown (is_offline=False); Cycle 3 backdates cooldown_start
    to force is_offline=True, which is when the old code would have cleared the flag.
    """
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        # Cycle 1: device online, battery below threshold
        hass.states.async_set(
            "binary_sensor.device_a",
            STATE_ON,
            {"friendly_name": "Device A", "battery_level": 5},
        )
        await coord._async_update_data()
        assert coord.device_states["binary_sensor.device_a"].is_low_battery is True

        # Cycle 2: device goes unavailable — still in cooldown, is_offline=False
        hass.states.async_set("binary_sensor.device_a", STATE_UNAVAILABLE)
        await coord._async_update_data()
        device = coord.device_states["binary_sensor.device_a"]
        assert device.cooldown_start is not None
        assert device.is_offline is False  # still in cooldown
        assert device.is_low_battery is True

        # Cycle 3: backdate cooldown_start to force is_offline=True — the bug
        # manifests here: old code `(not True) and battery_low = False` clears flag
        device.cooldown_start = datetime.now(timezone.utc) - timedelta(seconds=120)
        await coord._async_update_data()
        device = coord.device_states["binary_sensor.device_a"]
        assert device.is_offline is True
        assert device.is_low_battery is True  # must survive offline transition


async def test_last_known_battery_level_retained_when_unavailable(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """#33 (re-scoped in 0.5.4): last-known battery is retained across a
    battery-*sensor* flap while the tracked entity stays online — NOT when the
    entity itself goes unavailable. A dead device reads its own battery sensor
    as "unknown"; retaining a stale level there showed a misleading "100%" next
    to a 23h-offline row (see test_battery_cleared_when_entity_bad for the
    clear-on-bad contract).

    Covers: fresh_level is None while is_bad is False — battery_level unchanged.
    """
    hass = mock_hass

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None

        # Cycle 1: entity online, companion battery readable
        hass.states.async_set(
            "binary_sensor.device_a", STATE_ON, {"friendly_name": "Device A"}
        )
        hass.states.async_set("sensor.device_a_battery", "12")
        await coord._async_update_data()
        assert coord.device_states["binary_sensor.device_a"].battery_level == 12

        # Cycle 2: battery sensor flaps to "unknown" while the ENTITY stays
        # online — last-known level retained (bridges single-poll sensor flaps).
        hass.states.async_set("sensor.device_a_battery", STATE_UNKNOWN)
        coord._last_update = None
        await coord._async_update_data()
        assert coord.device_states["binary_sensor.device_a"].battery_level == 12


async def test_battery_state_persisted_and_restored(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """battery_level and is_low_battery survive a storage save+load cycle for a
    device that is still online; an offline device's stale battery is dropped on
    restore (offline ⇒ no battery %, see
    test_load_storage_clears_battery_for_restored_offline_device)."""
    from custom_components.entity_availability.models import DeviceState

    coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock()

    device = DeviceState(entity_id="binary_sensor.device_a")
    device.is_offline = False
    device.is_low_battery = True
    device.battery_level = 7
    device.last_changed = datetime.now(timezone.utc)
    coord._device_states["binary_sensor.device_a"] = device

    await coord._async_save_storage()
    saved = coord._store.async_save.call_args[0][0]
    ds = saved["device_states"]["binary_sensor.device_a"]
    assert ds["battery_level"] == 7
    assert ds["is_low_battery"] is True

    # Restore into a fresh coordinator — online device keeps its battery.
    coord2 = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord2._store = MagicMock()
    coord2._store.async_load = AsyncMock(return_value=saved)
    coord2._store.async_save = AsyncMock()
    await coord2._async_load_storage()
    d2 = coord2._device_states["binary_sensor.device_a"]
    assert d2.battery_level == 7
    assert d2.is_low_battery is True


# ---------------------------------------------------------------------------
# Branch coverage: three missing coordinator branches
# ---------------------------------------------------------------------------


async def test_load_storage_aware_monitored_since_no_replace(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Aware monitored_since skips the tzinfo=UTC replace (316→318 False branch)."""
    aware_ms = datetime.now(timezone.utc) - timedelta(hours=2)
    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "monitored_since": aware_ms.isoformat(),
                "offline_event_count": 1,
                "total_offline_seconds": 60.0,
            },
        },
    }
    coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()
    await coord._async_load_storage()
    d = coord._device_states["binary_sensor.device_a"]
    assert d.monitored_since is not None
    assert d.monitored_since.tzinfo is not None


async def test_save_storage_skips_clean_device(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Device with no interesting state is skipped in _async_save_storage (332→329 False branch)."""
    from custom_components.entity_availability.models import DeviceState

    coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock()
    # Clean device: not offline, no cooldown, no recently_offline_at, no events, no monitored_since
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a"
    )
    await coord._async_save_storage()
    saved = coord._store.async_save.call_args[0][0]
    assert "binary_sensor.device_a" not in saved.get("device_states", {})


async def test_staleness_skips_none_stale_ts(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """stale_ts=None skips staleness age check (494→509 False branch)."""
    config = dict(mock_config_data)
    config[CONF_STALENESS_THRESHOLD] = 10
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="test_entry_none_stale",
        unique_id=f"{DOMAIN}_test_none_stale",
    )
    # State with last_changed=None → stale_ts will be None
    state = State(
        "binary_sensor.device_a",
        "on",
        {"friendly_name": "Device A"},
        last_changed=None,
        last_updated=None,
    )
    mock_hass.states.async_set(
        "binary_sensor.device_a", "on", {"friendly_name": "Device A"}
    )
    mock_hass.states._states["binary_sensor.device_a"] = state
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)
        coord._last_update = None
        await coord._async_update_data()
    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.is_stale is False


# ---------------------------------------------------------------------------
# Non-essential flag tests
# ---------------------------------------------------------------------------


async def test_non_essential_flag_set_for_listed_entity(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Entity in non_essential_entities list gets is_non_essential=True."""
    from custom_components.entity_availability.const import CONF_NON_ESSENTIAL_ENTITIES

    config = {
        **mock_config_data,
        CONF_NON_ESSENTIAL_ENTITIES: ["binary_sensor.device_a"],
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="test_entry_ne_flag",
        unique_id=f"{DOMAIN}_test_ne_flag",
    )
    mock_hass.states.async_set(
        "binary_sensor.device_a", "on", {"friendly_name": "Device A"}
    )
    mock_hass.states.async_set(
        "binary_sensor.device_b", "on", {"friendly_name": "Device B"}
    )
    mock_hass.states.async_set(
        "binary_sensor.device_c", "on", {"friendly_name": "Device C"}
    )
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)
        coord._last_update = None
        await coord._async_update_data()
    assert coord.device_states["binary_sensor.device_a"].is_non_essential is True
    assert coord.device_states["binary_sensor.device_b"].is_non_essential is False


async def test_missing_non_essential_field_all_monitored(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Entry without non_essential_entities key → all devices Monitored."""
    config = dict(mock_config_data)
    config.pop("non_essential_entities", None)
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="test_entry_ne_missing",
        unique_id=f"{DOMAIN}_test_ne_missing",
    )
    mock_hass.states.async_set(
        "binary_sensor.device_a", "on", {"friendly_name": "Device A"}
    )
    mock_hass.states.async_set(
        "binary_sensor.device_b", "on", {"friendly_name": "Device B"}
    )
    mock_hass.states.async_set(
        "binary_sensor.device_c", "on", {"friendly_name": "Device C"}
    )
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)
        coord._last_update = None
        await coord._async_update_data()
    for d in coord.device_states.values():
        assert d.is_non_essential is False


async def test_suppressed_and_non_essential_both_flagged(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Suppressed+non-essential entity gets is_non_essential=True (flag set before continue)."""
    from custom_components.entity_availability.const import CONF_NON_ESSENTIAL_ENTITIES

    config = {
        **mock_config_data,
        CONF_NON_ESSENTIAL_ENTITIES: ["binary_sensor.device_a"],
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="test_entry_ne_suppressed",
        unique_id=f"{DOMAIN}_test_ne_suppressed",
    )
    mock_hass.states.async_set(
        "binary_sensor.device_a", "unavailable", {"friendly_name": "Device A"}
    )
    mock_hass.states.async_set(
        "binary_sensor.device_b", "on", {"friendly_name": "Device B"}
    )
    mock_hass.states.async_set(
        "binary_sensor.device_c", "on", {"friendly_name": "Device C"}
    )
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)
        coord._last_update = None
        await coord._async_update_data()
    # Manually suppress device_a and re-run to simulate suppressed+non-essential
    coord._suppressed["binary_sensor.device_a"] = None
    await coord._async_update_data()
    d = coord.device_states["binary_sensor.device_a"]
    assert d.is_suppressed is True
    assert d.is_non_essential is True


@pytest.mark.asyncio
async def test_bus_events_stale_transition(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """entity_availability_stale fires on False→True; stale_recovered on True→False."""
    hass = mock_hass
    stale_events: list = []
    recovered_events: list = []
    hass.bus.async_listen("entity_availability_stale", lambda e: stale_events.append(e))
    hass.bus.async_listen(
        "entity_availability_stale_recovered", lambda e: recovered_events.append(e)
    )

    config = dict(mock_config_data)
    config[CONF_ENTITIES] = ["binary_sensor.device_a"]
    config[CONF_STALENESS_THRESHOLD] = 1
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="stale_event_test",
        unique_id=f"{DOMAIN}_stale_event",
    )
    entry.add_to_hass(hass)

    old_time = datetime.now(timezone.utc) - timedelta(minutes=5)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None

        # Fresh state — not stale
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert coord.device_states["binary_sensor.device_a"].is_stale is False
        assert stale_events == []

        # Backdate state → stale; also update device.last_changed to simulate
        # a real state-change event having fired with the old timestamp
        hass.states._states["binary_sensor.device_a"] = State(
            "binary_sensor.device_a",
            STATE_ON,
            {},
            last_changed=old_time,
            last_updated=old_time,
        )
        coord.device_states["binary_sensor.device_a"].last_changed = old_time
        await coord._async_update_data()
        await hass.async_block_till_done()

        device_a = coord.device_states["binary_sensor.device_a"]
        assert device_a.is_stale is True
        assert len(stale_events) == 1
        data = stale_events[0].data
        assert data["entity_id"] == "binary_sensor.device_a"
        assert data["group"] == "Test Group"
        assert data["entry_id"] == entry.entry_id
        assert "stale_since" in data
        assert data["stale_count"] == 1
        assert "binary_sensor.device_a" in data["stale_entities"]
        assert recovered_events == []

        # Fresh state → stale_recovered; update device.last_changed to simulate real event
        fresh_time = datetime.now(timezone.utc)
        hass.states._states["binary_sensor.device_a"] = State(
            "binary_sensor.device_a",
            STATE_ON,
            {},
            last_changed=fresh_time,
            last_updated=fresh_time,
        )
        coord.device_states["binary_sensor.device_a"].last_changed = fresh_time
        await coord._async_update_data()
        await hass.async_block_till_done()

        assert coord.device_states["binary_sensor.device_a"].is_stale is False
        assert len(recovered_events) == 1
        rec = recovered_events[0].data
        assert rec["entity_id"] == "binary_sensor.device_a"
        assert rec["stale_count"] == 0
        assert rec["stale_entities"] == []
        assert "stale_since" in rec  # added for parity with EVENT_STALE payload


@pytest.mark.asyncio
async def test_offline_entity_is_never_stale(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """A6: an entity unavailable for longer than the stale threshold is offline,
    not stale — no `stale` event, not in the stale payload list, and no spurious
    `stale_recovered` when it comes back (§1/§4: stale = reachable but silent).

    MUTATION: drop `and not is_bad` from the staleness gate -> red.
    """
    hass = mock_hass
    stale_events: list = []
    stale_rec: list = []
    hass.bus.async_listen("entity_availability_stale", stale_events.append)
    hass.bus.async_listen("entity_availability_stale_recovered", stale_rec.append)
    config = {
        **mock_config_data,
        CONF_ENTITIES: ["binary_sensor.device_a"],
        CONF_STALENESS_THRESHOLD: 1,
    }
    entry = MockConfigEntry(domain=DOMAIN, title="T", data=config, entry_id="a6")
    entry.add_to_hass(hass)
    old = datetime.now(timezone.utc) - timedelta(minutes=30)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        coord._startup_time = None
        hass.states._states["binary_sensor.device_a"] = State(
            "binary_sensor.device_a",
            STATE_UNAVAILABLE,
            {},
            last_changed=old,
            last_updated=old,
        )
        await coord._async_update_data()
        await coord._async_update_data()
        await hass.async_block_till_done()
        device = coord.device_states["binary_sensor.device_a"]
        assert device.is_offline is True
        assert device.is_stale is False
        assert coord._stale_entity_ids() == []
        assert stale_events == []

        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        await coord._async_update_data()
        await hass.async_block_till_done()
    assert device.is_offline is False
    assert stale_rec == []


async def test_stale_recovered_carries_stale_onset(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """A7: stale_recovered.stale_since is when the data went stale (same as the
    stale event), not the fresh write that ended it (§4).

    MUTATION: emit `(stale_ts or now)` on the falling edge again -> red.
    """
    hass = mock_hass
    events: list = []
    hass.bus.async_listen("entity_availability_stale", events.append)
    hass.bus.async_listen("entity_availability_stale_recovered", events.append)
    config = {
        **mock_config_data,
        CONF_ENTITIES: ["binary_sensor.device_a"],
        CONF_STALENESS_THRESHOLD: 1,
        CONF_STALENESS_USE_LAST_UPDATED: True,  # read live state each poll
    }
    entry = MockConfigEntry(domain=DOMAIN, title="T", data=config, entry_id="a7")
    entry.add_to_hass(hass)
    old = datetime.now(timezone.utc) - timedelta(minutes=5)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        hass.states._states["binary_sensor.device_a"] = State(
            "binary_sensor.device_a", STATE_ON, {}, last_changed=old, last_updated=old
        )
        await coord._async_update_data()
        hass.states.async_set("binary_sensor.device_a", "off")  # fresh data
        await hass.async_block_till_done()
        await coord._async_update_data()
        await hass.async_block_till_done()
    assert [e.event_type for e in events] == [
        "entity_availability_stale",
        "entity_availability_stale_recovered",
    ]
    assert events[1].data["stale_since"] == events[0].data["stale_since"]
    assert events[1].data["stale_since"] == old.isoformat()


async def test_bus_events_stale_no_refire_when_unchanged(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """No stale event fires when entity stays stale across updates."""
    hass = mock_hass
    stale_events: list = []
    hass.bus.async_listen("entity_availability_stale", lambda e: stale_events.append(e))

    config = dict(mock_config_data)
    config[CONF_ENTITIES] = ["binary_sensor.device_a"]
    config[CONF_STALENESS_THRESHOLD] = 1
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="stale_no_refire",
        unique_id=f"{DOMAIN}_stale_no_refire",
    )
    entry.add_to_hass(hass)
    old_time = datetime.now(timezone.utc) - timedelta(minutes=5)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        hass.states._states["binary_sensor.device_a"] = State(
            "binary_sensor.device_a",
            STATE_ON,
            {},
            last_changed=old_time,
            last_updated=old_time,
        )
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert len(stale_events) == 1

        # Second tick — still stale, no new event
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert len(stale_events) == 1


@pytest.mark.asyncio
async def test_bus_events_stale_non_essential_excluded(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """NE entities are excluded from stale event payloads."""
    hass = mock_hass
    stale_events: list = []
    hass.bus.async_listen("entity_availability_stale", lambda e: stale_events.append(e))

    config = dict(mock_config_data)
    config[CONF_ENTITIES] = ["binary_sensor.device_a", "binary_sensor.device_b"]
    config[CONF_NON_ESSENTIAL_ENTITIES] = ["binary_sensor.device_b"]
    config[CONF_STALENESS_THRESHOLD] = 1
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=config,
        entry_id="stale_ne_excl",
        unique_id=f"{DOMAIN}_stale_ne_excl",
    )
    entry.add_to_hass(hass)
    old_time = datetime.now(timezone.utc) - timedelta(minutes=5)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None

        # Make BOTH entities stale
        for eid in ["binary_sensor.device_a", "binary_sensor.device_b"]:
            hass.states._states[eid] = State(
                eid, "on", {}, last_changed=old_time, last_updated=old_time
            )
        await coord._async_update_data()
        await hass.async_block_till_done()

        # Two stale events should fire (one per entity)
        assert len(stale_events) == 2
        for ev in stale_events:
            data = ev.data
            # NE entity must NOT appear in stale_entities list
            assert "binary_sensor.device_b" not in data["stale_entities"], (
                f"NE entity in stale_entities: {data['stale_entities']}"
            )
            # stale_count must only count essential entities
            assert data["stale_count"] <= 1, (
                f"stale_count includes NE: {data['stale_count']}"
            )
        # The event for device_a (essential) should be present
        essential_events = [
            e for e in stale_events if e.data["entity_id"] == "binary_sensor.device_a"
        ]
        assert len(essential_events) == 1
        # The event for device_b (NE) may fire but its payload must exclude NE from lists
        ne_events = [
            e for e in stale_events if e.data["entity_id"] == "binary_sensor.device_b"
        ]
        for ev in ne_events:
            assert "binary_sensor.device_b" not in ev.data["stale_entities"]


@pytest.mark.asyncio
async def test_load_storage_restores_last_changed(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """last_changed is restored from storage with UTC tzinfo."""
    hass = mock_hass
    stored_ts = datetime.now(timezone.utc) - timedelta(hours=3)
    naive_ts = stored_ts.replace(tzinfo=None)

    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "offline_since": None,
                "cooldown_start": None,
                "recently_offline_at": None,
                "last_changed": naive_ts.isoformat(),
            }
        },
    }

    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.last_changed is not None
    assert device.last_changed.tzinfo is not None
    assert abs((device.last_changed - stored_ts).total_seconds()) < 1


@pytest.mark.asyncio
async def test_last_seen_seeded_without_staleness_config(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Stable device with no staleness config gets last_changed seeded on first poll."""
    hass = mock_hass
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data={**mock_config_data, CONF_STALENESS_THRESHOLD: 0},
        entry_id="test_seed_no_staleness",
        unique_id=f"{DOMAIN}_test_seed_no_staleness",
    )
    entry.add_to_hass(hass)

    real_ts = datetime.now(timezone.utc) - timedelta(hours=5)

    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    hass.states._states["binary_sensor.device_a"] = State(
        "binary_sensor.device_a",
        STATE_ON,
        {},
        last_changed=real_ts,
        last_updated=real_ts,
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        device = await _run_update(hass, entry)

    assert device.last_changed is not None
    assert abs((device.last_changed - real_ts).total_seconds()) < 1


@pytest.mark.asyncio
async def test_last_seen_round_trip_persistence(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """last_changed survives a full save → load cycle with tzinfo intact."""
    hass = mock_hass
    staleness_config_data = dict(mock_config_data)
    staleness_config_data[CONF_STALENESS_THRESHOLD] = 10

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=staleness_config_data,
        entry_id="test_round_trip",
        unique_id=f"{DOMAIN}_test_round_trip",
    )
    entry.add_to_hass(hass)

    lc_ts = datetime.now(timezone.utc) - timedelta(hours=3)

    saved: dict = {}

    coord = EntityAvailabilityCoordinator(hass, entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=None)
    coord._store.async_save = AsyncMock(side_effect=lambda d: saved.update(d) or None)

    from custom_components.entity_availability.models import DeviceState

    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        last_changed=lc_ts,
    )

    await coord._async_save_storage()
    assert "binary_sensor.device_a" in saved.get("device_states", {})
    assert saved["device_states"]["binary_sensor.device_a"]["last_changed"] is not None

    # Now reload from what was saved
    coord2 = EntityAvailabilityCoordinator(hass, entry)
    coord2._store = MagicMock()
    coord2._store.async_load = AsyncMock(return_value=saved)
    coord2._store.async_save = AsyncMock()

    await coord2._async_load_storage()

    device = coord2._device_states["binary_sensor.device_a"]
    assert device.last_changed is not None
    assert device.last_changed.tzinfo is not None
    assert abs((device.last_changed - lc_ts).total_seconds()) < 1


@pytest.mark.asyncio
async def test_handle_state_change_records_last_changed(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_handle_state_change captures last_changed from the event new_state."""
    from homeassistant.core import Event, EventOrigin

    from custom_components.entity_availability.models import DeviceState

    hass = mock_hass
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    known_ts = datetime.now(timezone.utc) - timedelta(minutes=45)
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a"
    )

    new_state = State(
        "binary_sensor.device_a",
        STATE_ON,
        {},
        last_changed=known_ts,
        last_updated=known_ts,
    )
    event = Event(
        "state_changed",
        {
            "entity_id": "binary_sensor.device_a",
            "new_state": new_state,
            "old_state": None,
        },
        EventOrigin.local,
    )

    with patch(
        "custom_components.entity_availability.coordinator.async_call_later",
        return_value=lambda: None,
    ):
        coord._handle_state_change(event)

    device = coord._device_states["binary_sensor.device_a"]
    assert device.last_changed is not None
    assert abs((device.last_changed - known_ts).total_seconds()) < 1
    assert device.last_changed.tzinfo is not None
    assert coord._dirty is True


@pytest.mark.asyncio
async def test_load_storage_bad_last_changed_ignored(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Malformed last_changed in storage is silently ignored."""
    hass = mock_hass
    stored_data = {
        "availability": {},
        "suppressed": {},
        "device_states": {
            "binary_sensor.device_a": {
                "is_offline": False,
                "offline_since": None,
                "cooldown_start": None,
                "recently_offline_at": None,
                "last_changed": "not-a-date",
            }
        },
    }
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value=stored_data)
    coord._store.async_save = AsyncMock()

    await coord._async_load_storage()

    device = coord._device_states["binary_sensor.device_a"]
    assert device.last_changed is None


@pytest.mark.asyncio
async def test_handle_state_change_naive_ts_gets_utc(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_handle_state_change adds UTC tzinfo to naive last_changed timestamps."""
    from homeassistant.core import Event, EventOrigin

    from custom_components.entity_availability.models import DeviceState

    hass = mock_hass
    coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    naive_ts = (datetime.now(timezone.utc) - timedelta(minutes=10)).replace(tzinfo=None)
    coord._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a"
    )

    new_state = State(
        "binary_sensor.device_a",
        STATE_ON,
        {},
        last_changed=naive_ts,
        last_updated=naive_ts,
    )
    event = Event(
        "state_changed",
        {
            "entity_id": "binary_sensor.device_a",
            "new_state": new_state,
            "old_state": None,
        },
        EventOrigin.local,
    )

    with patch(
        "custom_components.entity_availability.coordinator.async_call_later",
        return_value=lambda: None,
    ):
        coord._handle_state_change(event)

    device = coord._device_states["binary_sensor.device_a"]
    assert device.last_changed is not None
    assert device.last_changed.tzinfo is not None


@pytest.mark.asyncio
async def test_polling_does_not_overwrite_restored_last_changed(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Polling _async_update_data must not overwrite a last_changed restored from storage."""
    hass = mock_hass
    staleness_config_data = dict(mock_config_data)
    staleness_config_data[CONF_STALENESS_THRESHOLD] = 10

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=staleness_config_data,
        entry_id="test_no_overwrite",
        unique_id=f"{DOMAIN}_test_no_overwrite",
    )
    entry.add_to_hass(hass)

    stored_ts = datetime.now(timezone.utc) - timedelta(hours=2)

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        from custom_components.entity_availability.models import DeviceState

        coord._device_states["binary_sensor.device_a"] = DeviceState(
            entity_id="binary_sensor.device_a",
            last_changed=stored_ts,
        )

        # HA state has boot-time last_changed (reset by restart)
        boot_ts = datetime.now(timezone.utc) - timedelta(minutes=5)
        hass.states.async_set("binary_sensor.device_a", STATE_ON)
        hass.states._states["binary_sensor.device_a"] = State(
            "binary_sensor.device_a",
            STATE_ON,
            {},
            last_changed=boot_ts,
            last_updated=boot_ts,
        )

        await coord._async_update_data()

    device = coord._device_states["binary_sensor.device_a"]
    assert abs((device.last_changed - stored_ts).total_seconds()) < 1


@pytest.mark.asyncio
async def test_restart_scenario_persisted_last_changed_survives(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """End-to-end: event fires → timestamp stored → coordinator restart → polling doesn't overwrite → stale detection uses persisted value."""
    from homeassistant.core import Event, EventOrigin

    from custom_components.entity_availability.models import DeviceState

    hass = mock_hass
    staleness_config_data = dict(mock_config_data)
    staleness_config_data[CONF_STALENESS_THRESHOLD] = 10

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=staleness_config_data,
        entry_id="test_restart_scenario",
        unique_id=f"{DOMAIN}_test_restart_scenario",
    )
    entry.add_to_hass(hass)

    real_ts = datetime.now(timezone.utc) - timedelta(hours=4)
    boot_ts = datetime.now(timezone.utc) - timedelta(minutes=5)

    saved: dict = {}

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        # === Phase 1: entity fires a real state_changed event ===
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._device_states["binary_sensor.device_a"] = DeviceState(
            entity_id="binary_sensor.device_a"
        )

        new_state = State(
            "binary_sensor.device_a",
            STATE_ON,
            {},
            last_changed=real_ts,
            last_updated=real_ts,
        )
        event = Event(
            "state_changed",
            {
                "entity_id": "binary_sensor.device_a",
                "new_state": new_state,
                "old_state": None,
            },
            EventOrigin.local,
        )
        with patch(
            "custom_components.entity_availability.coordinator.async_call_later",
            return_value=lambda: None,
        ):
            coord._handle_state_change(event)

        assert (
            abs(
                (
                    coord._device_states["binary_sensor.device_a"].last_changed
                    - real_ts
                ).total_seconds()
            )
            < 1
        )

    # === Phase 2: save the state ===
    coord2 = EntityAvailabilityCoordinator(hass, entry)
    coord2._store = MagicMock()
    coord2._store.async_load = AsyncMock(return_value=None)
    coord2._store.async_save = AsyncMock(side_effect=lambda d: saved.update(d) or None)
    coord2._device_states["binary_sensor.device_a"] = DeviceState(
        entity_id="binary_sensor.device_a",
        last_changed=real_ts,
    )
    await coord2._async_save_storage()
    assert saved["device_states"]["binary_sensor.device_a"]["last_changed"] is not None

    # === Phase 3: coordinator restarts, restores from storage ===
    coord3 = EntityAvailabilityCoordinator(hass, entry)
    coord3._store = MagicMock()
    coord3._store.async_load = AsyncMock(return_value=saved)
    coord3._store.async_save = AsyncMock()
    await coord3._async_load_storage()

    # === Phase 4: HA has boot-time last_changed (restart reset it) ===
    hass.states.async_set("binary_sensor.device_a", STATE_ON)
    hass.states._states["binary_sensor.device_a"] = State(
        "binary_sensor.device_a",
        STATE_ON,
        {},
        last_changed=boot_ts,
        last_updated=boot_ts,
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        await coord3._async_update_data()

    device = coord3._device_states["binary_sensor.device_a"]
    # Persisted real_ts must survive — not overwritten by boot_ts
    assert abs((device.last_changed - real_ts).total_seconds()) < 1
    # Stale detection must use the real 4-hour-old timestamp → entity is stale
    assert device.is_stale is True


# ---------------------------------------------------------------------------
# Signal strength: _get_signal_level
# ---------------------------------------------------------------------------


async def test_get_signal_level_returns_value_from_map(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_get_signal_level reads dBm from the mapped sensor entity."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "-65", {"unit_of_measurement": "dBm"})

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {
            "sensor": "sensor.device_a_rssi",
            "network_type": "wifi",
        }
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)

    result = coord._get_signal_level("binary_sensor.device_a")
    assert result == -65


async def test_get_signal_level_returns_none_when_no_map(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_get_signal_level returns None when entity has no signal mapping."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    hass = mock_hass
    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {}
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    assert coord._get_signal_level("binary_sensor.device_a") is None


async def test_get_signal_level_returns_none_when_sensor_unavailable(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_get_signal_level returns None when signal sensor state is unavailable."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "unavailable")
    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {
            "sensor": "sensor.device_a_rssi",
            "network_type": "wifi",
        }
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

    assert coord._get_signal_level("binary_sensor.device_a") is None


# ---------------------------------------------------------------------------
# Signal strength: _classify_signal
# ---------------------------------------------------------------------------


async def test_classify_signal_good(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Signal >= good threshold classifies as 'good'."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.x", "network_type": "wifi"}
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)

    # wifi good threshold is -67 dBm
    assert coord._classify_signal("binary_sensor.device_a", -45) == "good"
    assert coord._classify_signal("binary_sensor.device_a", -67) == "good"


async def test_classify_signal_ok(mock_hass: HomeAssistant, mock_config_entry) -> None:
    """Signal between ok and good thresholds classifies as 'ok'."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.x", "network_type": "wifi"}
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)

    # wifi: good=-67, ok=-80 (ok band: -68 to -80)
    assert coord._classify_signal("binary_sensor.device_a", -68) == "ok"
    assert coord._classify_signal("binary_sensor.device_a", -80) == "ok"


async def test_classify_signal_poor(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Signal below ok threshold classifies as 'poor'."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.x", "network_type": "wifi"}
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)

    # wifi: ok=-80, poor is below that
    assert coord._classify_signal("binary_sensor.device_a", -81) == "poor"
    assert coord._classify_signal("binary_sensor.device_a", -90) == "poor"


async def test_classify_signal_poor_hysteresis(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """A 'poor' entity resting near the poor/ok boundary stays poor (de-jitter)."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
        SIGNAL_HYSTERESIS,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.x", "network_type": "wifi"}
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)

    # wifi: ok=-80. -80 alone is 'ok', but a level in the hysteresis band above
    # the boundary must stay 'poor' when the entity was already poor.
    assert coord._classify_signal("binary_sensor.device_a", -80) == "ok"
    assert coord._classify_signal("binary_sensor.device_a", -80, prev="poor") == "poor"
    # Must clear the boundary by SIGNAL_HYSTERESIS to leave 'poor'.
    clear = -80 + SIGNAL_HYSTERESIS
    assert coord._classify_signal("binary_sensor.device_a", clear, prev="poor") == "ok"
    # A prev='poor' entity that reaches 'good' is unaffected by the band.
    assert coord._classify_signal("binary_sensor.device_a", -45, prev="poor") == "good"


async def test_commit_signal_debounce(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_commit_signal debounces the poor<->non-poor boundary (wall-clock).

    Drives the pure gate directly with a constructed DeviceState and an explicit
    ``now``: set the committed quality on device.signal_quality, feed a raw candidate
    + timestamp, assert the returned commit and the resulting device.signal_pending_*
    state. No signal_map needed — the gate never touches it. Time is driven explicitly
    so the test is immune to refresh rate (the whole point of the wall-clock design).
    """
    from datetime import datetime, timedelta, timezone

    from custom_components.entity_availability.const import SIGNAL_DEBOUNCE_SECONDS
    from custom_components.entity_availability.models import DeviceState

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)

    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def at(secs: float) -> datetime:
        return t0 + timedelta(seconds=secs)

    def dev(quality, pending=None, since=None):
        d = DeviceState(entity_id="binary_sensor.device_a")
        d.signal_quality = quality
        d.signal_pending_poor = pending
        d.signal_pending_since = since
        return d

    # 1. seed: no committed quality yet -> candidate commits instantly, pending reset.
    d = dev(None)
    assert coord._commit_signal(d, "poor", t0) == "poor"
    assert d.signal_pending_poor is None and d.signal_pending_since is None

    # 2. no-cross good<->ok: neither side is poor -> commit instant (both directions).
    d = dev("ok")
    assert coord._commit_signal(d, "good", t0) == "good"
    assert d.signal_pending_poor is None and d.signal_pending_since is None
    d = dev("good")
    assert coord._commit_signal(d, "ok", t0) == "ok"
    assert d.signal_pending_poor is None and d.signal_pending_since is None

    # 3. no-cross poor-stays-poor: both poor -> stays poor, pending reset.
    d = dev("poor")
    assert coord._commit_signal(d, "poor", t0) == "poor"
    assert d.signal_pending_poor is None and d.signal_pending_since is None

    # 4. new-pending: good committed, poor candidate -> HOLD good, pending stamped.
    d = dev("good")
    assert coord._commit_signal(d, "poor", t0) == "good"
    assert d.signal_pending_poor is True and d.signal_pending_since == t0

    # 5. confirm-after-threshold: a poor crossing held < threshold stays good; once
    #    it has persisted >= SIGNAL_DEBOUNCE_SECONDS of real time it commits poor —
    #    regardless of how many refreshes landed in between (here just two).
    d = dev("good")
    assert coord._commit_signal(d, "poor", t0) == "good"  # arm at t0
    assert d.signal_pending_since == t0
    assert coord._commit_signal(d, "poor", at(1)) == "good"  # 1s later: still held
    assert (
        coord._commit_signal(d, "poor", at(SIGNAL_DEBOUNCE_SECONDS)) == "poor"
    )  # threshold reached: commit
    assert d.signal_pending_poor is None and d.signal_pending_since is None

    # 5b. push-storm cannot shortcut the wall clock: many refreshes inside the window
    #     all hold; only elapsed real time commits. This is the bug the design fixes.
    d = dev("good")
    assert coord._commit_signal(d, "poor", t0) == "good"
    for ms in range(1, 50):  # 49 rapid refreshes over < 1s
        assert coord._commit_signal(d, "poor", at(ms / 100)) == "good"
    assert d.signal_quality == "good"  # never committed on count alone

    # 6. reversal: poor crossing armed, then revert to good before threshold ->
    #    no-cross branch commits good, pending reset, no stuck state.
    d = dev("good")
    assert coord._commit_signal(d, "poor", t0) == "good"  # arm pending=poor
    assert d.signal_pending_since == t0
    assert coord._commit_signal(d, "good", at(5)) == "good"  # revert: commit good
    assert d.signal_pending_poor is None and d.signal_pending_since is None

    # 7. flap: alternating poor/good against committed 'good', each edge seconds apart
    #    (push-driven), never holds the threshold -> stays 'good' throughout. This is
    #    the real-world prod flap (poor stretches of 2-12s).
    d = dev("good")
    for i, candidate in enumerate(("poor", "good", "poor", "good", "poor", "good")):
        assert coord._commit_signal(d, candidate, at(i * 3)) == "good"
    assert d.signal_quality == "good"

    # 8. clock jump backward: a crossing armed at t0, then a later refresh whose `now`
    #    is BEFORE t0 (NTP correction / restart) -> elapsed negative. Must not strand
    #    the pending forever nor shortcut later: it re-stamps and keeps holding, and a
    #    full threshold measured from the re-stamp then commits normally.
    d = dev("good")
    assert coord._commit_signal(d, "poor", at(100)) == "good"  # arm at t0+100s
    assert d.signal_pending_since == at(100)
    assert coord._commit_signal(d, "poor", at(10)) == "good"  # clock jumped back: hold
    assert d.signal_pending_since == at(10)  # re-stamped to the new (earlier) now
    assert (
        coord._commit_signal(d, "poor", at(10 + SIGNAL_DEBOUNCE_SECONDS)) == "poor"
    )  # threshold from the re-stamp: commits
    assert d.signal_pending_poor is None and d.signal_pending_since is None


async def test_classify_signal_zwave_thresholds(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Z-Wave uses its own (lower) thresholds."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.x", "network_type": "zwave"}
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)

    # zwave: good=-70, ok=-85
    assert coord._classify_signal("binary_sensor.device_a", -72) == "ok"
    assert coord._classify_signal("binary_sensor.device_a", -86) == "poor"


async def test_battery_hysteresis_band_stays_low_then_clears(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Once low, battery stays flagged inside the dead-band (regression: write-amp).

    Default threshold=20, BATTERY_HYSTERESIS=3 → band is [20, 23). A level resting
    in the band must NOT flip is_low_battery (and its recorded count) each poll; the
    flag only clears at threshold+HYSTERESIS. Guards the exact `<`/`<=` boundary the
    write-amp fix is named for — a regression here would pass line/branch coverage.
    """
    from custom_components.entity_availability.const import BATTERY_HYSTERESIS

    hass = mock_hass
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)

        async def _poll_level(level: int) -> bool:
            hass.states.async_set(
                "binary_sensor.device_a",
                STATE_ON,
                {"friendly_name": "Device A", "battery_level": level},
            )
            coord._last_update = None
            await coord._async_update_data()
            return coord.device_states["binary_sensor.device_a"].is_low_battery

        threshold = coord._battery_threshold
        # Below threshold → flagged.
        assert await _poll_level(threshold - 5) is True
        # Rises into the dead-band [threshold, threshold+HYSTERESIS) → STAYS flagged.
        assert await _poll_level(threshold + 1) is True
        assert await _poll_level(threshold + BATTERY_HYSTERESIS - 1) is True
        # Clears the band exactly at threshold+HYSTERESIS → flag drops.
        assert await _poll_level(threshold + BATTERY_HYSTERESIS) is False


async def test_staleness_hysteresis_band_stays_stale_then_clears(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """Once stale, entity stays flagged inside the dead-band until it clears it.

    threshold=10min, STALENESS_HYSTERESIS=1 → exit at 9min. An entity aging in the
    band must not flip is_stale (and its recorded count) each poll. The band is
    capped at threshold/2 so a freshly-recovered (age≈0) entity is never trapped.
    """
    hass = mock_hass

    from custom_components.entity_availability.const import (
        CONF_STALENESS_THRESHOLD,
        CONF_STALENESS_USE_LAST_UPDATED,
    )

    # use_last_updated=True so age is driven by state.last_updated, which this test
    # sets each poll (device.last_changed is seeded once and would not re-age).
    sdata = dict(mock_config_data)
    sdata[CONF_STALENESS_THRESHOLD] = 10
    sdata[CONF_STALENESS_USE_LAST_UPDATED] = True
    stale_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=sdata,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, stale_entry)

        async def _poll_age(minutes: float) -> bool:
            ts = datetime.now(timezone.utc) - timedelta(minutes=minutes)
            hass.states._states["binary_sensor.device_a"] = State(
                "binary_sensor.device_a",
                STATE_ON,
                {"friendly_name": "Device A", "battery_level": 80},
                last_changed=ts,
                last_updated=ts,
            )
            coord._last_update = None
            await coord._async_update_data()
            return coord.device_states["binary_sensor.device_a"].is_stale

        # Older than threshold → stale.
        assert await _poll_age(15) is True
        # Ages back into the band (below 10min, above the 9min exit) → STAYS stale.
        assert await _poll_age(9.5) is True
        # Clears the exit threshold (≤9min) → flag drops.
        assert await _poll_age(8) is False
        # A freshly-recovered entity (age≈0) is never trapped by the band.
        assert await _poll_age(0) is False


async def test_classify_signal_unknown_network_type_falls_back_to_generic(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Unknown network type falls back to generic thresholds."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.x", "network_type": "notreal"}
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)

    # generic: good=-60, ok=-80
    assert coord._classify_signal("binary_sensor.device_a", -55) == "good"
    assert coord._classify_signal("binary_sensor.device_a", -75) == "ok"
    assert coord._classify_signal("binary_sensor.device_a", -85) == "poor"


# ---------------------------------------------------------------------------
# Signal strength: per-tick update sets device state fields
# ---------------------------------------------------------------------------


async def test_signal_level_and_quality_set_on_update(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Coordinator sets signal_level and signal_quality on device state each tick."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "-75")

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {
            "sensor": "sensor.device_a_rssi",
            "network_type": "wifi",
        }
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.signal_level == -75
    # wifi poor threshold is -80 dBm; -75 > -80 → ok
    assert device_a.signal_quality == "ok"


async def test_signal_disabled_does_not_set_signal_fields(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """When signal_enabled=False, signal_level and signal_quality remain None."""
    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "-45")

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.signal_level is None
    assert device_a.signal_quality is None


# ---------------------------------------------------------------------------
# Signal strength: EVENT_POOR_SIGNAL / EVENT_SIGNAL_OK transitions
# ---------------------------------------------------------------------------


async def test_bus_events_poor_signal_transition(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """EVENT_POOR_SIGNAL fires when signal drops to poor; EVENT_SIGNAL_OK on recovery."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
        EVENT_POOR_SIGNAL,
        EVENT_SIGNAL_OK,
        SIGNAL_DEBOUNCE_SECONDS,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "-45")  # good initially

    poor_events: list = []
    ok_events: list = []
    hass.bus.async_listen(EVENT_POOR_SIGNAL, lambda e: poor_events.append(e))
    hass.bus.async_listen(EVENT_SIGNAL_OK, lambda e: ok_events.append(e))

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {
            "sensor": "sensor.device_a_rssi",
            "network_type": "wifi",
        }
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()
        await hass.async_block_till_done()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.signal_quality == "good"
    assert poor_events == []

    # Drop to poor signal. Debounce holds the poor<->non-poor cross until it has
    # persisted SIGNAL_DEBOUNCE_SECONDS of WALL-CLOCK time — the first refresh after
    # the drop keeps the committed 'good' and fires NO event (anti-flap guard: a
    # short -85 blip must not fire), no matter how many refreshes land meanwhile.
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    hass.states.async_set("sensor.device_a_rssi", "-85")
    with (
        freeze_time(t0),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        await coord._async_update_data()
        await hass.async_block_till_done()

    assert device_a.signal_quality == "good"  # held, not yet committed
    assert poor_events == []  # no spurious fire on the first poor refresh

    # A refresh 1s later (e.g. a push) still inside the window: still held, no fire.
    with (
        freeze_time(t0 + timedelta(seconds=1)),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        await coord._async_update_data()
        await hass.async_block_till_done()

    assert device_a.signal_quality == "good"
    assert poor_events == []

    # Once the cross has persisted >= SIGNAL_DEBOUNCE_SECONDS: commits 'poor', fires once.
    with (
        freeze_time(t0 + timedelta(seconds=SIGNAL_DEBOUNCE_SECONDS)),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        await coord._async_update_data()
        await hass.async_block_till_done()

    assert device_a.signal_quality == "poor"
    assert len(poor_events) == 1
    assert poor_events[0].data["entity_id"] == "binary_sensor.device_a"
    assert poor_events[0].data["signal_level"] == -85
    assert poor_events[0].data["signal_quality"] == "poor"
    assert ok_events == []

    # Recover to good signal. Leaving 'poor' is also a boundary cross → held until it
    # has persisted the threshold: first refresh holds 'poor' + no signal_ok, a refresh
    # past the threshold commits 'good' + fires once.
    t1 = t0 + timedelta(seconds=SIGNAL_DEBOUNCE_SECONDS)
    hass.states.async_set("sensor.device_a_rssi", "-45")
    with (
        freeze_time(t1),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        await coord._async_update_data()
        await hass.async_block_till_done()

    assert device_a.signal_quality == "poor"  # held
    assert ok_events == []

    with (
        freeze_time(t1 + timedelta(seconds=SIGNAL_DEBOUNCE_SECONDS)),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        await coord._async_update_data()
        await hass.async_block_till_done()

    assert device_a.signal_quality == "good"
    assert len(ok_events) == 1
    assert ok_events[0].data["entity_id"] == "binary_sensor.device_a"


async def test_poor_signal_non_essential_entity_no_essential_event(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Poor signal on NE entity does not appear in _poor_signal_entity_ids (essential only)."""
    from custom_components.entity_availability.const import (
        CONF_NON_ESSENTIAL_ENTITIES,
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_c_rssi", "-90")

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_NON_ESSENTIAL_ENTITIES] = ["binary_sensor.device_c"]
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_c": {
            "sensor": "sensor.device_c_rssi",
            "network_type": "wifi",
        }
    }
    mock_config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, mock_config_entry)
        coord._last_update = None
        await coord._async_update_data()

    assert "binary_sensor.device_c" not in coord._poor_signal_entity_ids()
    # But it IS poor signal in device state
    assert coord.device_states["binary_sensor.device_c"].signal_quality == "poor"


async def test_get_signal_level_empty_sensor_string(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_get_signal_level returns None when sensor key is empty string."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "", "network_type": "wifi"}
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)

    assert coord._get_signal_level("binary_sensor.device_a") is None


async def test_get_signal_level_unparseable_state(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_get_signal_level returns None when sensor state is not numeric."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "bad_value")

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {
            "sensor": "sensor.device_a_rssi",
            "network_type": "wifi",
        }
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)

    assert coord._get_signal_level("binary_sensor.device_a") is None


async def test_poor_signal_suppressed_entity_no_poor_signal_event(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Poor signal on suppressed entity fires no EVENT_POOR_SIGNAL and excluded from IDs."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
        EVENT_POOR_SIGNAL,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "-85")

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {
            "sensor": "sensor.device_a_rssi",
            "network_type": "wifi",
        }
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    poor_events: list = []
    hass.bus.async_listen(EVENT_POOR_SIGNAL, lambda e: poor_events.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        # Suppress device_a before first update
        coord.suppress_entity("binary_sensor.device_a")
        await coord._async_update_data()
        await hass.async_block_till_done()

    # Suppressed entity: no event, not in IDs list, signal not processed (whole tick skipped)
    assert poor_events == []
    assert "binary_sensor.device_a" not in coord._poor_signal_entity_ids()
    # Suppressed → entire tick block skipped → signal_quality stays None
    assert coord.device_states["binary_sensor.device_a"].signal_quality is None


async def test_prev_signal_poor_persists_while_suppressed(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_prev_signal_poor stays True while suppressed; no duplicate event on unsuppress."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
        EVENT_POOR_SIGNAL,
        SIGNAL_DEBOUNCE_SECONDS,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "-45")  # good initially

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {
            "sensor": "sensor.device_a_rssi",
            "network_type": "wifi",
        }
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    poor_events: list = []
    hass.bus.async_listen(EVENT_POOR_SIGNAL, lambda e: poor_events.append(e))

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        # First tick: good signal
        await coord._async_update_data()
        await hass.async_block_till_done()
        assert poor_events == []

        # Signal drops to poor, suppress simultaneously
        hass.states.async_set("sensor.device_a_rssi", "-85")
        coord.suppress_entity("binary_sensor.device_a")
        await coord._async_update_data()
        await hass.async_block_till_done()
        # Suppressed → not in poor_signal_entity_ids, no event
        assert poor_events == []

        # Unsuppress — signal still poor; _prev_signal_poor=False (skipped while
        # suppressed) so EVENT_POOR_SIGNAL fires once the poor cross is confirmed.
        # Signal was never classified while suppressed (the suppressed branch
        # `continue`s before the signal block), so device.signal_quality is still the
        # seeded 'good' and the debounce sees a fresh good->poor cross: the first
        # refresh holds, a refresh past SIGNAL_DEBOUNCE_SECONDS commits + fires.
        t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        coord.unsuppress_entity("binary_sensor.device_a")
        with freeze_time(t0):
            await coord._async_update_data()
            await hass.async_block_till_done()
        # First refresh post-unsuppress: cross held, no event yet (anti-flap).
        assert coord.device_states["binary_sensor.device_a"].signal_quality == "good"
        assert poor_events == []

        # A refresh past the debounce threshold, still poor: commits + fires exactly
        # once (was_poor=False while suppressed + confirmed signal_poor=True → single
        # event, no duplicate).
        with freeze_time(t0 + timedelta(seconds=SIGNAL_DEBOUNCE_SECONDS)):
            await coord._async_update_data()
            await hass.async_block_till_done()
        assert coord.device_states["binary_sensor.device_a"].signal_quality == "poor"
        assert len(poor_events) == 1
        assert poor_events[0].data["entity_id"] == "binary_sensor.device_a"


async def test_new_entity_in_signal_enabled_group_gets_no_prefill(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """New entity added to a signal-enabled group has no pre-fill in signal_map."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    hass = mock_hass
    # Existing signal map only covers device_a; device_b is new
    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.a_rssi", "network_type": "wifi"}
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()

    # device_b has no mapping → signal_level, signal_quality, signal_unit all None
    device_b = coord.device_states.get("binary_sensor.device_b")
    assert device_b is not None
    assert device_b.signal_level is None
    assert device_b.signal_quality is None
    assert device_b.signal_unit is None


async def test_signal_level_cleared_when_sensor_becomes_unavailable(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """signal_level resets to None when signal sensor goes unavailable (no stale value kept)."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    hass = mock_hass
    hass.states.async_set("sensor.device_a_rssi", "-45")  # good signal

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {
            "sensor": "sensor.device_a_rssi",
            "network_type": "wifi",
        }
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        await coord._async_update_data()

    device_a = coord.device_states["binary_sensor.device_a"]
    assert device_a.signal_level == -45
    assert device_a.signal_quality == "good"

    # Sensor goes unavailable — level must be cleared, not kept stale
    hass.states.async_set("sensor.device_a_rssi", "unavailable")
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        await coord._async_update_data()

    assert device_a.signal_level is None
    assert device_a.signal_quality is None


async def test_ok_signal_entity_ids_returns_ok_essential(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_ok_signal_entity_ids returns essential non-suppressed entities with ok signal."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )
    from custom_components.entity_availability.models import DeviceState

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {}
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)

    coord._device_states["sensor.a"] = DeviceState(
        entity_id="sensor.a", signal_quality="ok"
    )
    coord._device_states["sensor.b"] = DeviceState(
        entity_id="sensor.b", signal_quality="poor"
    )
    coord._device_states["sensor.c"] = DeviceState(
        entity_id="sensor.c", signal_quality="ok", is_non_essential=True
    )
    coord._device_states["sensor.d"] = DeviceState(
        entity_id="sensor.d", signal_quality="ok", is_suppressed=True
    )

    result = coord._ok_signal_entity_ids()
    assert result == ["sensor.a"]


async def test_classify_signal_percent_network_type(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """percent network type uses positive integer thresholds (good=70, ok=40)."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.x", "network_type": "percent"}
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)

    # percent: good >= 70, ok >= 40, poor < 40
    assert coord._classify_signal("binary_sensor.device_a", 75) == "good"
    assert coord._classify_signal("binary_sensor.device_a", 70) == "good"
    assert coord._classify_signal("binary_sensor.device_a", 55) == "ok"
    assert coord._classify_signal("binary_sensor.device_a", 40) == "ok"
    assert coord._classify_signal("binary_sensor.device_a", 39) == "poor"
    assert coord._classify_signal("binary_sensor.device_a", 0) == "poor"


def test_setup_state_listeners_includes_signal_sensors(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """When signal_enabled, signal sensor IDs are added to the tracked entity list."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = {
        "binary_sensor.device_a": {"sensor": "sensor.a_rssi", "network_type": "wifi"},
        "binary_sensor.device_b": {
            "sensor": "sensor.b_rssi",
            "network_type": "zigbee_lqi",
        },
    }
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)

    tracked_ids = []

    def capture_track(hass, entity_ids, callback):
        tracked_ids.extend(entity_ids)
        return lambda: None

    with patch(
        "custom_components.entity_availability.coordinator.async_track_state_change_event",
        side_effect=capture_track,
    ):
        coord._setup_state_listeners()

    assert "sensor.a_rssi" in tracked_ids
    assert "sensor.b_rssi" in tracked_ids
    # Original entities still tracked
    assert "binary_sensor.device_a" in tracked_ids


# ---------------------------------------------------------------------------
# Collapse provenance: _get_battery_source / _get_signal_source / _signal_unit_of
# ---------------------------------------------------------------------------


def _source_coord(hass, mock_config_data, entry_id, extra):
    """Build a coordinator with mock_config_data merged with `extra` overrides."""
    data = dict(mock_config_data)
    data.update(extra)
    entry = MockConfigEntry(
        version=1, domain=DOMAIN, title="Test Group", data=data, entry_id=entry_id
    )
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        return EntityAvailabilityCoordinator(hass, entry)


def test_get_battery_source_own_state_device_class(mock_hass, mock_config_data):
    """Own state device_class=battery (auto-detect) -> returns its own entity_id."""
    mock_hass.states.async_set("sensor.own_bat", "55", {"device_class": "battery"})
    coord = _source_coord(mock_hass, mock_config_data, "bs_own", {})
    assert coord._get_battery_source("sensor.own_bat") == "sensor.own_bat"


def test_get_battery_source_explicit_map(mock_hass, mock_config_data):
    """Explicit battery map -> the mapped sensor id."""
    from custom_components.entity_availability.const import CONF_BATTERY_ENTITY_MAP

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "bs_map",
        {CONF_BATTERY_ENTITY_MAP: {"binary_sensor.device_a": "sensor.mapped_bat"}},
    )
    assert coord._get_battery_source("binary_sensor.device_a") == "sensor.mapped_bat"


def test_get_battery_source_empty_map_value_is_none(mock_hass, mock_config_data):
    """A falsy (empty-string) map value -> None (no known source)."""
    from custom_components.entity_availability.const import CONF_BATTERY_ENTITY_MAP

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "bs_empty",
        {CONF_BATTERY_ENTITY_MAP: {"binary_sensor.device_a": ""}},
    )
    assert coord._get_battery_source("binary_sensor.device_a") is None


def test_get_battery_source_not_in_map_is_none(mock_hass, mock_config_data):
    """Entity absent from a non-empty map and no own battery state -> None."""
    from custom_components.entity_availability.const import CONF_BATTERY_ENTITY_MAP

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "bs_absent",
        {CONF_BATTERY_ENTITY_MAP: {"binary_sensor.other": "sensor.other_bat"}},
    )
    assert coord._get_battery_source("binary_sensor.device_a") is None


def test_get_battery_source_own_attribute(mock_hass, mock_config_data):
    """Entity carrying a battery_level ATTRIBUTE (not device_class) -> its own id.

    Mirrors _get_battery_level's attribute branch. Without this, two attribute-battery
    entities on one device both read None and wrongly merge into one row.
    """
    mock_hass.states.async_set("sensor.attr_a", "on", {"battery_level": 40})
    mock_hass.states.async_set("sensor.attr_b", "on", {"battery": 12})
    coord = _source_coord(mock_hass, mock_config_data, "bs_attr", {})
    assert coord._get_battery_source("sensor.attr_a") == "sensor.attr_a"
    assert coord._get_battery_source("sensor.attr_b") == "sensor.attr_b"


def test_get_battery_source_device_class_unavailable_is_sticky(
    mock_hass, mock_config_data
):
    """A device_class=battery entity blipping unavailable still reports its own id.

    Provenance must not gate on live availability (unlike the value path) — a source
    flipping to None mid-blip would wildcard-merge the row and flap its identity.
    """
    mock_hass.states.async_set(
        "sensor.own_bat", "unavailable", {"device_class": "battery"}
    )
    coord = _source_coord(mock_hass, mock_config_data, "bs_blip", {})
    assert coord._get_battery_source("sensor.own_bat") == "sensor.own_bat"


def test_get_battery_source_map_beats_own_device_class(mock_hass, mock_config_data):
    """Explicit map wins over own device_class=battery — source mirrors the value.

    The entity reports its own battery (device_class=battery) AND is mapped to a
    different sensor. The map must win for the SOURCE too, in lockstep with
    _get_battery_level, so provenance names the sensor the value actually came from.
    """
    from custom_components.entity_availability.const import CONF_BATTERY_ENTITY_MAP

    mock_hass.states.async_set("sensor.own_bat", "55", {"device_class": "battery"})
    mock_hass.states.async_set("sensor.mapped_bat", "10")
    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "bs_map_wins",
        {CONF_BATTERY_ENTITY_MAP: {"sensor.own_bat": "sensor.mapped_bat"}},
    )
    assert coord._get_battery_source("sensor.own_bat") == "sensor.mapped_bat"


def test_get_battery_source_registry_sibling(mock_hass, mock_config_data):
    """A device_class=battery sibling on the same device -> that sibling's id."""
    mock_self = MagicMock()
    mock_self.entity_id = "binary_sensor.device_a"
    mock_self.original_device_class = None
    mock_self.device_class = None
    mock_sib = MagicMock()
    mock_sib.entity_id = "sensor.device_a_battery_level"
    mock_sib.original_device_class = "battery"
    mock_sib.device_class = "battery"
    mock_reg_entry = MagicMock()
    mock_reg_entry.device_id = "dev_a"

    coord = _source_coord(mock_hass, mock_config_data, "bs_sibling", {})
    with (
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
        patch(
            "custom_components.entity_availability.coordinator.er.async_entries_for_device"
        ) as mock_entries,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = mock_reg_entry
        mock_er.return_value = mock_ent_reg
        mock_entries.return_value = [mock_self, mock_sib]
        # No own state, not in map, no attribute -> falls through to the sibling.
        assert (
            coord._get_battery_source("binary_sensor.device_a")
            == "sensor.device_a_battery_level"
        )


def test_get_battery_source_guessed_naming_convention(mock_hass, mock_config_data):
    """No map/attr/sibling but a `sensor.<slug>_battery` exists -> the guessed id."""
    mock_hass.states.async_set("sensor.thing_battery", "80")
    coord = _source_coord(mock_hass, mock_config_data, "bs_guess", {})
    with (
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
        patch(
            "custom_components.entity_availability.coordinator.er.async_entries_for_device"
        ) as mock_entries,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = None  # no registry entry -> no sibling
        mock_er.return_value = mock_ent_reg
        mock_entries.return_value = []
        assert coord._get_battery_source("sensor.thing") == "sensor.thing_battery"


def test_get_battery_source_all_branches_exhausted_is_none(mock_hass, mock_config_data):
    """No own state, no map, no attribute, no sibling, no guessed entity -> None."""
    coord = _source_coord(mock_hass, mock_config_data, "bs_none", {})
    with (
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = None
        mock_er.return_value = mock_ent_reg
        assert coord._get_battery_source("sensor.nothing") is None


async def test_battery_level_zero_attribute_returns_own_not_sibling(
    mock_hass: HomeAssistant, mock_config_data
) -> None:
    """A real 0% attribute reading must win over a sibling — not fall through.

    `battery_level: 0` is falsy; the value path uses `is not None`, so a dead battery
    reports its own 0 rather than silently reading a device_class sibling at a healthy
    level. Regression guard for the `or`->`is not None` fix.
    """
    hass = mock_hass
    hass.states.async_set(
        "binary_sensor.device_a",
        STATE_ON,
        {"friendly_name": "Device A", "battery_level": 0},
    )
    coord = _source_coord(mock_hass, mock_config_data, "bs_zero", {})
    with patch.object(
        coord, "_battery_sibling_of", return_value="sensor.device_a_battery"
    ) as mock_sib:
        assert coord._get_battery_level("binary_sensor.device_a") == 0
        # 0 is a real level from the attribute branch -> sibling lookup never reached.
        mock_sib.assert_not_called()


def test_battery_sibling_of_require_usable_skips_unusable_first(
    mock_hass, mock_config_data
):
    """require_usable_state=True skips a sibling with no usable state, returns the next.

    Value path (_get_battery_from_device_registry) uses this: a first battery sibling
    that is unavailable must be skipped so the level comes from the next usable sibling.
    """
    mock_hass.states.async_set("sensor.bat_down", "unavailable")
    mock_hass.states.async_set("sensor.bat_up", "77")
    mock_self = MagicMock()
    mock_self.entity_id = "binary_sensor.device_a"
    mock_self.original_device_class = None
    mock_self.device_class = None
    mock_down = MagicMock()
    mock_down.entity_id = "sensor.bat_down"
    mock_down.original_device_class = "battery"
    mock_down.device_class = "battery"
    mock_up = MagicMock()
    mock_up.entity_id = "sensor.bat_up"
    mock_up.original_device_class = "battery"
    mock_up.device_class = "battery"
    mock_reg_entry = MagicMock()
    mock_reg_entry.device_id = "dev_a"

    coord = _source_coord(mock_hass, mock_config_data, "bs_skip", {})
    with (
        patch(
            "custom_components.entity_availability.coordinator.er.async_get"
        ) as mock_er,
        patch(
            "custom_components.entity_availability.coordinator.er.async_entries_for_device"
        ) as mock_entries,
    ):
        mock_ent_reg = MagicMock()
        mock_ent_reg.async_get.return_value = mock_reg_entry
        mock_er.return_value = mock_ent_reg
        mock_entries.return_value = [mock_self, mock_down, mock_up]
        # Usable-gated: skips the unavailable first sibling, returns the live one.
        assert (
            coord._battery_sibling_of(
                "binary_sensor.device_a", require_usable_state=True
            )
            == "sensor.bat_up"
        )
        # Value path resolves the level from that usable sibling.
        assert coord._get_battery_from_device_registry("binary_sensor.device_a") == 77
        # Provenance (blind) names the FIRST sibling, usable or not — sticky.
        assert coord._battery_sibling_of("binary_sensor.device_a") == "sensor.bat_down"


async def test_battery_source_none_when_threshold_zero(mock_hass, mock_config_data):
    """battery_threshold==0 -> the build loop leaves battery_source None."""
    from custom_components.entity_availability.const import (
        CONF_BATTERY_ENTITY_MAP,
        CONF_BATTERY_THRESHOLD,
    )

    mock_hass.states.async_set("sensor.own_bat2", "55", {"device_class": "battery"})
    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "bs_thresh0",
        {
            CONF_BATTERY_THRESHOLD: 0,
            CONF_ENTITIES: ["sensor.own_bat2"],
            CONF_BATTERY_ENTITY_MAP: {"sensor.own_bat2": "sensor.mapped_bat"},
        },
    )
    coord._last_update = None
    await coord._async_update_data()
    # Even though _get_battery_source WOULD return a source, threshold 0 forces None.
    assert coord.device_states["sensor.own_bat2"].battery_source is None


def test_get_signal_source_disabled_is_none(mock_hass, mock_config_data):
    """Signal disabled -> None."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "ss_disabled",
        {
            CONF_SIGNAL_ENABLED: False,
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.device_a": {"sensor": "sensor.rssi"}
            },
        },
    )
    assert coord._get_signal_source("binary_sensor.device_a") is None


def test_get_signal_source_no_mapping_is_none(mock_hass, mock_config_data):
    """Signal enabled but entity has no mapping -> None."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "ss_nomap",
        {CONF_SIGNAL_ENABLED: True, CONF_SIGNAL_ENTITY_MAP: {}},
    )
    assert coord._get_signal_source("binary_sensor.device_a") is None


def test_get_signal_source_empty_sensor_is_none(mock_hass, mock_config_data):
    """Mapping present but sensor field empty -> None."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "ss_emptysensor",
        {
            CONF_SIGNAL_ENABLED: True,
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.device_a": {"sensor": "", "network_type": "wifi"}
            },
        },
    )
    assert coord._get_signal_source("binary_sensor.device_a") is None


def test_get_signal_source_mapped(mock_hass, mock_config_data):
    """Mapped sensor -> its id."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "ss_mapped",
        {
            CONF_SIGNAL_ENABLED: True,
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.device_a": {
                    "sensor": "sensor.a_rssi",
                    "network_type": "wifi",
                }
            },
        },
    )
    assert coord._get_signal_source("binary_sensor.device_a") == "sensor.a_rssi"


def test_signal_unit_disabled_is_none(mock_hass, mock_config_data):
    """_signal_unit_of returns None when signal disabled."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "su_disabled",
        {
            CONF_SIGNAL_ENABLED: False,
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.device_a": {"sensor": "sensor.rssi"}
            },
        },
    )
    assert coord._signal_unit_of("binary_sensor.device_a") is None


def test_signal_unit_no_mapping_is_none(mock_hass, mock_config_data):
    """_signal_unit_of returns None when entity has no mapping."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "su_nomap",
        {CONF_SIGNAL_ENABLED: True, CONF_SIGNAL_ENTITY_MAP: {}},
    )
    assert coord._signal_unit_of("binary_sensor.device_a") is None


def test_signal_unit_mapped_network_type(mock_hass, mock_config_data):
    """_signal_unit_of returns the network type's unit (dBm for wifi)."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "su_wifi",
        {
            CONF_SIGNAL_ENABLED: True,
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.device_a": {
                    "sensor": "sensor.a_rssi",
                    "network_type": "wifi",
                }
            },
        },
    )
    assert coord._signal_unit_of("binary_sensor.device_a") == "dBm"


def test_signal_unit_generic_fallback(mock_hass, mock_config_data):
    """Mapping without network_type -> generic fallback unit (dBm)."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    coord = _source_coord(
        mock_hass,
        mock_config_data,
        "su_generic",
        {
            CONF_SIGNAL_ENABLED: True,
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.device_a": {"sensor": "sensor.a_rssi"}
            },
        },
    )
    # No network_type key -> "generic" -> dBm.
    assert coord._signal_unit_of("binary_sensor.device_a") == "dBm"


async def test_build_loop_suppressed_sibling_carries_source_and_merges(mock_hass):
    """Build loop computes battery_source/signal_source for a SUPPRESSED same-device
    sibling too (sources set ABOVE the suppressed continue), so it still merges with
    its unsuppressed twin under source-based collapse."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    from custom_components.entity_availability.const import (
        CONF_BAD_STATES,
        CONF_BATTERY_ENTITY_MAP,
        CONF_COLLAPSE_DEVICES,
        CONF_GROUP_NAME,
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
        CONF_USE_DEVICE_NAMES,
    )

    hass = mock_hass
    # Register two entities on ONE physical device.
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    reg_entry = MockConfigEntry(domain=DOMAIN, entry_id="bl_reg", title="BL")
    reg_entry.add_to_hass(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id="bl_reg",
        identifiers={(DOMAIN, "bl_dev")},
        name="BL Device",
    )
    for obj in ("bl_up", "bl_sup"):
        e = ent_reg.async_get_or_create(
            "binary_sensor", "test", obj, suggested_object_id=obj
        )
        ent_reg.async_update_entity(e.entity_id, device_id=device.id)

    hass.states.async_set("binary_sensor.bl_up", STATE_ON, {"friendly_name": "Up"})
    hass.states.async_set("binary_sensor.bl_sup", STATE_ON, {"friendly_name": "Sup"})
    hass.states.async_set("sensor.bl_rssi", "-70", {"unit_of_measurement": "dBm"})
    hass.states.async_set("sensor.bl_bat", "80", {"device_class": "battery"})

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="BL Group",
        entry_id="bl_group",
        data={
            CONF_GROUP_NAME: "BL Group",
            CONF_ENTITIES: ["binary_sensor.bl_up", "binary_sensor.bl_sup"],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_BATTERY_THRESHOLD: DEFAULT_BATTERY_THRESHOLD,
            CONF_COLLAPSE_DEVICES: True,
            CONF_USE_DEVICE_NAMES: True,
            CONF_BATTERY_ENTITY_MAP: {
                "binary_sensor.bl_up": "sensor.bl_bat",
                "binary_sensor.bl_sup": "sensor.bl_bat",
            },
            CONF_SIGNAL_ENABLED: True,
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.bl_up": {
                    "sensor": "sensor.bl_rssi",
                    "network_type": "wifi",
                },
                "binary_sensor.bl_sup": {
                    "sensor": "sensor.bl_rssi",
                    "network_type": "wifi",
                },
            },
        },
    )
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(hass, entry)
        coord._last_update = None
        # Suppress the sibling BEFORE the refresh so the build loop hits the
        # suppressed continue for it.
        coord.suppress_entity("binary_sensor.bl_sup")
        await coord._async_update_data()

    sup = coord.device_states["binary_sensor.bl_sup"]
    up = coord.device_states["binary_sensor.bl_up"]
    # Suppressed sibling still carries its computed sources (set above the continue).
    assert sup.is_suppressed is True
    assert sup.battery_source == "sensor.bl_bat"
    assert sup.signal_source == "sensor.bl_rssi"
    assert sup.signal_unit == "dBm"
    assert up.battery_source == "sensor.bl_bat"
    assert up.signal_source == "sensor.bl_rssi"
    # Same sources -> the pair collapses to ONE device row.
    from custom_components.entity_availability.helpers import (
        collapse_representatives,
    )

    rep = collapse_representatives(hass, coord.device_states)
    assert len(set(rep.values())) == 1


# ---------------------------------------------------------------------------
# Retention: _retention_seconds math + save-path window/orphan filtering
# ---------------------------------------------------------------------------


def _entry_with_windows(mock_config_data, windows):
    """MockConfigEntry whose availability_windows is `windows`."""
    from custom_components.entity_availability.const import (
        CONF_AVAILABILITY_WINDOWS,
        DOMAIN,
    )

    data = dict(mock_config_data)
    data[CONF_AVAILABILITY_WINDOWS] = windows
    return MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="test_entry_id",
        unique_id=f"{DOMAIN}_test_group",
    )


def _make_coord(hass, entry):
    """Construct a coordinator with load/save patched out (unit-level)."""
    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_load_storage", new_callable=AsyncMock
        ),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        return EntityAvailabilityCoordinator(hass, entry)


class TestRetentionSeconds:
    """_retention_seconds = longest selected window (today=25h) + 15min margin."""

    def test_empty_windows_zero(self, hass: HomeAssistant, mock_config_data) -> None:
        coord = _make_coord(hass, _entry_with_windows(mock_config_data, []))
        assert coord._retention_seconds() == 0

    def test_today_only_is_25h_plus_margin(
        self, hass: HomeAssistant, mock_config_data
    ) -> None:
        from custom_components.entity_availability.const import BUCKET_INTERVAL

        coord = _make_coord(hass, _entry_with_windows(mock_config_data, ["today"]))
        assert coord._retention_seconds() == 25 * 3600 + BUCKET_INTERVAL * 3

    def test_24h_only_is_24h_plus_margin(
        self, hass: HomeAssistant, mock_config_data
    ) -> None:
        from custom_components.entity_availability.const import BUCKET_INTERVAL

        coord = _make_coord(hass, _entry_with_windows(mock_config_data, ["24h"]))
        assert coord._retention_seconds() == 24 * 3600 + BUCKET_INTERVAL * 3

    def test_today_plus_7d_takes_7d(
        self, hass: HomeAssistant, mock_config_data
    ) -> None:
        from custom_components.entity_availability.const import BUCKET_INTERVAL

        coord = _make_coord(
            hass, _entry_with_windows(mock_config_data, ["today", "7d"])
        )
        # 7d (168h) dominates today (25h)
        assert coord._retention_seconds() == 168 * 3600 + BUCKET_INTERVAL * 3

    def test_today_dominates_24h(self, hass: HomeAssistant, mock_config_data) -> None:
        # today (25h retention) > 24h (24h) when both selected
        from custom_components.entity_availability.const import BUCKET_INTERVAL

        coord = _make_coord(
            hass, _entry_with_windows(mock_config_data, ["today", "24h"])
        )
        assert coord._retention_seconds() == 25 * 3600 + BUCKET_INTERVAL * 3


class TestSaveRetentionFiltering:
    """_async_save_storage persists only in-window buckets of monitored entities."""

    async def test_save_excludes_out_of_window_and_orphans(
        self, hass: HomeAssistant, mock_config_data
    ) -> None:
        from custom_components.entity_availability.const import BUCKET_INTERVAL

        # today+7d -> retain 7d + margin
        entry = _entry_with_windows(mock_config_data, ["today", "7d"])
        coord = _make_coord(hass, entry)

        now = datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        store = coord._availability_storage
        monitored = coord._entities[0]  # a real monitored entity
        # in-window bucket (recent) + out-of-window bucket (10 days back)
        store.record_online(monitored, float(BUCKET_INTERVAL), now)
        store.record_online(monitored, float(BUCKET_INTERVAL), now - timedelta(days=10))
        # orphan entity not in _entities
        store.record_online("binary_sensor.orphan", float(BUCKET_INTERVAL), now)

        coord._store = MagicMock()
        coord._store.async_save = AsyncMock()

        with freeze_time(now):
            await coord._async_save_storage()

        saved = coord._store.async_save.await_args.args[0]["availability"]
        # orphan dropped entirely
        assert "binary_sensor.orphan" not in saved["entities"]
        # monitored kept, but only the in-window bucket (10d-old pruned)
        assert monitored in saved["entities"]
        assert len(saved["entities"][monitored]) == 1

    async def test_empty_windows_persist_no_buckets(
        self, hass: HomeAssistant, mock_config_data
    ) -> None:
        from custom_components.entity_availability.const import BUCKET_INTERVAL

        entry = _entry_with_windows(mock_config_data, [])
        coord = _make_coord(hass, entry)
        now = datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        coord._availability_storage.record_online(
            coord._entities[0], float(BUCKET_INTERVAL), now
        )
        coord._store = MagicMock()
        coord._store.async_save = AsyncMock()
        with freeze_time(now):
            await coord._async_save_storage()
        saved = coord._store.async_save.await_args.args[0]["availability"]
        assert saved == {}
        # and RAM pruned to nothing too (retention 0 clears)
        assert coord._availability_storage._buckets == {}


def _make_label_group(hass, labels, *, ne_labels=None, entry_id="lbl_group"):
    """Build a label-group MockConfigEntry + coordinator (storage mocked)."""
    from custom_components.entity_availability.const import (
        CONF_ENTRY_TYPE,
        CONF_GROUP_NAME,
        CONF_LABELS,
        CONF_NON_ESSENTIAL_LABEL,
        ENTRY_TYPE_LABEL,
    )

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Label Group",
        entry_id=entry_id,
        data={
            CONF_GROUP_NAME: "Label Group",
            CONF_ENTRY_TYPE: ENTRY_TYPE_LABEL,
            CONF_LABELS: labels,
            CONF_NON_ESSENTIAL_LABEL: ne_labels or [],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_BATTERY_THRESHOLD: DEFAULT_BATTERY_THRESHOLD,
            CONF_BATTERY_ENTITY_MAP: {},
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
        coord = EntityAvailabilityCoordinator(hass, entry)
    return coord


async def test_label_group_resolves_direct_and_device_labels(hass: HomeAssistant):
    """Label membership = union of directly-labeled entities and entities of a
    labeled device, deduped — resolved at coordinator init."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    lbl = lr.async_get(hass).async_create("Critical").label_id
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    reg_entry = MockConfigEntry(domain=DOMAIN, entry_id="lbl_reg", title="R")
    reg_entry.add_to_hass(hass)

    # (1) directly-labeled entity
    direct = ent_reg.async_get_or_create(
        "binary_sensor", "test", "direct", suggested_object_id="direct"
    )
    ent_reg.async_update_entity(direct.entity_id, labels={lbl})

    # (2) labeled DEVICE with two entities — both join via the device label
    device = dev_reg.async_get_or_create(
        config_entry_id="lbl_reg", identifiers={(DOMAIN, "ldev")}, name="LDev"
    )
    dev_reg.async_update_device(device.id, labels={lbl})
    for obj in ("dev_a", "dev_b"):
        e = ent_reg.async_get_or_create(
            "binary_sensor", "test", obj, suggested_object_id=obj
        )
        ent_reg.async_update_entity(e.entity_id, device_id=device.id)

    # (3) an unlabeled entity that must NOT appear
    ent_reg.async_get_or_create(
        "binary_sensor", "test", "nope", suggested_object_id="nope"
    )

    coord = _make_label_group(hass, [lbl])
    assert set(coord.monitored_entities) == {
        "binary_sensor.direct",
        "binary_sensor.dev_a",
        "binary_sensor.dev_b",
    }


async def test_label_group_non_essential_label_adds_and_flags(hass: HomeAssistant):
    """NE labels ADD members (parity with the classic NE field): an entity carrying
    only the NE label is monitored as non-essential; a main-label member carrying the
    NE label too is flagged NE; a main-only member stays essential."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    reg = lr.async_get(hass)
    main = reg.async_create("Watched").label_id
    ne = reg.async_create("Optional").label_id
    ent_reg = er.async_get(hass)

    a = ent_reg.async_get_or_create("binary_sensor", "t", "a", suggested_object_id="a")
    b = ent_reg.async_get_or_create("binary_sensor", "t", "b", suggested_object_id="b")
    ent_reg.async_update_entity(a.entity_id, labels={main})  # essential member
    ent_reg.async_update_entity(b.entity_id, labels={main, ne})  # member, flagged NE
    # carries ONLY the NE label → now a monitored non-essential member (ADD semantics)
    c = ent_reg.async_get_or_create("binary_sensor", "t", "c", suggested_object_id="c")
    ent_reg.async_update_entity(c.entity_id, labels={ne})

    coord = _make_label_group(hass, [main], ne_labels=[ne])
    assert set(coord.monitored_entities) == {
        "binary_sensor.a",
        "binary_sensor.b",
        "binary_sensor.c",
    }
    assert set(coord._non_essential) == {"binary_sensor.b", "binary_sensor.c"}


async def test_label_group_multiple_ne_labels_union(hass: HomeAssistant):
    """NE label is a LIST: a member carrying ANY of the NE labels is non-essential
    (union across all NE labels), still intersected with monitored membership."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    reg = lr.async_get(hass)
    main = reg.async_create("MultiMain").label_id
    ne1 = reg.async_create("Ne1").label_id
    ne2 = reg.async_create("Ne2").label_id
    ent_reg = er.async_get(hass)

    a = ent_reg.async_get_or_create(
        "binary_sensor", "t", "ma", suggested_object_id="ma"
    )
    b = ent_reg.async_get_or_create(
        "binary_sensor", "t", "mb", suggested_object_id="mb"
    )
    c = ent_reg.async_get_or_create(
        "binary_sensor", "t", "mc", suggested_object_id="mc"
    )
    ent_reg.async_update_entity(a.entity_id, labels={main, ne1})  # NE via ne1
    ent_reg.async_update_entity(b.entity_id, labels={main, ne2})  # NE via ne2
    ent_reg.async_update_entity(c.entity_id, labels={main})  # essential

    coord = _make_label_group(hass, [main], ne_labels=[ne1, ne2])
    assert set(coord.monitored_entities) == {
        "binary_sensor.ma",
        "binary_sensor.mb",
        "binary_sensor.mc",
    }
    # Both ne1 and ne2 members are non-essential (union); the main-only one is not.
    assert set(coord._non_essential) == {"binary_sensor.ma", "binary_sensor.mb"}


async def test_label_group_signal_override_overlays_auto(hass: HomeAssistant):
    """A stored manual signal override for a label-group member WINS over auto-detect;
    members without an override keep auto-detect. Closes the 'override editable but
    ineffective' gap — the label path overlays CONF_SIGNAL_ENTITY_MAP on the auto map."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    from custom_components.entity_availability.const import (
        CONF_ENTRY_TYPE,
        CONF_GROUP_NAME,
        CONF_LABELS,
        CONF_SIGNAL_ENTITY_MAP,
        ENTRY_TYPE_LABEL,
    )

    lbl = lr.async_get(hass).async_create("SigOv").label_id
    ent_reg = er.async_get(hass)
    ov = ent_reg.async_get_or_create(
        "binary_sensor", "t", "ov", suggested_object_id="ov"
    )
    au = ent_reg.async_get_or_create(
        "binary_sensor", "t", "au", suggested_object_id="au"
    )
    ent_reg.async_update_entity(ov.entity_id, labels={lbl})
    ent_reg.async_update_entity(au.entity_id, labels={lbl})
    # auto-detectable signal sensor for 'au' (naming convention)
    hass.states.async_set("sensor.au_rssi", "-70", {"device_class": "signal_strength"})

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Sig Override",
        entry_id="sig_ov",
        data={
            CONF_GROUP_NAME: "Sig Override",
            CONF_ENTRY_TYPE: ENTRY_TYPE_LABEL,
            CONF_LABELS: [lbl],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_BATTERY_THRESHOLD: DEFAULT_BATTERY_THRESHOLD,
            CONF_BATTERY_ENTITY_MAP: {},
            # manual override for 'ov' only
            CONF_SIGNAL_ENTITY_MAP: {
                "binary_sensor.ov": {
                    "sensor": "sensor.custom_ov_signal",
                    "network_type": "wifi",
                },
                # stale override for an entity NOT in the label set → stays inert
                "binary_sensor.absent": {
                    "sensor": "sensor.absent_signal",
                    "network_type": "zigbee",
                },
            },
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
        coord = EntityAvailabilityCoordinator(hass, entry)

    # Override wins for 'ov'; auto-detect for 'au'.
    assert coord._signal_map["binary_sensor.ov"] == {
        "sensor": "sensor.custom_ov_signal",
        "network_type": "wifi",
    }
    assert coord._signal_map["binary_sensor.au"]["sensor"] == "sensor.au_rssi"
    # the stale override for an absent entity is NOT injected
    assert "binary_sensor.absent" not in coord._signal_map


async def test_label_group_empty_resolve_keeps_prior_membership(hass: HomeAssistant):
    """A non-empty label set momentarily resolving to nothing (registry hiccup) must
    NOT wipe membership — that would prune every entity's stored history."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    lbl = lr.async_get(hass).async_create("Keep").label_id
    ent_reg = er.async_get(hass)
    e = ent_reg.async_get_or_create("binary_sensor", "t", "k", suggested_object_id="k")
    ent_reg.async_update_entity(e.entity_id, labels={lbl})

    coord = _make_label_group(hass, [lbl])
    assert coord.monitored_entities == ["binary_sensor.k"]

    # Simulate a transient empty resolve: patch the resolver to return nothing, then
    # re-resolve — prior membership must survive.
    with patch(
        "custom_components.entity_availability.coordinator.resolve_label_members",
        return_value=[],
    ):
        coord._resolve_label_membership()
    assert coord.monitored_entities == ["binary_sensor.k"]


async def test_label_group_empty_resolve_drops_deleted_member(hass: HomeAssistant):
    """When resolve is empty (label gone) AND a held member no longer EXISTS in the
    registry (deleted, not merely untagged), the hiccup guard still drops it — closing
    the freeze where a label removed from its last-then-deleted entity would be
    monitored forever. A held member that STILL exists (transient hiccup) is kept."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    lbl = lr.async_get(hass).async_create("Del").label_id
    ent_reg = er.async_get(hass)
    gone = ent_reg.async_get_or_create(
        "binary_sensor", "t", "gone", suggested_object_id="gone"
    )
    stays = ent_reg.async_get_or_create(
        "binary_sensor", "t", "stays", suggested_object_id="stays"
    )
    ent_reg.async_update_entity(gone.entity_id, labels={lbl})
    ent_reg.async_update_entity(stays.entity_id, labels={lbl})
    coord = _make_label_group(hass, [lbl])
    assert set(coord.monitored_entities) == {
        "binary_sensor.gone",
        "binary_sensor.stays",
    }

    # Delete 'gone' from the registry AND strip the label from 'stays' so resolve
    # returns [] (empty-guard path). 'gone' no longer exists → dropped; 'stays'
    # still exists (just untagged) → kept as a possible transient hiccup.
    ent_reg.async_remove(gone.entity_id)
    ent_reg.async_update_entity(stays.entity_id, labels=set())
    coord._resolve_label_membership()
    assert coord.monitored_entities == ["binary_sensor.stays"]


async def test_label_group_legacy_str_ne_label_coerced(hass: HomeAssistant):
    """A pre-release entry stored CONF_NON_ESSENTIAL_LABEL as a STRING. The coordinator
    must coerce it to a list on load, not iterate it char-by-char (which would make
    every character a bogus label_id)."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    from custom_components.entity_availability.const import (
        CONF_ENTRY_TYPE,
        CONF_GROUP_NAME,
        CONF_LABELS,
        CONF_NON_ESSENTIAL_LABEL,
        ENTRY_TYPE_LABEL,
    )

    main = lr.async_get(hass).async_create("LegMain").label_id
    ne = lr.async_get(hass).async_create("LegNE").label_id
    ent_reg = er.async_get(hass)
    a = ent_reg.async_get_or_create(
        "binary_sensor", "t", "leg_a", suggested_object_id="leg_a"
    )
    b = ent_reg.async_get_or_create(
        "binary_sensor", "t", "leg_b", suggested_object_id="leg_b"
    )
    ent_reg.async_update_entity(a.entity_id, labels={main})
    ent_reg.async_update_entity(b.entity_id, labels={main, ne})

    # OLD shape: CONF_NON_ESSENTIAL_LABEL is a bare string, not a list.
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Legacy Label Group",
        entry_id="legacy_lbl",
        data={
            CONF_GROUP_NAME: "Legacy",
            CONF_ENTRY_TYPE: ENTRY_TYPE_LABEL,
            CONF_LABELS: [main],
            CONF_NON_ESSENTIAL_LABEL: ne,  # legacy STRING, not [ne]
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_BATTERY_THRESHOLD: DEFAULT_BATTERY_THRESHOLD,
            CONF_BATTERY_ENTITY_MAP: {},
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
        coord = EntityAvailabilityCoordinator(hass, entry)

    assert coord._non_essential_label == [ne]  # coerced to a list
    assert set(coord.monitored_entities) == {
        "binary_sensor.leg_a",
        "binary_sensor.leg_b",
    }
    # NE resolved correctly from the coerced single label (not char-iterated).
    assert coord._non_essential == ["binary_sensor.leg_b"]


async def test_label_group_reresolve_prunes_ghost_device_state(hass: HomeAssistant):
    """When a member leaves the label set, its DeviceState/suppressed entry is pruned
    so it cannot linger as a ghost row in collapse maps / count sensors."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    from custom_components.entity_availability.models import DeviceState

    lbl = lr.async_get(hass).async_create("Churn").label_id
    ent_reg = er.async_get(hass)
    keep = ent_reg.async_get_or_create(
        "binary_sensor", "t", "keep", suggested_object_id="keep"
    )
    drop = ent_reg.async_get_or_create(
        "binary_sensor", "t", "drop", suggested_object_id="drop"
    )
    ent_reg.async_update_entity(keep.entity_id, labels={lbl})
    ent_reg.async_update_entity(drop.entity_id, labels={lbl})

    coord = _make_label_group(hass, [lbl])
    assert set(coord.monitored_entities) == {"binary_sensor.keep", "binary_sensor.drop"}
    # Seed per-entity state as the sweep would.
    coord._device_states["binary_sensor.keep"] = DeviceState(
        entity_id="binary_sensor.keep"
    )
    coord._device_states["binary_sensor.drop"] = DeviceState(
        entity_id="binary_sensor.drop"
    )
    coord._suppressed["binary_sensor.drop"] = None

    # drop loses the label → membership shrinks; re-resolve + prune ghosts.
    ent_reg.async_update_entity(drop.entity_id, labels=set())
    # Capture the scheduled task instead of letting it run. The push MUST be
    # scheduled via hass.async_create_task — a bare async_request_refresh() in this
    # sync callback would create an un-awaited coroutine that never runs. Close the
    # captured coroutine so it doesn't warn.
    scheduled = []

    def _capture(coro):
        scheduled.append(coro)
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_task", side_effect=_capture):
        coord._reresolve_membership(None)

    assert coord.monitored_entities == ["binary_sensor.keep"]
    assert "binary_sensor.drop" not in coord._device_states
    assert "binary_sensor.drop" not in coord._suppressed
    assert len(scheduled) == 1  # the refresh was actually scheduled, not dropped
    assert scheduled[0].__qualname__.endswith("async_request_refresh")


async def test_label_group_setup_registry_listeners(hass: HomeAssistant):
    """A label group subscribes to entity+device registry events; a static one does not."""
    from homeassistant.helpers import label_registry as lr

    lbl = lr.async_get(hass).async_create("S").label_id
    coord = _make_label_group(hass, [lbl])
    coord._setup_registry_listeners()
    assert len(coord._unsub_registry) == 2

    # Static group: no subscriptions.
    from custom_components.entity_availability.const import CONF_GROUP_NAME

    static = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Static",
        entry_id="static_g",
        data={
            CONF_GROUP_NAME: "Static",
            CONF_ENTITIES: ["binary_sensor.device_a"],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_BATTERY_THRESHOLD: DEFAULT_BATTERY_THRESHOLD,
            CONF_BATTERY_ENTITY_MAP: {},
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
        scoord = EntityAvailabilityCoordinator(hass, static)
    scoord._setup_registry_listeners()
    assert scoord._unsub_registry == []
    assert scoord._is_label_group is False


async def test_handle_registry_update_filters_and_debounces(hass: HomeAssistant):
    """Label-only entity updates arm the debounce; non-label updates are ignored; a
    second event cancels and re-arms the pending timer."""
    from unittest.mock import MagicMock

    from homeassistant.core import Event
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    lbl = lr.async_get(hass).async_create("D").label_id
    coord = _make_label_group(hass, [lbl])

    # Non-label entity update → ignored, no timer armed.
    coord._handle_registry_update(
        Event(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "update", "entity_id": "x", "changes": {"name": "y"}},
        )
    )
    assert coord._label_refresh_timer is None

    # Label-touching update → timer armed.
    coord._handle_registry_update(
        Event(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "update", "entity_id": "x", "changes": {"labels": set()}},
        )
    )
    assert coord._label_refresh_timer is not None
    coord._label_refresh_timer()  # cancel before the next assertions
    coord._label_refresh_timer = None

    # Membership-changing keys (rename, enable/disable, device reassignment) arm it.
    for key in ("entity_id", "disabled_by", "device_id"):
        coord._handle_registry_update(
            Event(
                er.EVENT_ENTITY_REGISTRY_UPDATED,
                {"action": "update", "entity_id": "x", "changes": {key: None}},
            )
        )
        assert coord._label_refresh_timer is not None, key
        coord._label_refresh_timer()
        coord._label_refresh_timer = None

    # A non-label DEVICE update (e.g. rename/area) is ALSO ignored — the filter
    # applies to device events too, not just entity events.
    coord._handle_registry_update(
        Event(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {"action": "update", "device_id": "d", "changes": {"name_by_user": "x"}},
        )
    )
    assert coord._label_refresh_timer is None

    # A label-touching DEVICE update arms the debounce.
    coord._handle_registry_update(
        Event(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {"action": "update", "device_id": "d", "changes": {"labels": set()}},
        )
    )
    assert coord._label_refresh_timer is not None

    # A second event cancels the first timer and arms a new one. Cancel the real
    # timer armed above first (we're about to replace the handle with a mock).
    coord._label_refresh_timer()
    first = MagicMock()
    coord._label_refresh_timer = first
    coord._handle_registry_update(
        Event(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {"action": "create", "device_id": "z"},
        )
    )
    first.assert_called_once()  # prior timer cancelled
    assert coord._label_refresh_timer is not None
    coord._label_refresh_timer()  # cleanup: cancel the real timer


async def _label_registry_setup(hass: HomeAssistant):
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    lbl = lr.async_get(hass).async_create("K").label_id
    ent_reg = er.async_get(hass)
    MockConfigEntry(domain=DOMAIN, entry_id="r", title="R").add_to_hass(hass)
    for o in ("kitchen", "other"):
        e = ent_reg.async_get_or_create("light", "test", o, suggested_object_id=o)
        ent_reg.async_update_entity(e.entity_id, labels={lbl})
    coord = _make_label_group(hass, [lbl])
    coord._setup_registry_listeners()
    assert sorted(coord.monitored_entities) == ["light.kitchen", "light.other"]
    return coord, ent_reg


async def _settle_label_refresh(hass: HomeAssistant) -> None:
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await hass.async_block_till_done()
    with (
        patch.object(
            EntityAvailabilityCoordinator,
            "async_request_refresh",
            new_callable=AsyncMock,
        ),
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
    ):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
        await hass.async_block_till_done()


async def test_label_group_follows_entity_rename(hass: HomeAssistant):
    """A10: renaming a labelled entity re-resolves membership (the old id would stay
    monitored and report offline forever).

    MUTATION: filter registry updates on "labels" only -> red.
    """
    coord, ent_reg = await _label_registry_setup(hass)
    ent_reg.async_update_entity("light.kitchen", new_entity_id="light.kitchen_main")
    await _settle_label_refresh(hass)
    assert sorted(coord.monitored_entities) == ["light.kitchen_main", "light.other"]


async def test_label_group_follows_entity_disable(hass: HomeAssistant):
    """A10: disabling a labelled entity drops it from the group.

    MUTATION: drop "disabled_by" from _MEMBERSHIP_CHANGE_KEYS -> red.
    """
    from homeassistant.helpers import entity_registry as er

    coord, ent_reg = await _label_registry_setup(hass)
    ent_reg.async_update_entity(
        "light.kitchen", disabled_by=er.RegistryEntryDisabler.USER
    )
    await _settle_label_refresh(hass)
    assert sorted(coord.monitored_entities) == ["light.other"]


async def test_reresolve_membership_no_change_is_noop(hass: HomeAssistant):
    """If the resolved set is unchanged, re-resolve returns early (no refresh push)."""
    from unittest.mock import MagicMock

    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    lbl = lr.async_get(hass).async_create("N").label_id
    ent_reg = er.async_get(hass)
    e = ent_reg.async_get_or_create("binary_sensor", "t", "n", suggested_object_id="n")
    ent_reg.async_update_entity(e.entity_id, labels={lbl})

    coord = _make_label_group(hass, [lbl])
    coord.async_request_refresh = MagicMock()
    coord._reresolve_membership(None)
    coord.async_request_refresh.assert_not_called()


async def test_label_group_shutdown_tears_down_listeners_and_timer(
    hass: HomeAssistant,
):
    """async_shutdown unsubscribes registry listeners and cancels the label timer."""
    from homeassistant.helpers import label_registry as lr

    lbl = lr.async_get(hass).async_create("Teardown").label_id
    coord = _make_label_group(hass, [lbl])

    # Populate registry subscriptions (two: entity + device) and a pending timer.
    coord._setup_registry_listeners()
    assert len(coord._unsub_registry) == 2
    # Swap the opaque real unsub callables for mocks so we can assert each fires;
    # call the real ones first so nothing is left subscribed.
    for real_unsub in coord._unsub_registry:
        real_unsub()
    unsub_a, unsub_b = MagicMock(), MagicMock()
    coord._unsub_registry = [unsub_a, unsub_b]
    timer = MagicMock()
    coord._label_refresh_timer = timer
    coord._dirty = False  # skip the dirty-save branch

    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ) as save:
        await coord.async_shutdown()

    unsub_a.assert_called_once()
    unsub_b.assert_called_once()
    timer.assert_called_once()
    assert coord._unsub_registry == []
    assert coord._label_refresh_timer is None
    save.assert_not_called()


async def test_label_group_live_reclassify_essential_to_ne_refreshes(
    hass: HomeAssistant,
):
    """Tagging an EXISTING member with the NE label (membership set unchanged) must
    still flip its tier AND push a refresh — the membership-only early-return would
    wrongly skip it. Regression guard for the reported 'NE added but card didn't
    update' bug."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    reg = lr.async_get(hass)
    main = reg.async_create("RcMain").label_id
    ne = reg.async_create("RcNE").label_id
    ent_reg = er.async_get(hass)
    e = ent_reg.async_get_or_create(
        "binary_sensor", "t", "rc", suggested_object_id="rc"
    )
    ent_reg.async_update_entity(e.entity_id, labels={main})

    coord = _make_label_group(hass, [main], ne_labels=[ne])
    assert coord.monitored_entities == ["binary_sensor.rc"]
    assert coord._non_essential == []  # essential at first

    # Add the NE label to the same (already-member) entity: membership set identical,
    # tier flips essential→non-essential. Re-resolve must detect the NE change + refresh.
    ent_reg.async_update_entity(e.entity_id, labels={main, ne})
    scheduled = []

    def _capture(coro):
        scheduled.append(coro)
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_task", side_effect=_capture):
        coord._reresolve_membership(None)

    assert coord.monitored_entities == ["binary_sensor.rc"]  # still a member
    assert coord._non_essential == ["binary_sensor.rc"]  # now flagged NE
    assert len(scheduled) == 1  # refresh pushed despite membership set unchanged


async def test_label_group_live_ne_only_entity_joins(hass: HomeAssistant):
    """Tagging an entity with ONLY the NE label makes it JOIN as a non-essential
    member live (ADD semantics) — the exact live scenario the user reported."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import label_registry as lr

    reg = lr.async_get(hass)
    main = reg.async_create("JnMain").label_id
    ne = reg.async_create("JnNE").label_id
    ent_reg = er.async_get(hass)
    m = ent_reg.async_get_or_create(
        "binary_sensor", "t", "jm", suggested_object_id="jm"
    )
    ent_reg.async_update_entity(m.entity_id, labels={main})
    # an entity with no group labels yet
    j = ent_reg.async_get_or_create(
        "binary_sensor", "t", "jn", suggested_object_id="jn"
    )

    coord = _make_label_group(hass, [main], ne_labels=[ne])
    assert coord.monitored_entities == ["binary_sensor.jm"]

    # Tag 'jn' with ONLY the NE label → must join as a non-essential member.
    ent_reg.async_update_entity(j.entity_id, labels={ne})
    with patch.object(
        hass, "async_create_task", side_effect=lambda c: (c.close(), MagicMock())[1]
    ):
        coord._reresolve_membership(None)

    assert set(coord.monitored_entities) == {"binary_sensor.jm", "binary_sensor.jn"}
    assert coord._non_essential == ["binary_sensor.jn"]


@pytest.mark.parametrize("restored_level", [None, 15])
async def test_battery_threshold_zero_clears_restored_low_flag(
    mock_hass: HomeAssistant, mock_config_data, restored_level
) -> None:
    """A24: with battery monitoring off (threshold 0) a low flag restored from
    storage clears silently — no stuck any_low_battery, no spurious battery_ok.

    MUTATION: drop the `threshold <= 0` clear -> flag stuck (level None) / battery_ok
    fired (level 15), red.
    """
    from pytest_homeassistant_custom_component.common import async_capture_events

    from custom_components.entity_availability.const import EVENT_BATTERY_OK

    mock_hass.states.async_set("binary_sensor.device_a", "on")
    mock_hass.states.async_set("sensor.device_a_battery", "15")
    cfg = {**mock_config_data, CONF_BATTERY_THRESHOLD: 0}
    entry = MockConfigEntry(
        version=1, domain=DOMAIN, title="T", data=cfg, entry_id="a24"
    )
    events = async_capture_events(mock_hass, EVENT_BATTERY_OK)
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, entry)
        coord._last_update = None
        await coord._async_update_data()
        device = coord.device_states["binary_sensor.device_a"]
        device.is_low_battery = True
        device.battery_level = restored_level
        await coord._async_update_data()
        await mock_hass.async_block_till_done()
    assert device.is_low_battery is False
    assert device.battery_level is None
    assert events == []


async def test_cooldown_start_cleared_when_bad_spell_ends_while_suppressed(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Review: a device in cooldown that recovers while suppressed must drop its
    cooldown_start; otherwise the next spell is back-dated to the dead one and its
    pre-suppression downtime is booked from there.

    MUTATION: drop the `cooldown_start = None` for healthy suppressed devices -> red.
    """
    eid = "binary_sensor.device_a"
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        freeze_time(t0) as ft,
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        coord._last_update = None
        coord._startup_time = None
        coord._cooldown = 600
        mock_hass.states.async_set(eid, STATE_ON)
        await coord._async_update_data()
        dev = coord.device_states[eid]
        ft.move_to(t0 + timedelta(minutes=10))
        mock_hass.states.async_set(eid, STATE_UNAVAILABLE)
        await coord._async_update_data()  # cooldown starts
        ft.move_to(t0 + timedelta(minutes=13))
        coord.suppress_entity(eid)
        ft.move_to(t0 + timedelta(minutes=20))
        mock_hass.states.async_set(eid, STATE_ON)
        await coord._async_update_data()  # recovers while suppressed
        assert dev.cooldown_start is None
        ft.move_to(t0 + timedelta(minutes=40))
        mock_hass.states.async_set(eid, STATE_UNAVAILABLE)
        await coord._async_update_data()  # a NEW spell, still suppressed
        ft.move_to(t0 + timedelta(minutes=60))
        coord.unsuppress_entity(eid)
        await coord._async_update_data()
        assert dev.is_offline and dev.offline_since == t0 + timedelta(minutes=40)
        ft.move_to(t0 + timedelta(minutes=65))
        mock_hass.states.async_set(eid, STATE_ON)
        await coord._async_update_data()
    assert dev.total_offline_seconds == 300.0


async def test_legacy_monitored_since_stamped_from_earliest_timestamp(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Review: a restored record without monitored_since is stamped from its earliest
    known timestamp, so an open+suppressed outage keeps its observed time.

    MUTATION: stamp `now` always -> the outage is un-counted (0 events), red.
    """
    eid = "binary_sensor.device_a"
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with (
        patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ),
        freeze_time(t0),
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        coord._last_update = None
        coord._startup_time = None
        from custom_components.entity_availability.models import DeviceState

        dev = DeviceState(
            entity_id=eid,
            is_offline=True,
            offline_since=t0 - timedelta(hours=2),
            offline_event_count=1,
            is_suppressed=True,
            suppressed_at=t0 - timedelta(hours=1),
        )
        coord._device_states[eid] = dev
        coord._suppressed[eid] = None
        mock_hass.states.async_set(eid, STATE_ON)
        await coord._async_update_data()
    assert dev.offline_event_count == 1
    assert dev.total_offline_seconds == 3600.0
