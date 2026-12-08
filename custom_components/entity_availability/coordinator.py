"""DataUpdateCoordinator for Entity Availability."""

from __future__ import annotations

import asyncio
import gc
import inspect
import logging
import math
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    BATTERY_HYSTERESIS,
    BUCKET_INTERVAL,
    CONF_AVAILABILITY_WINDOWS,
    CONF_BAD_STATES,
    CONF_BATTERY_ENTITY_MAP,
    CONF_BATTERY_THRESHOLD,
    CONF_COLLAPSE_DEVICES,
    CONF_COOLDOWN,
    CONF_ENTITIES,
    CONF_ENTRY_TYPE,
    CONF_LABELS,
    CONF_NON_ESSENTIAL_ENTITIES,
    CONF_NON_ESSENTIAL_LABEL,
    CONF_RECOVERY_WINDOW,
    CONF_SIGNAL_ENABLED,
    CONF_SIGNAL_ENTITY_MAP,
    CONF_STALENESS_THRESHOLD,
    CONF_STALENESS_USE_LAST_UPDATED,
    CONF_USE_DEVICE_NAMES,
    DEFAULT_AVAILABILITY_WINDOWS,
    DEFAULT_BAD_STATES,
    DEFAULT_BATTERY_THRESHOLD,
    DEFAULT_COLLAPSE_DEVICES,
    DEFAULT_COOLDOWN,
    DEFAULT_RECOVERY_WINDOW,
    DEFAULT_SIGNAL_ENABLED,
    DEFAULT_STALENESS_THRESHOLD,
    DEFAULT_STALENESS_USE_LAST_UPDATED,
    DEFAULT_USE_DEVICE_NAMES,
    ENTRY_TYPE_LABEL,
    EVENT_BATTERY_OK,
    EVENT_LOW_BATTERY,
    EVENT_OFFLINE,
    EVENT_POOR_SIGNAL,
    EVENT_RECOVERED,
    EVENT_SIGNAL_OK,
    EVENT_STALE,
    EVENT_STALE_RECOVERED,
    SAVE_SLOW_WARN_CPU_MS,
    SAVE_STALL_DEBUG_MS,
    SCAN_INTERVAL,
    SIGNAL_DEBOUNCE_SECONDS,
    SIGNAL_HYSTERESIS,
    SIGNAL_NETWORK_TYPES,
    STALENESS_HYSTERESIS,
    STARTUP_GRACE_PERIOD,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
    SignalQuality,
)
from .helpers import (
    as_label_list,
    build_signal_map,
    collapse_representatives,
    resolve_label_members,
)
from .models import DeviceState, EntityAvailabilityData
from .storage import AvailabilityStorage

_LOGGER = logging.getLogger(__name__)

# Coalesces rapid same-entity event bursts before triggering a coordinator refresh.
# 0.5s covers real protocol flap windows (Zigbee/Z-Wave/WiFi all settle within 1s)
# without adding perceptible latency. False-alarm filtering is handled separately
# by the cooldown setting, so debounce only needs to batch burst events.
_STATE_CHANGE_DEBOUNCE = 0.5  # seconds

# Registry "update" change keys that can alter label-group membership.
_MEMBERSHIP_CHANGE_KEYS = frozenset({"labels", "entity_id", "disabled_by", "device_id"})

# Persist availability data at most once per this interval (wall-clock). The
# coordinator ticks on every 30s poll AND on every debounced state-change
# refresh, so gating on a tick COUNT made a busy group save every ~40s. Gating
# on elapsed time makes the save rate a pure ceiling, independent of activity.
SAVE_MIN_INTERVAL = 300  # seconds (5 min)

# HA 2025.12.0 added a keyword-only ``serialize_in_event_loop`` param to Store
# (absent at 2025.11.0, our manifest floor; present 2025.12.0 + dev). It defaults
# True, which runs the JSON encode ON the event loop in the save path — a
# multi-second stall for large groups (our snapshot can be tens of MB). Passing
# False moves the encode into the executor (the file write already was). We detect
# the param by signature so we never pass an unknown kwarg to a 2025.11 Store
# (that raises TypeError). On <=2025.11 the encode is already off-loop (the old
# monolithic _write_data ran entirely in the executor), so omitting the kwarg is a
# correct no-op there.
# ponytail: signature guard, drop it and pass serialize_in_event_loop=False
# unconditionally once the manifest/hacs floor reaches 2025.12.0.
_STORE_HAS_SERIALIZE_FLAG = (
    "serialize_in_event_loop" in inspect.signature(Store.__init__).parameters
)


class EntityAvailabilityCoordinator(DataUpdateCoordinator[EntityAvailabilityData]):
    """Coordinator that monitors device states and tracks availability."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=f"Entity Availability - {entry.title}",
            update_interval=timedelta(seconds=SCAN_INTERVAL),
            config_entry=entry,
        )
        self.entry = entry
        self._is_label_group = entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_LABEL
        self._label_ids: list[str] = as_label_list(entry.data.get(CONF_LABELS))
        self._non_essential_label: list[str] = as_label_list(
            entry.data.get(CONF_NON_ESSENTIAL_LABEL)
        )
        self._bad_states: list[str] = entry.data.get(
            CONF_BAD_STATES, DEFAULT_BAD_STATES
        )
        self._cooldown: int = entry.data.get(CONF_COOLDOWN, DEFAULT_COOLDOWN)
        self._staleness_threshold: int = entry.data.get(
            CONF_STALENESS_THRESHOLD, DEFAULT_STALENESS_THRESHOLD
        )
        self._staleness_use_last_updated: bool = entry.data.get(
            CONF_STALENESS_USE_LAST_UPDATED, DEFAULT_STALENESS_USE_LAST_UPDATED
        )
        self._battery_threshold: int = entry.data.get(
            CONF_BATTERY_THRESHOLD, DEFAULT_BATTERY_THRESHOLD
        )
        self._signal_enabled: bool = entry.data.get(
            CONF_SIGNAL_ENABLED, DEFAULT_SIGNAL_ENABLED
        )
        # Membership source. Static groups read the explicit entity list from config.
        # Label groups resolve it live from HA labels (and auto-build the signal map,
        # since there is no per-entity wizard for an unknown/changing member set).
        if self._is_label_group:
            self._entities: list[str] = []
            self._non_essential: list[str] = []
            self._signal_map: dict[str, dict[str, str]] = {}
            self._resolve_label_membership()
        else:
            self._entities = entry.data.get(CONF_ENTITIES, [])
            self._non_essential = entry.data.get(CONF_NON_ESSENTIAL_ENTITIES, [])
            self._signal_map = entry.data.get(CONF_SIGNAL_ENTITY_MAP, {})
        # Registry listeners for live label re-resolution (label groups only).
        self._unsub_registry: list[CALLBACK_TYPE] = []
        self._unsub_stop: CALLBACK_TYPE | None = None
        self._label_refresh_timer: CALLBACK_TYPE | None = None
        self._availability_storage = AvailabilityStorage()
        store_kwargs = (
            {"serialize_in_event_loop": False} if _STORE_HAS_SERIALIZE_FLAG else {}
        )
        self._store = Store(
            hass,
            STORAGE_VERSION,
            f"{STORAGE_KEY_PREFIX}_{entry.entry_id}",
            **store_kwargs,
        )
        self._last_update: datetime | None = None
        self._startup_time: datetime | None = None
        self._unsub_state_change: CALLBACK_TYPE | None = None
        # Single group-wide trailing-edge debounce for coalescing state-change
        # bursts into ONE refresh. Replaces the old per-entity timer dict, which
        # scheduled a separate full O(N) refresh per changed entity — so K entities
        # flapping in one window triggered K full scans (O(N*K) ~ O(N^2)). The
        # timer resets on each in-window event; when it fires, exactly one refresh
        # runs. _refresh_again captures any event that lands DURING an in-flight
        # refresh so the trailing refresh is never dropped (see _run_coalesced_refresh).
        self._refresh_timer: CALLBACK_TYPE | None = None
        self._refresh_task: asyncio.Task | None = None
        self._refresh_again: bool = False
        self._device_states: dict[str, DeviceState] = {}
        self._suppressed: dict[str, datetime | None] = {}
        self._last_save: datetime | None = None
        self._dirty: bool = False
        # Save/refresh timing for Diagnostics (perf_counter ms). The slow-save warn
        # is peak-gated on _slow_save_warned_peak_cpu_ms: only a new worst CPU cost
        # above SAVE_SLOW_WARN_CPU_MS re-warns, so it cannot spam.
        self._last_save_onloop_cpu_ms: float | None = None  # thread_time: our cost
        self._last_save_onloop_wall_ms: float | None = None  # perf_counter: incl stall
        self._last_save_total_ms: float | None = None
        self._last_save_bucket_count: int | None = None
        self._last_refresh_ms: float | None = None
        self._slow_save_warned_peak_cpu_ms: float = 0.0
        # Count of saves whose wall span far exceeded their CPU cost — i.e. the host
        # froze the event loop during the save (not integration work). Diagnostics-only.
        self._save_stall_count: int = 0
        self._last_stall_wall_ms: float | None = None  # rolling max wall of a stall
        self._last_stall_at: str | None = None  # iso ts of the most recent stall
        # Count of saves whose measured CPU was inflated by a Python gen-1/gen-2
        # garbage collection completing in the timing window (not integration work;
        # see _async_save_storage). Such a save is silenced — it warrants no WARN —
        # but a GENUINELY slow save (very large group) that also coincides with a GC
        # would be silenced too, so this counter keeps that otherwise-invisible case
        # visible in diagnostics. Diagnostics-only, like the stall counters.
        self._gc_contaminated_save_count: int = 0
        # Memoized entity_id -> representative entity_id map for device-collapse.
        # Rebuilt once per _async_update_data tick (registry + battery/signal churn
        # can change keys), then read by every count/list site so er lookups run
        # N-per-tick, not N x sensors. None = not yet computed this tick.
        self._collapse_map: dict[str, str] | None = None
        # Monotonic tick counter — bumped each _async_update_data. Combined sensors
        # use the sum across their source coordinators as a cheap cache key so the
        # global re-collapse runs once per tick, not once per property read.
        self._collapse_generation: int = 0

    @property
    def monitored_entities(self) -> list[str]:
        """Return list of monitored entity IDs."""
        return self._entities

    @property
    def non_essential_entities(self) -> list[str]:
        """Return the current non-essential entity IDs (live for label groups)."""
        return self._non_essential

    @property
    def signal_map(self) -> dict[str, dict[str, str]]:
        """Return the EFFECTIVE signal entity map in use (live for label groups).

        For a label group this is the auto-detected map with manual overrides
        overlaid — which differs from the config-time entry.data snapshot — so
        diagnostics report the real bindings monitoring is using.
        """
        return self._signal_map

    @property
    def device_states(self) -> dict[str, DeviceState]:
        """Return current device states."""
        return self._device_states

    @property
    def availability_storage(self) -> AvailabilityStorage:
        """Return the availability storage."""
        return self._availability_storage

    @property
    def recovery_window_minutes(self) -> int:
        """Return the recovery window in minutes, reading live from config."""
        return self.entry.data.get(CONF_RECOVERY_WINDOW, DEFAULT_RECOVERY_WINDOW)

    @property
    def group_name(self) -> str:
        """Return the group name."""
        return self.entry.title

    @property
    def collapse_generation(self) -> int:
        """Monotonic tick counter for combined-sensor collapse caching."""
        return self._collapse_generation

    def suppress_entity(self, entity_id: str, until: datetime | None = None) -> None:
        """Suppress alerts for an entity."""
        _LOGGER.debug("[%s] Suppressing %s until %s", self.group_name, entity_id, until)
        if entity_id not in self._device_states:
            self._device_states[entity_id] = DeviceState(entity_id=entity_id)
        device = self._device_states[entity_id]
        # Stamp suppression onset once, on the False→True edge only, so re-suppressing
        # an already-suppressed entity (or extending `until`) doesn't reset the clock
        # and lose the real start. Feeds observed-portion booking in reliability.
        if not device.is_suppressed:
            device.suppressed_at = datetime.now(timezone.utc)
            # Availability edge: the slot the last tick recorded into stops filling
            # here, and its unfilled rest would read as OFFLINE (fixed 300 s
            # total). Fill it with the state observed at the edge (online/cooldown
            # → online; offline → leave), so suppressed time is neither up nor down.
            last = self._last_update
            storage = self._availability_storage
            tail = storage.buckets.get(entity_id)
            if (
                last is not None
                and not device.is_offline
                and tail
                # Only top up the slot the last tick wrote (the tail): never
                # append an out-of-order bucket after a stall.
                and tail[-1].interval_start == storage._get_interval_start(last)
            ):
                slot_end = storage._get_interval_start(last) + timedelta(
                    seconds=BUCKET_INTERVAL
                )
                storage.record_online(
                    entity_id, (slot_end - last).total_seconds(), last
                )
        device.is_suppressed = True
        device.suppress_until = until
        self._suppressed[entity_id] = until
        self._dirty = True
        self._invalidate_collapse()

    def unsuppress_entity(self, entity_id: str) -> None:
        """Resume monitoring for an entity."""
        _LOGGER.debug("[%s] Unsuppressing %s", self.group_name, entity_id)
        device = self._device_states.get(entity_id)
        # Only a device that IS suppressed has a span to book: a leftover
        # suppressed_at on an unsuppressed device must never be booked.
        if device is not None and device.is_suppressed:
            # If the device is STILL offline when suppression is lifted, book the
            # observed pre-suppression portion of the ongoing outage NOW, before
            # clearing suppressed_at — otherwise the eventual normal recovery would
            # book the whole [offline_since, now] span, counting the suppressed
            # (un-observed) interval as downtime (would disagree with availability%).
            now = datetime.now(timezone.utc)
            self._book_observed_pre_suppression(device, now)
            device.total_suppressed_seconds += self._suppressed_span(device, now)
            device.suppression_gap_from = device.suppressed_at
            device.is_suppressed = False
            device.suppress_until = None
            device.suppressed_at = None
        elif device is not None:
            device.suppressed_at = None  # drop a leftover stamp, nothing to book
        self._suppressed.pop(entity_id, None)
        self._dirty = True
        self._invalidate_collapse()

    def _book_observed_pre_suppression(
        self, device: DeviceState, now: datetime
    ) -> None:
        """Book an offline device's observed pre-suppression downtime at the moment
        suppression ends (expiry or unsuppress) while it is still offline.

        Books `[eff_start, suppressed_at]` (observed, pre-suppression) into
        total_offline_seconds and advances reliability_booked_until to `now`, so the
        eventual normal recovery books only the post-suppression remainder and the
        suppressed span is never counted. offline_since is NOT touched (card/display/
        payload keep the true physical start); the count is unchanged (one event).

        Not in an open outage but bad NOW: the outage opens after suppression
        ends, with offline_since backdated to cooldown_start or the entity's
        last_changed (possibly inside the suppressed span). Fence the booking at
        `now` minus the bad time observed BEFORE suppression (a device already in
        cooldown when suppressed), so recovery books exactly pre + post and never
        the suppressed span. A healthy device gets no fence (a stale fence would
        swallow a later outage after a backward clock jump); a fence left by an
        outage that never opens is cleared when the device is next seen healthy.
        """
        if device.suppressed_at is None:
            return
        if not (device.is_offline and device.offline_since):
            state = self.hass.states.get(device.entity_id)
            if state is not None and state.state not in self._bad_states:
                return
            pre = 0.0
            if device.cooldown_start and device.cooldown_start < device.suppressed_at:
                start = device.cooldown_start
                # Never re-book before monitoring began or what an earlier
                # suppress cycle of this same bad spell already fenced.
                for floor in (device.monitored_since, device.reliability_booked_until):
                    if floor and floor > start:
                        start = floor
                pre = max(0.0, (device.suppressed_at - start).total_seconds())
            device.reliability_booked_until = now - timedelta(seconds=pre)
            return
        eff_start = device.offline_since
        if device.monitored_since and device.monitored_since > eff_start:
            eff_start = device.monitored_since
        # Multi-cycle: a prior suppress→unsuppress cycle of THIS outage already
        # booked up to reliability_booked_until — start from there so a second
        # cycle books only the newly-observed [booked_until, suppressed_at] and
        # never re-walks the earlier observed or suppressed spans.
        if (
            device.reliability_booked_until
            and device.reliability_booked_until > eff_start
        ):
            eff_start = device.reliability_booked_until
        observed = (device.suppressed_at - eff_start).total_seconds()
        if observed > 0:
            device.total_offline_seconds += observed
        # Mark progress to `now` even when observed<=0 so the post-suppression
        # remainder (booked at recovery) starts here, never re-walking the
        # suppressed span.
        device.reliability_booked_until = now

    def _invalidate_collapse(self) -> None:
        """Drop the per-tick collapse memo and bump the generation.

        Called on state mutations that happen OUTSIDE _async_update_data (suppress/
        unsuppress push via async_set_updated_data, not a refresh) so collapsed
        counts/lists — and combined sensors keyed on collapse_generation — reflect
        the new suppression state immediately instead of after the next 30s tick.
        """
        self._collapse_map = None
        self._collapse_generation += 1

    def _with_unsuppress_gap(
        self, device: DeviceState, online_s: float, elapsed: float, now: datetime
    ) -> float:
        """Online seconds to record on the first tick after suppression ended.

        The current slot's suppressed part got no bucket write and would read as
        OFFLINE (fixed 300 s total); credit it with the state observed at the edge
        (online/cooldown — callers are the online paths), mirroring the
        suppress-edge fill. One-shot: consumes suppression_gap_from.
        """
        gap_from = device.suppression_gap_from
        if gap_from is None:
            return online_s
        device.suppression_gap_from = None
        slot = self._availability_storage._get_interval_start(now)
        # Gap began in an EARLIER slot: credit this slot's whole lead-in + elapsed,
        # like the first-bucket lead-in (each tick's elapsed lands in the slot
        # holding its END, so a slot's own tail tick lands in the NEXT slot). Gap
        # began mid-slot: pre-onset ticks already wrote this slot, so credit only
        # [gap_from, now] (elapsed lies inside it).
        if gap_from <= slot:
            return max(online_s, elapsed + (now - slot).total_seconds())
        return max(online_s, (now - gap_from).total_seconds())

    @staticmethod
    def _suppressed_span(device: DeviceState, now: datetime) -> float:
        """Seconds of the CURRENT suppression inside the monitored window (0 if none).

        Clamped to monitored_since (a reset mid-suppression restarts the count) and
        floored at 0 (backward clock jump).
        """
        if device.suppressed_at is None:
            return 0.0
        start = device.suppressed_at
        if device.monitored_since and device.monitored_since > start:
            start = device.monitored_since
        return max(0.0, (now - start).total_seconds())

    def reliability_stats(self, entity_id: str, now: datetime) -> dict[str, Any]:
        """Return MTBF/MTTR reliability stats for an entity.

        MTBF (hours) = observed uptime / number of COMPLETED offline events.
        MTTR (minutes) = total offline time / number of COMPLETED offline events.
        Both None until at least one full offline→recovery event exists.

        offline_event_count increments when an outage OPENS (see the offline
        transition) but total_offline_seconds only books at RECOVERY, so a
        currently-open outage would otherwise inflate the denominator with no
        matching numerator — dragging MTTR low and (because its ongoing downtime
        is still counted as uptime) MTBF high. We therefore divide by the
        COMPLETED-outage count and fold the in-progress outage's elapsed downtime
        into both the offline total and the uptime subtraction, keeping numerator
        and denominator consistent. A device that has only ever had open outages
        (no completed one) reports None, honoring the docstring.
        """
        device = self._device_states.get(entity_id)
        if device is None:
            return {"mtbf_hours": None, "mttr_minutes": None, "offline_events": 0}
        # An open outage bumped the count at OPEN but has booked no seconds yet.
        completed = device.offline_event_count - (1 if device.is_offline else 0)
        # Clamp the outage start to the monitored window (F1: an outage can't count as
        # downtime before we began watching) and floor at 0 (F4: a backward wall-clock
        # jump must never make in_progress negative and inflate uptime). Uses a LOCAL
        # effective start — never mutate device.offline_since (the bucket path and live
        # display read the real, cooldown-backdated value).
        in_progress = 0.0
        if device.is_offline and device.offline_since:
            eff_start = device.offline_since
            if device.monitored_since and device.monitored_since > eff_start:
                eff_start = device.monitored_since
            # Already-booked part (mid-outage suppression) or fenced suppressed
            # span: the open outage only accrues from the fence, as recovery will.
            if (
                device.reliability_booked_until
                and device.reliability_booked_until > eff_start
            ):
                eff_start = device.reliability_booked_until
            # Suppressed right now: the open outage's observed part stops at the
            # suppression onset (the suppressed span is excluded below, not downtime).
            end = now
            if device.is_suppressed and device.suppressed_at:
                end = min(now, device.suppressed_at)
            in_progress = max(0.0, (end - eff_start).total_seconds())
        if completed <= 0:
            return {
                "mtbf_hours": None,
                "mttr_minutes": None,
                "offline_events": device.offline_event_count,
            }
        uptime = 0.0
        if device.monitored_since:
            # Uptime subtracts ALL downtime including the in-progress outage, so
            # ongoing downtime is never miscounted as uptime (MTBF not inflated),
            # and ALL suppressed time (completed spans + the live one): suppression
            # is a maintenance window, neither uptime nor downtime — same basis as
            # availability% (no buckets while suppressed) and MTTR.
            suppressed = max(0.0, device.total_suppressed_seconds)
            if device.is_suppressed:
                suppressed += self._suppressed_span(device, now)
            uptime = (
                (now - device.monitored_since).total_seconds()
                - device.total_offline_seconds
                - in_progress
                - suppressed
            )
        return {
            "mtbf_hours": round(max(uptime, 0.0) / completed / 3600, 1),
            # MTTR = mean time to REPAIR = mean of COMPLETED repairs only. The
            # open outage isn't repaired yet, so its elapsed time is NOT in the
            # numerator (that would bias MTTR); only total_offline_seconds
            # (recovery-booked) counts, divided by the completed count. max(0, …) is
            # belt-and-braces: the booking floor keeps total_offline_seconds ≥0, but
            # a corrupt/restored negative must never surface as a negative MTTR (F4).
            "mttr_minutes": round(
                max(0.0, device.total_offline_seconds) / completed / 60, 1
            ),
            "offline_events": device.offline_event_count,
        }

    def reset_statistics(self, entity_ids: list[str] | None = None) -> None:
        """Clear availability buckets and reliability counters.

        entity_ids=None resets every monitored entity in this group, including
        suppressed ones — a group reset means "forget this group's history",
        and suppression only excludes its own time from the stats, not whether
        history exists. An ongoing suppression keeps excluding post-reset time
        (_suppressed_span clamps to the new monitored_since).

        "History" is the PAST: completed outages, booked downtime, availability
        buckets — all cleared. A device that is offline RIGHT NOW is the present,
        not history: its live outage carries across the reset as post-reset outage
        #1 (offline_event_count=1), re-clocked so only post-reset downtime books.
        """
        targets = entity_ids if entity_ids is not None else list(self._entities)
        now = datetime.now(timezone.utc)
        self._availability_storage.reset(entity_ids)
        for eid in targets:
            device = self._device_states.get(eid)
            if device is None:
                continue
            device.offline_event_count = 0
            device.total_offline_seconds = 0.0
            device.total_suppressed_seconds = 0.0
            device.last_downtime_seconds = None
            device.reliability_booked_until = None
            device.monitored_since = now
            # If offline right now, keep the live outage as post-reset outage #1:
            # restart the downtime clock (so only post-reset time books) AND set the
            # count to 1 so the eventual recovery's booked seconds have an owning
            # event. Without count=1 the recovery books seconds against a zeroed
            # counter → orphan seconds that inflate MTTR once a later outage makes
            # completed>0. (If the device is also suppressed, its recovery takes the
            # suppressed-recovery path, which books the observed portion and keeps
            # the count consistent — see that block.)
            if device.is_offline and device.offline_since is not None:
                device.offline_since = now
                device.offline_event_count = 1
        _LOGGER.debug("[%s] Reset statistics for %s", self.group_name, targets)
        self._dirty = True
        # Bump the collapse generation so per-tick memos keyed on it (the
        # AvailabilitySensor availability memo, combined-sensor caches) MISS on
        # this out-of-band push and recompute against the just-cleared storage —
        # otherwise they'd keep publishing the pre-reset value until the next
        # 30s tick, defeating the async_set_updated_data push below. Same reason
        # suppress/unsuppress call it (see _invalidate_collapse docstring).
        self._invalidate_collapse()
        if self.data is not None:
            self.async_set_updated_data(self.data)

    async def async_config_entry_first_refresh(self) -> None:
        """Load stored data and do first refresh."""
        _LOGGER.debug(
            "[%s] First refresh: loading storage, entities=%s",
            self.group_name,
            self._entities,
        )
        await self._async_load_storage()
        self._startup_time = datetime.now(timezone.utc)
        _LOGGER.debug(
            "[%s] Startup grace period active until %s",
            self.group_name,
            self._startup_time + timedelta(seconds=STARTUP_GRACE_PERIOD),
        )
        await super().async_config_entry_first_refresh()
        self._setup_state_listeners()
        self._setup_registry_listeners()
        # HA stop does NOT unload config entries, so async_shutdown's final save
        # never runs on restart. Flush here; Store defers the write to FINAL_WRITE.
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_flush_on_stop
        )

    async def _async_flush_on_stop(self, _event: Event) -> None:
        """Persist dirty state when HA stops (listen_once: handle now spent)."""
        self._unsub_stop = None
        if self._dirty:
            await self._async_save_storage()

    async def async_shutdown(self) -> None:
        """Clean up on unload.

        super().async_shutdown() is the ONLY thing that cancels the base
        DataUpdateCoordinator poll timer (self._unsub_refresh, re-armed every
        tick by async_refresh's finally while self._listeners is non-empty) and
        sets self._shutdown_requested = True. If it does not run, an unloaded or
        reloaded coordinator keeps polling every SCAN_INTERVAL forever with its
        own _device_states — a leaked second coordinator that independently
        re-fires OFFLINE/RECOVERED for the same entity (observed in prod as
        doubled availability events after a reload).

        Order matters, three parts:

        1. super().async_shutdown() runs FIRST so _shutdown_requested = True is
           set before any of our own awaits below. A debounce timer or registry
           event that fires during the final-save await then hits the
           _shutdown_requested guards in _debounced_group_refresh /
           _reresolve_membership and no-ops, instead of spawning an
           async_refresh whose finally would re-arm the poll timer we just
           cancelled (the label-group re-arm race).
        2. Cancel the in-flight coalesced-refresh task: a refresh that is
           already past async_refresh's shutdown guard would otherwise reach its
           finally and re-arm _unsub_refresh after we cancelled it.
        3. Then our own unsubscribes + final save. super() is pure cancel (no
           I/O) and idempotent, so running it first — and even twice, via the
           base's own on_unload hook — is safe.
        """
        _LOGGER.debug("[%s] Shutting down coordinator", self.group_name)
        # 1 + 2: stop the base poll timer and block any re-arm path before we
        # start awaiting (teardown/save below yields the loop).
        await super().async_shutdown()
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_task.cancel()
        self._refresh_again = False
        # 3: our own teardown + final save.
        if self._unsub_state_change is not None:
            self._unsub_state_change()
            self._unsub_state_change = None
        for unsub in self._unsub_registry:
            unsub()
        self._unsub_registry = []
        if self._unsub_stop is not None:
            self._unsub_stop()
            self._unsub_stop = None
        if self._label_refresh_timer is not None:
            self._label_refresh_timer()
            self._label_refresh_timer = None
        if self._refresh_timer is not None:
            self._refresh_timer()
            self._refresh_timer = None
        if self._dirty:
            _LOGGER.debug("[%s] Saving dirty storage on shutdown", self.group_name)
            await self._async_save_storage()

    @callback
    def _schedule_refresh(self) -> None:
        """Never re-arm the base poll timer once shutdown has started.

        Belt-and-braces over the leak fix: the base ``_async_refresh`` finally
        re-arms the poll timer via ``_schedule_refresh`` whenever ``self._listeners``
        is non-empty, and ``_schedule_refresh`` itself has no shutdown guard. On the
        real reload/unload path this cannot re-arm after ``async_shutdown`` because
        HA removes the member's OWN entities' listeners during
        ``async_unload_platforms`` (which runs before the on-unload
        ``async_shutdown`` hook). Combined entities' listeners are NOT removed by
        HA; they detach themselves on ``SIGNAL_MEMBER_CHANGED`` (see
        ``CombinedSubscriptionMixin``), so until then ``_listeners`` may be
        non-empty. This guard makes the safety independent of HA's unload
        ORDERING: a CancelledError unwinding through a suspended refresh — or any
        other caller — can never re-create the 30s timer we just cancelled.
        """
        if self._shutdown_requested:
            return
        super()._schedule_refresh()

    async def _async_load_storage(self) -> None:
        """Load persisted availability data."""
        stored = await self._store.async_load()
        if stored and isinstance(stored, dict):
            _LOGGER.debug(
                "[%s] Loading storage: %d availability entries, %d suppressed, %d device states",
                self.group_name,
                len(stored.get("availability", {})),
                len(stored.get("suppressed", {})),
                len(stored.get("device_states", {})),
            )
            if "availability" in stored:
                self._availability_storage = AvailabilityStorage.from_dict(
                    stored["availability"]
                )
                # Prune immediately so an oversized pre-fix file does not sit in RAM
                # (and is not re-serialized at full size on the first save) — the
                # restart-freeze. Same retention/entity filter as the save path.
                self._availability_storage.prune(
                    dt_util.utcnow(), self._retention_seconds(), self._entities
                )
            if "suppressed" in stored:
                for entity_id, until_str in stored["suppressed"].items():
                    if entity_id not in self._entities:
                        continue
                    if until_str is None:
                        # Indefinite suppression — restore without expiry
                        self._suppressed[entity_id] = None
                    else:
                        try:
                            until = datetime.fromisoformat(until_str)
                            if until.tzinfo is None:
                                until = until.replace(tzinfo=timezone.utc)
                            # Restored even if it expired while HA was down: the
                            # first tick's expiry branch then books its suppressed
                            # span (clamped to `until`) and clears suppressed_at,
                            # instead of the window silently counting as uptime.
                            self._suppressed[entity_id] = until
                            _LOGGER.debug(
                                "[%s] Restored timed suppression for %s until %s",
                                self.group_name,
                                entity_id,
                                until,
                            )
                        except (ValueError, TypeError):
                            pass
            if "device_states" in stored:
                for entity_id, ds in stored["device_states"].items():
                    device = DeviceState(entity_id=entity_id)
                    device.is_offline = ds.get("is_offline", False)
                    try:
                        raw_os = ds.get("offline_since")
                        if raw_os:
                            ts = datetime.fromisoformat(raw_os)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            device.offline_since = ts
                        else:
                            device.offline_since = None
                    except (ValueError, TypeError):
                        device.offline_since = None
                    try:
                        raw_cs = ds.get("cooldown_start")
                        if raw_cs:
                            ts = datetime.fromisoformat(raw_cs)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            device.cooldown_start = ts
                        else:
                            device.cooldown_start = None
                    except (ValueError, TypeError):
                        device.cooldown_start = None
                    try:
                        raw = ds.get("recently_offline_at")
                        if raw:
                            ts = datetime.fromisoformat(raw)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            window_seconds = (
                                self.entry.data.get(
                                    CONF_RECOVERY_WINDOW, DEFAULT_RECOVERY_WINDOW
                                )
                                * 60
                            )
                            if (
                                datetime.now(timezone.utc) - ts
                            ).total_seconds() <= window_seconds:
                                device.recently_offline_at = ts
                    except (ValueError, TypeError):
                        device.recently_offline_at = None
                    try:
                        raw_ms = ds.get("monitored_since")
                        if raw_ms:
                            ts = datetime.fromisoformat(raw_ms)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            device.monitored_since = ts
                    except (ValueError, TypeError):
                        device.monitored_since = None
                    try:
                        raw_sa = ds.get("suppressed_at")
                        if raw_sa:
                            ts = datetime.fromisoformat(raw_sa)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            device.suppressed_at = ts
                        else:
                            device.suppressed_at = None
                    except (ValueError, TypeError):
                        device.suppressed_at = None
                    try:
                        raw_bu = ds.get("reliability_booked_until")
                        if raw_bu:
                            ts = datetime.fromisoformat(raw_bu)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            device.reliability_booked_until = ts
                        else:
                            device.reliability_booked_until = None
                    except (ValueError, TypeError):
                        device.reliability_booked_until = None
                    try:
                        raw_lc = ds.get("last_changed")
                        if raw_lc:
                            ts = datetime.fromisoformat(raw_lc)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            device.last_changed = ts
                    except (ValueError, TypeError):
                        device.last_changed = None
                    device.offline_event_count = ds.get("offline_event_count", 0)
                    device.total_offline_seconds = ds.get("total_offline_seconds", 0.0)
                    # Pre-0.8.3 files lack it → 0 (past suppressed spans stay uptime).
                    device.total_suppressed_seconds = ds.get(
                        "total_suppressed_seconds", 0.0
                    )
                    # Enforce the "offline ⇒ no battery %" invariant on restore.
                    # A device persisted offline can carry a stale battery_level
                    # in storage written by <=0.5.5 (which cleared on is_bad, not
                    # at the offline edge). On the first boot after upgrade such a
                    # device never re-hits the offline transition (already offline
                    # ⇒ no edge), so the edge-clear can't fire and a dead battery
                    # would show a stale % forever. Dropping it here sanitizes old
                    # storage; for new storage the edge already persists None, so
                    # this is a no-op. A restored-online device keeps its level
                    # (the #111 retention path is untouched).
                    device.battery_level = (
                        None if device.is_offline else ds.get("battery_level")
                    )
                    device.is_low_battery = ds.get("is_low_battery", False)
                    # Edge flags: without them every restart re-fires `stale` /
                    # `poor_signal` for conditions that began before it. Stale is only
                    # restorable when last_changed (also persisted) drives staleness;
                    # in last_updated mode age is re-read from HA state each poll.
                    device.is_stale = bool(
                        ds.get("is_stale", False)
                        and self._staleness_threshold > 0
                        and not self._staleness_use_last_updated
                    )
                    try:
                        raw_ss = ds.get("stale_since") if device.is_stale else None
                        if raw_ss:
                            ts = datetime.fromisoformat(raw_ss)
                            if ts.tzinfo is None:
                                ts = ts.replace(tzinfo=timezone.utc)
                            device.stale_since = ts
                    except (ValueError, TypeError):
                        device.stale_since = None
                    device.prev_signal_poor = bool(
                        ds.get("prev_signal_poor", False) and self._signal_enabled
                    )
                    device.signal_edge_restored = device.prev_signal_poor
                    if entity_id in self._entities:
                        self._device_states[entity_id] = device
            # Restore persisted host-stall telemetry so a diagnostics download after a
            # restart (which a host freeze usually prompts) still reflects the stall
            # history instead of reading a fresh 0/null. Accumulates across restarts
            # (seed, not reset). Guarded so a missing key (upgrade) or a corrupt block
            # (hand-edited/bit-rot) degrades to defaults and can never crash load or a
            # later stall's += / max().
            stall = stored.get("stall")
            if isinstance(stall, dict):
                raw_count = stall.get("count")
                if (
                    isinstance(raw_count, int)
                    and not isinstance(raw_count, bool)
                    and raw_count >= 0
                ):
                    self._save_stall_count = raw_count
                raw_wall = stall.get("last_wall_ms")
                if (
                    isinstance(raw_wall, (int, float))
                    and math.isfinite(raw_wall)
                    and raw_wall >= 0
                ):
                    self._last_stall_wall_ms = float(raw_wall)
                raw_at = stall.get("last_at")
                if isinstance(raw_at, str):
                    self._last_stall_at = raw_at
                raw_gc = stall.get("gc_contaminated_count")
                if (
                    isinstance(raw_gc, int)
                    and not isinstance(raw_gc, bool)
                    and raw_gc >= 0
                ):
                    self._gc_contaminated_save_count = raw_gc

    def _retention_seconds(self) -> float:
        """Seconds of availability buckets to retain = longest SELECTED window.

        Bounds RAM, on-disk file, and per-save serialize cost to what the selected
        windows can actually read. 0 when no window is selected (persist nothing).
        The same value feeds the save snapshot and prune (save + load), so RAM is
        never trimmed tighter than the file — a widen-after-narrow (which reloads from
        the file) can only ever recover what the file retained, never less.
        """
        windows = self.entry.data.get(
            CONF_AVAILABILITY_WINDOWS, DEFAULT_AVAILABILITY_WINDOWS
        )
        max_hours = max(
            (AvailabilityStorage._retention_hours(w) for w in windows), default=0
        )
        # +15 min margin (3 buckets) so a boundary eviction never races a read.
        return (max_hours * 3600 + BUCKET_INTERVAL * 3) if max_hours else 0

    async def _async_save_storage(self) -> None:
        """Persist availability data."""
        t_total0 = time.perf_counter()
        device_states_data: dict[str, dict] = {}
        for entity_id, device in self._device_states.items():
            if entity_id not in self._entities:
                continue
            # last_changed is non-None for all active entities after any real
            # state-change event, so this guard includes most monitored devices
            # (broader than pre-PR which only saved offline/low-battery devices).
            # Saves are periodic (SAVE_MIN_INTERVAL, wall-clock) — not per-event.
            if (
                device.is_offline
                or device.cooldown_start is not None
                or device.recently_offline_at is not None
                or device.offline_event_count > 0
                or device.monitored_since is not None
                or device.is_low_battery
                or device.is_stale
                or device.prev_signal_poor
                or device.last_changed is not None
                or device.suppressed_at is not None
            ):
                device_states_data[entity_id] = {
                    "is_offline": device.is_offline,
                    "offline_since": device.offline_since.isoformat()
                    if device.offline_since
                    else None,
                    "cooldown_start": device.cooldown_start.isoformat()
                    if device.cooldown_start
                    else None,
                    "recently_offline_at": device.recently_offline_at.isoformat()
                    if device.recently_offline_at
                    else None,
                    "monitored_since": device.monitored_since.isoformat()
                    if device.monitored_since
                    else None,
                    "suppressed_at": device.suppressed_at.isoformat()
                    if device.suppressed_at
                    else None,
                    "reliability_booked_until": device.reliability_booked_until.isoformat()
                    if device.reliability_booked_until
                    else None,
                    "offline_event_count": device.offline_event_count,
                    "total_offline_seconds": device.total_offline_seconds,
                    "total_suppressed_seconds": device.total_suppressed_seconds,
                    "battery_level": device.battery_level,
                    "is_low_battery": device.is_low_battery,
                    "is_stale": device.is_stale,
                    "stale_since": device.stale_since.isoformat()
                    if device.stale_since
                    else None,
                    "prev_signal_poor": device.prev_signal_poor,
                    "last_changed": device.last_changed.isoformat()
                    if device.last_changed
                    else None,
                }
        # Bound RAM + disk to the longest selected window, drop orphan entities.
        # Same now + retention for prune (RAM) and the snapshot (disk) so they never
        # diverge. prune() MUTATES _buckets so it must stay on the loop; snapshot()
        # then freezes the pruned buckets BY VALUE into a detached structure, and the
        # expensive isoformat/dict build (encode_snapshot) runs in the EXECUTOR so it
        # does not block the loop. HA's async_save → _write_data (the JSON byte-encode
        # AND the atomic disk write) is also off-loop on every supported HA (>=2025.11,
        # async_add_executor_job; no serialize_in_event_loop flag exists to disable).
        #
        # The residual ON-LOOP cost of a save is prune() + snapshot() themselves.
        # Measured, this is CPU-cheap — a few ms even at the per-entity bucket ceiling
        # (a pure __slots__ tuple-copy + one tz-aware datetime compare per bucket). It
        # is NOT what makes a save look slow: issue #145 logged 3051ms for a step whose
        # actual CPU cost was ~0.4ms, because the host froze the event loop mid-span.
        # So the span is timed on BOTH clocks below. (The compact storage format shrinks
        # the on-disk file and the on-loop decode at RESTART, not this span.)
        now = dt_util.utcnow()
        retention_seconds = self._retention_seconds()
        # ON-LOOP span: prune() + snapshot() are the residual event-loop cost of a
        # save (encode + disk write are off-loop). The step is CPU-cheap — a few ms
        # even at the per-entity bucket ceiling (a __slots__ tuple-copy + one tz-aware
        # datetime compare per bucket). It is NOT what makes a save look slow.
        #
        # Two confounders inflate the measured span, and NEITHER is our code:
        #   * A host freeze (OS deschedule, swap) — inflates WALL but not CPU, because
        #     the loop thread was off-CPU. wall >> cpu ⇒ host stalled the loop (branch ii).
        #   * A Python garbage collection firing in-span — inflates BOTH cpu AND wall
        #     roughly equally, because gc runs ON this thread and burns real CPU that
        #     thread_time() counts as ours. A gen-2 sweep of HA's whole-process heap
        #     costs 1-3s on a loaded install (issue #145), dwarfing our ~1ms of work and
        #     landing in whichever save span it coincides with — unrelated to bucket
        #     count. So thread_time() ALONE cannot tell our slow code from an in-span GC.
        # We therefore read gc collection counts across the span: a gen-1/gen-2 collection
        # during the span means the CPU figure is GC-contaminated, not our work, so it must
        # not WARN in our name. (gen-0 is cheap + constant and would over-suppress, so it
        # is ignored.) wall is still timed for the host-stall branch.
        gc_stats_before = [s["collections"] for s in gc.get_stats()]
        t_onloop_wall0 = time.perf_counter()
        t_onloop_cpu0 = time.thread_time()
        self._availability_storage.prune(now, retention_seconds, self._entities)
        frozen = self._availability_storage.snapshot(
            now, retention_seconds, self._entities
        )
        onloop_cpu_ms = (time.thread_time() - t_onloop_cpu0) * 1000
        onloop_wall_ms = (time.perf_counter() - t_onloop_wall0) * 1000
        gc_delta = [
            a - b
            for a, b in zip((s["collections"] for s in gc.get_stats()), gc_stats_before)
        ]
        # gen-1 or gen-2 collected in-span ⇒ CPU is GC-contaminated, not our work.
        gc_ran = len(gc_delta) >= 3 and (gc_delta[1] > 0 or gc_delta[2] > 0)
        bucket_count = sum(len(v) for v in frozen.values())
        # Classify this save's on-loop cost BEFORE building the payload, so the stall
        # counters we persist reflect THIS save (otherwise the save would serialize the
        # pre-increment value and the stall history would lag one save behind).
        # (i) The integration's own code is genuinely slow (high CPU, NO in-span GC) ->
        # WARN with actionable advice. Peak-gated so it cannot spam. For typical groups
        # this ~never fires (the step is sub-millisecond), but it is NOT bounded: prune +
        # snapshot cost scales ~linearly with the total bucket count (entities ×
        # BUCKETS_MAX), so a very large combined group (the entity selector is uncapped)
        # can legitimately reach hundreds of ms to over a second of real CPU — and there
        # the WARN's advice (shorter windows / fewer entities) is genuinely correct. The
        # `not gc_ran` gate is what fixes issue #145: a high-CPU reading caused by a GC
        # completing in the timing window is NOT our code, so it is routed to branch
        # (iii) rather than a false WARN.
        if (
            onloop_cpu_ms > SAVE_SLOW_WARN_CPU_MS
            and not gc_ran
            and onloop_cpu_ms > self._slow_save_warned_peak_cpu_ms
        ):
            self._slow_save_warned_peak_cpu_ms = onloop_cpu_ms
            _LOGGER.warning(
                "[%s] Slow storage save: %.0fms CPU (prune+snapshot), %d buckets. "
                "If this persists, shorter availability windows or fewer monitored "
                "entities will reduce it.",
                self.group_name,
                onloop_cpu_ms,
                bucket_count,
            )
        # (ii) The host froze the loop during the span (high wall, low CPU) — NOT our
        # bug and not actionable on our side, so count it + DEBUG only, never a WARN in
        # our name. Gated on a CPU CEILING (cpu <= the warn threshold) so a genuinely
        # high-CPU save that merely failed the (i) peak-gate is NOT miscounted as a host
        # stall. A pure wall>threshold with low CPU is unambiguously a host stall. This
        # is a ceiling, not a cpu-ratio: it does NOT reintroduce the gap a ratio left
        # (e.g. 600ms CPU / 2100ms wall: 600<=1000 and 2100>2000 → still counted).
        # The counters are persisted (see data["stall"]) so they survive the restart a
        # host freeze usually prompts — the diagnostics download still shows the stall.
        elif (
            onloop_cpu_ms <= SAVE_SLOW_WARN_CPU_MS
            and onloop_wall_ms > SAVE_STALL_DEBUG_MS
        ):
            self._save_stall_count += 1
            self._last_stall_wall_ms = max(
                self._last_stall_wall_ms or 0.0, onloop_wall_ms
            )
            self._last_stall_at = now.isoformat()
            _LOGGER.debug(
                "[%s] Event loop stalled %.0fms wall / %.0fms CPU during a storage "
                "save (host scheduling/GC/swap, not integration work); %d buckets.",
                self.group_name,
                onloop_wall_ms,
                onloop_cpu_ms,
                bucket_count,
            )
        # (iii) High CPU, and a gen-1/gen-2 collection COMPLETED in the observation
        # window (gc_ran). `gc_ran` is process-global: the counter advances for a
        # collection that finished on ANY thread. In the common case the collection ran
        # ON the loop thread (an in-span allocation tripped it; HA's work and the GIL
        # keep most allocation on the loop thread), and its CPU WAS charged to
        # thread_time() as ours — a true false reading. In the rarer case it ran on
        # another thread, thread_time() was NOT inflated by it, so a genuinely slow
        # OUR-code save could be suppressed here by an unrelated collection — a false
        # NEGATIVE. We accept that: the window is narrow, the fail direction is a missing
        # WARN (never a false alarm, never a crash), and it self-heals — the next slow
        # save without a coincident collection WARNs (the peak var is untouched here). We
        # count it (diagnostics-only) rather than log, so a genuinely slow save (a very
        # large group, branch (i) territory) coinciding with a GC is not fully invisible —
        # the counter is the only trace that an otherwise-WARN-worthy save was suppressed.
        # (A genuine-slow save BELOW the recorded peak with no GC also stays silent, but
        # that is the pre-existing peak-gate dedup, not introduced here; _last_save_onloop_
        # cpu_ms still records its cost for diagnostics.)
        elif onloop_cpu_ms > SAVE_SLOW_WARN_CPU_MS and gc_ran:
            self._gc_contaminated_save_count += 1
        # Capture `suppressed` BEFORE the executor await too, so all three persisted
        # fields (availability / device_states / suppressed) reflect the SAME instant
        # — a suppress/unsuppress firing during the encode must not skew the save.
        suppressed_data = {
            entity_id: until.isoformat() if until else None
            for entity_id, until in self._suppressed.items()
            if entity_id in self._entities
        }
        # The snapshot is complete: clear the flag NOW so a change made while the
        # encode/disk write is awaited re-marks it dirty and is saved next time
        # (clearing after the await lost it). A failed/cancelled write re-marks it.
        self._dirty = False
        try:
            availability = await self.hass.async_add_executor_job(
                AvailabilityStorage.encode_snapshot, frozen
            )
            data = {
                "availability": availability,
                "suppressed": suppressed_data,
                "device_states": device_states_data,
                # Host-stall telemetry, persisted so a diagnostics download after the
                # restart a freeze usually triggers still reflects the stall history.
                "stall": {
                    "count": self._save_stall_count,
                    "last_wall_ms": self._last_stall_wall_ms,
                    "last_at": self._last_stall_at,
                    "gc_contaminated_count": self._gc_contaminated_save_count,
                },
            }
            _LOGGER.debug(
                "[%s] Saving storage: %d availability entries, %d suppressed, %d offline device states",
                self.group_name,
                len(data["availability"]),
                len(data["suppressed"]),
                len(device_states_data),
            )
            await self._store.async_save(data)
        except BaseException:
            self._dirty = True
            raise
        # Timing for Diagnostics.
        total_ms = (time.perf_counter() - t_total0) * 1000
        self._last_save_onloop_cpu_ms = onloop_cpu_ms
        self._last_save_onloop_wall_ms = onloop_wall_ms
        self._last_save_total_ms = total_ms
        self._last_save_bucket_count = bucket_count
        self._last_save = now

    @callback
    def _setup_state_listeners(self) -> None:
        """Set up state change listeners for monitored entities."""
        if self._unsub_state_change is not None:
            self._unsub_state_change()

        _LOGGER.debug(
            "[%s] Setting up state listeners for %d entities",
            self.group_name,
            len(self._entities),
        )
        tracked = list(self._entities)
        if self._signal_enabled:
            signal_sensors = [
                m["sensor"] for m in self._signal_map.values() if m.get("sensor")
            ]
            tracked = list(dict.fromkeys(tracked + signal_sensors))
        battery_map = self.entry.data.get(CONF_BATTERY_ENTITY_MAP, {})
        battery_sensors = [v for v in battery_map.values() if v]
        if battery_sensors:
            tracked = list(dict.fromkeys(tracked + battery_sensors))
        self._unsub_state_change = async_track_state_change_event(
            self.hass, tracked, self._handle_state_change
        )

    @callback
    def _resolve_label_membership(self) -> None:
        """Recompute _entities / _non_essential / _signal_map from labels.

        Membership = union of entities carrying one of the group's labels and
        entities of devices carrying one. Non-essential = members that ALSO carry
        the NE label. Signal map is auto-built per member (no per-entity wizard for
        a dynamic set). All synchronous — callers mutate coordinator state without an
        await in between so a refresh/state-change callback can never interleave a
        partial membership (HA's loop is single-threaded).

        Guard: a non-empty label set resolving to ZERO entities is treated as a
        transient registry hiccup — keep the prior membership rather than wipe to
        empty (which would prune every entity's stored history). A genuinely empty
        group is expressed by configuring no labels at all (self._label_ids == []).
        The guard still drops any held member that no longer EXISTS in the entity
        registry (deleted, not merely untagged — ``async_get`` returns None for a
        deletion but an entry for an untag): this frees the one case the hiccup guard
        would otherwise freeze forever — the label removed from its last entity, which
        was then deleted — without reinstating the history-wipe the guard prevents.
        """
        # Full membership = main labels UNION non-essential labels (NE labels ADD
        # members, parity with a classic group's non-essential entity field). The NE
        # set is every resolved member carrying any NE label.
        main_members = resolve_label_members(self.hass, self._label_ids)
        ne_members = (
            resolve_label_members(self.hass, self._non_essential_label)
            if self._non_essential_label
            else []
        )
        resolved = list(dict.fromkeys([*main_members, *ne_members]))
        ne = set(ne_members)
        configured = bool(self._label_ids or self._non_essential_label)

        # Hiccup guard: a non-empty label config resolving to ZERO entities is treated
        # as a transient registry hiccup — keep prior membership rather than wipe
        # history. Still drop held members that no longer EXIST in the registry
        # (deleted, async_get→None) vs merely untagged (keeps the frozen-forever case
        # from stalling).
        if not resolved and configured and self._entities:
            ent_reg = er.async_get(self.hass)
            still_exist = [
                e for e in self._entities if ent_reg.async_get(e) is not None
            ]
            if still_exist != self._entities:
                _LOGGER.debug(
                    "[%s] Empty resolve; dropped %d deleted member(s), kept %d",
                    self.group_name,
                    len(self._entities) - len(still_exist),
                    len(still_exist),
                )
                self._entities = still_exist
                self._non_essential = [
                    e for e in self._non_essential if e in still_exist
                ]
            else:
                _LOGGER.debug(
                    "[%s] Label resolve empty; keeping prior %d members",
                    self.group_name,
                    len(self._entities),
                )
            return
        self._entities = resolved
        self._non_essential = [e for e in resolved if e in ne]
        # Auto-detect a signal sensor per member (no per-entity wizard for a dynamic
        # set), then overlay any stored manual override: a user's explicit
        # signal-sensor/network-type for a member set in options WINS over auto, while
        # members with no override (incl. freshly auto-joined ones) keep auto-detect.
        # Restricted to current members so a stale override for an absent entity stays
        # inert (it re-applies if that entity rejoins).
        auto = build_signal_map(self.hass, resolved)
        stored = self.entry.data.get(CONF_SIGNAL_ENTITY_MAP, {})
        members = set(resolved)
        for eid, mapping in stored.items():
            if eid in members and mapping:
                auto[eid] = mapping
        self._signal_map = auto

    @callback
    def _setup_registry_listeners(self) -> None:
        """Subscribe to registry events so label membership re-resolves live.

        Only label groups listen. Entity- and device-label assignments surface as
        EVENT_ENTITY_REGISTRY_UPDATED / EVENT_DEVICE_REGISTRY_UPDATED (NOT the label
        registry event, which fires only on label create/rename/delete). We listen to
        all three: the two assignment events drive membership, the label event covers
        a monitored label being deleted/renamed.
        """
        if not self._is_label_group:
            return
        self._unsub_registry = [
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._handle_registry_update
            ),
            self.hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED, self._handle_registry_update
            ),
        ]

    @callback
    def _handle_registry_update(self, event: Event) -> None:
        """Debounce registry churn, then re-resolve label membership.

        Bulk label edits (UI multi-select) fire a burst of events; coalesce them into
        one re-resolve via a trailing-edge timer (mirrors _handle_state_change). Both
        the entity- and device-registry UPDATE payloads carry a ``changes`` dict, so an
        'update' that does not touch ``labels`` is skipped cheaply (it can't change
        membership). create/remove carry no changes dict and always re-resolve (a new
        or removed entity/device may join or leave the label set). An entity rename,
        enable/disable or device reassignment also changes membership (the monitored
        id, or whether a disabled entity is resolved at all), so those re-resolve
        too; a plain name or area edit does not.
        """
        if event.data.get("action") == "update" and not (
            _MEMBERSHIP_CHANGE_KEYS & event.data.get("changes", {}).keys()
        ):
            return
        if self._label_refresh_timer is not None:
            self._label_refresh_timer()
        self._label_refresh_timer = async_call_later(
            self.hass, _STATE_CHANGE_DEBOUNCE, self._reresolve_membership
        )

    @callback
    def _reresolve_membership(self, _now: Any) -> None:
        """Re-resolve membership and, if it changed, re-arm everything.

        Synchronous end to end (no await): re-resolve, prune per-entity state for
        departed members (_device_states / _suppressed would otherwise keep ghost
        rows that still surface in collapse maps and count sensors), re-arm state
        listeners over the new set, and push a refresh. Departed members' on-disk
        history is pruned on the next save (same as removing an entity from a static
        group) — accepted v1 behavior.
        """
        self._label_refresh_timer = None
        # A registry event landing after shutdown must not re-resolve/refresh:
        # the async_request_refresh task below runs async_refresh, whose finally
        # re-arms the base poll timer (_unsub_refresh) that super().async_shutdown()
        # cancelled — resurrecting the leaked second coordinator for label groups.
        if self._shutdown_requested:
            return
        before = set(self._entities)
        before_ne = set(self._non_essential)
        self._resolve_label_membership()
        after = set(self._entities)
        after_ne = set(self._non_essential)
        # Refresh when EITHER the membership set OR the essential/non-essential split
        # changed. Tagging an existing member with the NE label (or removing it) leaves
        # the membership set identical but flips its tier — a real change the card must
        # reflect, so membership-only comparison would wrongly skip it.
        if before == after and before_ne == after_ne:
            return
        departed = before - after
        for eid in departed:
            self._device_states.pop(eid, None)
            self._suppressed.pop(eid, None)
        _LOGGER.debug(
            "[%s] Label membership changed: +%d -%d (now %d), non_essential %d->%d",
            self.group_name,
            len(after - before),
            len(departed),
            len(after),
            len(before_ne),
            len(after_ne),
        )
        self._invalidate_collapse()
        self._setup_state_listeners()
        # Schedule the async refresh as a task — this is a sync @callback, so a bare
        # async_request_refresh() call would create an un-awaited coroutine that never
        # runs (and warns), dropping the push until the next poll. A full refresh (not
        # async_set_updated_data) is required: the sweep must run to build DeviceStates
        # for newly-joined members before their state is published.
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _handle_state_change(self, event: Event) -> None:
        """Handle a monitored entity's state change (coalesced group refresh)."""
        entity_id = event.data.get("entity_id", "unknown")
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        _LOGGER.debug(
            "[%s] State change: %s  %s -> %s",
            self.group_name,
            entity_id,
            old_state.state if old_state else "None",
            new_state.state if new_state else "None",
        )
        # Record the real last-seen timestamp from the live event. HA resets
        # state.last_changed on restart, so polling it in _async_update_data
        # would give the boot time. Capturing it here from the event preserves
        # the true last-changed across restarts (persisted in storage).
        if new_state is not None and entity_id in self._device_states:
            ts = new_state.last_changed
            if ts is not None:  # pragma: no branch — HA always sets last_changed
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                self._device_states[entity_id].last_changed = ts
            self._dirty = True
        # Coalesce bursts: a single group-wide trailing-edge timer. Cancel the
        # one pending timer (if any) and re-arm it, so N entities changing within
        # the debounce window trigger exactly ONE refresh instead of N. The
        # per-entity last_changed capture above already ran synchronously, so no
        # entity's data is lost by sharing the timer.
        if self._refresh_timer is not None:
            self._refresh_timer()
        self._refresh_timer = async_call_later(
            self.hass, _STATE_CHANGE_DEBOUNCE, self._debounced_group_refresh
        )

    @callback
    def _debounced_group_refresh(self, _now: Any) -> None:
        """Launch a coalesced refresh after the debounce window settles.

        If a refresh is already in flight, set a flag instead of launching a
        second one — _run_coalesced_refresh re-runs once when it finishes, so an
        event that arrives mid-refresh is never dropped (the drop-window that
        makes HA's Debouncer(immediate=False) unsafe here). Refreshes are thus
        strictly serialized, never overlapping.
        """
        self._refresh_timer = None
        # A debounce timer that fires after shutdown must NOT spawn a refresh:
        # async_refresh's finally re-arms the base poll timer (_unsub_refresh)
        # whenever self._listeners is non-empty, re-creating the leaked-coordinator
        # 30s poll that super().async_shutdown() just cancelled.
        if self._shutdown_requested:
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_again = True
            return
        self._refresh_task = self.hass.async_create_task(self._run_coalesced_refresh())

    async def _run_coalesced_refresh(self) -> None:
        """Run refreshes serially, re-running once if events arrived mid-refresh.

        Using async_refresh() (not async_request_refresh()) keeps HA's Debouncer
        execute-lock out of the path; the trailing guarantee comes from the
        _refresh_again flag set in _debounced_group_refresh.

        Serialization is safe on HA's single-threaded loop: there is no await
        between the _refresh_again check and the finally, so no timer callback can
        run in that gap to spawn a second task that the finally would then orphan.
        _debounced_group_refresh only spawns a task when _refresh_task is None or
        done — never while this loop is between iterations.
        """
        try:
            while True:
                await self.async_refresh()
                if self._refresh_again:
                    self._refresh_again = False
                    continue
                break
        finally:
            self._refresh_task = None

    async def _async_update_data(self) -> EntityAvailabilityData:
        """Update device states and availability."""
        t_refresh0 = time.perf_counter()
        now = datetime.now(timezone.utc)
        elapsed = (
            (now - self._last_update).total_seconds()
            if self._last_update
            else SCAN_INTERVAL
        )
        self._last_update = now
        # Invalidate the per-tick device-collapse memo: registry changes and
        # battery/signal drift can change collapse keys between ticks. The
        # monotonic generation lets combined sensors cheaply detect a new tick.
        self._collapse_map = None

        # Cap elapsed to avoid huge jumps after HA restart or sleep
        # Maximum reasonable elapsed is 2x the scan interval
        elapsed = min(elapsed, SCAN_INTERVAL * 2)

        # (event_name, payload, category) — category in {"offline","stale",
        # "low_battery","poor_signal"}. The count/entities keys for each category
        # are stamped in AFTER the loop from a single O(N) scan per touched
        # category, instead of one scan per transition inside the loop (that was
        # O(N·M) — the second starvation source under a flap storm).
        pending_events: list[tuple[str, dict, str]] = []
        # ponytail: full O(N) sweep every tick recomputes every device even when
        # only K flapped. A dirty-set event path (refresh only changed entities on
        # the debounced run, keep the 30s tick as the full time-based sweep) would
        # cut per-flap cost to O(K). Deferred — the coalesced single-timer refresh
        # already removes the O(N²) fan-out; add the dirty-set if profiling on very
        # large groups still shows the per-tick O(N) scan dominating.

        for entity_id in self._entities:
            state = self.hass.states.get(entity_id)
            if entity_id not in self._device_states:
                self._device_states[entity_id] = DeviceState(
                    entity_id=entity_id, monitored_since=now
                )

            device = self._device_states[entity_id]
            if device.monitored_since is None:
                # Created by suppress_entity before the first tick, or restored
                # without a timestamp (pre-0.8 / corrupt file): start the MTBF
                # uptime clock now instead of reporting MTBF 0.0 forever.
                # (Earliest known timestamp for a restored legacy record, so an
                # open or suppressed outage is not treated as starting after it.)
                device.monitored_since = min(
                    (
                        t
                        for t in (
                            device.offline_since,
                            device.suppressed_at,
                            device.cooldown_start,
                        )
                        if t is not None
                    ),
                    default=now,
                )

            # Set non-essential flag (must be before suppressed continue so both flags are set)
            device.is_non_essential = entity_id in self._non_essential

            # Collapse provenance: WHICH sensor supplies battery/signal (static config,
            # not a live value). Must be set BEFORE the suppressed continue below, else
            # a suppressed same-device sibling keeps stale/None sources and mis-splits
            # from its unsuppressed twin for a cycle. Also set the signal unit here for
            # the same reason (it rides the collapse decision).
            device.battery_source = (
                self._get_battery_source(entity_id)
                if self._battery_threshold > 0
                else None
            )
            device.signal_source = self._get_signal_source(entity_id)
            device.signal_unit = self._signal_unit_of(entity_id)

            # Restore suppression from loaded data
            if entity_id in self._suppressed and not device.is_suppressed:
                device.is_suppressed = True
                device.suppress_until = self._suppressed[entity_id]
                # Fallback onset stamp: the persisted suppressed_at (restored above)
                # is the TRUE onset and is preferred. Only stamp `now` when none was
                # persisted (e.g. suppression predates this field) — otherwise a cold
                # restore would reset the clock to restart-time and over-count the
                # observed outage window.
                if device.suppressed_at is None:
                    device.suppressed_at = now

            # Check suppression expiry
            if (
                device.is_suppressed
                and device.suppress_until
                and now > device.suppress_until
            ):
                _LOGGER.debug(
                    "[%s] Suppression expired for %s", self.group_name, entity_id
                )
                # Book the observed pre-suppression portion now (if still offline),
                # before clearing suppressed_at — else the normal recovery below
                # would book the suppressed span too (Finding 1).
                # Window ended at `until`, not at the (possibly much later, e.g.
                # after a restart) tick that noticed it: both the pre-suppression
                # booking/fence and the suppressed span end there, so [until, now]
                # accrues as observed time (downtime if still offline).
                end = min(now, device.suppress_until)
                # Legacy file with no persisted onset: the restore fallback stamped
                # suppressed_at=now, past `until`. Clamp so booking/fence agree and
                # [until, now] is booked once.
                if device.suppressed_at and device.suppressed_at > end:
                    device.suppressed_at = end
                self._book_observed_pre_suppression(device, end)
                device.total_suppressed_seconds += self._suppressed_span(device, end)
                device.suppression_gap_from = device.suppressed_at
                device.is_suppressed = False
                device.suppress_until = None
                device.suppressed_at = None
                self._suppressed.pop(entity_id, None)
                self._dirty = True

            elif not device.is_suppressed and device.suppressed_at is not None:
                # Self-heal a leftover stamp (pre-0.8.3 file whose suppression
                # was dropped on load): nothing is suppressed, nothing to book.
                device.suppressed_at = None
                self._dirty = True

            # Skip suppressed devices for availability tracking;
            # clear degraded/stale flags so suppressed entities don't surface
            if device.is_suppressed:
                device.is_degraded = False
                device.is_stale = False
                device.is_low_battery = False
                # Clear stale offline flag if entity recovered while suppressed;
                # done silently — no event fires for a suppressed transition. Book
                # the OBSERVED (pre-suppression) portion of the outage into the
                # reliability counters so a suppressed-spanning outage isn't a 0-second
                # phantom repair (which would drag MTTR to 0) — but NOT the suppressed
                # portion, since the availability%/bucket path records nothing while
                # suppressed (counting it would make MTTR disagree with availability%).
                is_bad = state is None or state.state in self._bad_states
                if not is_bad:
                    # A bad spell that ended while suppressed is over: a stale
                    # cooldown_start would back-date the NEXT spell (and its booked
                    # pre-suppression downtime) to this dead one.
                    device.cooldown_start = None
                if not is_bad and device.is_offline:
                    if device.offline_since is not None:
                        # Observed window = [eff_start, suppressed_at]. eff_start
                        # clamps to monitored_since (F1) and the delta floors at 0
                        # (F4). suppressed_at None (shouldn't happen while suppressed,
                        # but be safe) ⇒ treat as no observed downtime.
                        eff_start = device.offline_since
                        if (
                            device.monitored_since
                            and device.monitored_since > eff_start
                        ):
                            eff_start = device.monitored_since
                        # Multi-cycle: if an earlier observed portion of THIS outage
                        # was already booked (a prior suppress→unsuppress cycle set
                        # reliability_booked_until), start from there so we don't
                        # re-book it or re-walk the earlier suppressed span (mirrors
                        # the normal-recovery clamp).
                        if (
                            device.reliability_booked_until
                            and device.reliability_booked_until > eff_start
                        ):
                            eff_start = device.reliability_booked_until
                        if device.suppressed_at is not None:
                            observed = (
                                device.suppressed_at - eff_start
                            ).total_seconds()
                        else:
                            observed = 0.0
                        if observed > 0:
                            # Outage opened and was observed before suppression began:
                            # a real (partial) outage. Book the observed seconds; the
                            # count bumped at OPEN stays as its owning event.
                            device.last_downtime_seconds = observed
                            device.total_offline_seconds += observed
                        else:
                            # Outage never observed unsuppressed (suppressed_at <=
                            # eff_start — only reachable when reset_statistics
                            # re-clocked offline_since past an earlier suppression).
                            # Treat as never-opened: remove the counted event. max(0)
                            # floors the counter — several interacting fixes must keep
                            # it ≥0, and a negative would feed completed = count −
                            # (1 if offline) → divide-by-negative → garbage.
                            device.offline_event_count = max(
                                0, device.offline_event_count - 1
                            )
                    device.is_offline = False
                    device.offline_since = None
                    device.recently_offline_at = None
                    device.cooldown_start = None
                    device.reliability_booked_until = None
                _LOGGER.debug(
                    "[%s] Skipping suppressed entity %s (until=%s)",
                    self.group_name,
                    entity_id,
                    device.suppress_until,
                )
                continue

            # Determine if device is in a bad state
            is_bad = state is None or state.state in self._bad_states

            # Battery check — retain last-known level across single-poll sensor
            # flaps while the entity is healthy (RTL-SDR/MQTT/Zigbee batteries
            # report "unknown" for a poll while online). The stale level is
            # cleared at the offline TRANSITION below (not here): the clear must
            # ride the same coordinator write as the offline_count change, or the
            # write-dedup drops it (battery_levels is unrecorded and stripped from
            # the dedup comparison, so a poll that changes only battery_levels is
            # skipped and the card shows a stale % indefinitely).
            # NOT gated on is_bad here: after an HA restart, tracked entities are
            # transiently unavailable/unknown before their first poll while the
            # device is not yet offline (is_offline restored False, offline
            # suppressed during startup grace) — clearing on is_bad wiped the
            # restored battery_level on every restart until a manual reload (#111).
            fresh_level = (
                self._get_battery_level(entity_id)
                if self._battery_threshold > 0
                else None
            )
            if fresh_level is not None:
                device.battery_level = fresh_level
            battery_low = (
                self._battery_threshold > 0
                and device.battery_level is not None
                and device.battery_level < self._battery_threshold
            )
            # De-jitter: once low, stay low until the level clears the threshold by
            # BATTERY_HYSTERESIS — a reading resting on the boundary won't flip the
            # flag (and its recorded count) every poll.
            if (
                device.is_low_battery
                and self._battery_threshold > 0
                and device.battery_level is not None
                and device.battery_level < self._battery_threshold + BATTERY_HYSTERESIS
            ):
                battery_low = True
            if self._battery_threshold <= 0:
                # Battery monitoring off: silently drop any flag/level restored from
                # storage (or left from before the threshold was set to 0). No
                # battery_ok event — nothing is monitored — and the flag can't stick.
                device.is_low_battery = False
                device.battery_level = None

            # Signal check — always clear level when sensor unavailable. Unlike
            # battery (which retains last-known while the entity is healthy),
            # signal has no retain-branch: no stale value is ever shown.
            if self._signal_enabled:
                fresh_signal = self._get_signal_level(entity_id)
                device.signal_level = fresh_signal
                # signal_unit already set above (before the suppressed continue) so it
                # stays consistent with signal_source for the collapse decision.
                if fresh_signal is not None:
                    candidate = self._classify_signal(
                        entity_id, fresh_signal, device.signal_quality
                    )
                    device.signal_quality = self._commit_signal(device, candidate, now)
                else:
                    # Sensor unavailable: no quality shown, and any in-flight debounce
                    # is abandoned (a cross can't persist across a None gap).
                    device.signal_pending_poor = None
                    device.signal_pending_since = None
                    device.signal_quality = None

            # Seed on first encounter; real updates come from _handle_state_change.
            if device.last_changed is None and state:
                ts = state.last_changed
                if ts is not None:  # pragma: no branch — HA always sets last_changed
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    device.last_changed = ts
                    self._dirty = True

            # Staleness check. Uses last_updated when configured (advances on any
            # state write, including unchanged-value reports); otherwise last_changed.
            # Only a REACHABLE entity can be stale: a bad-state (offline/cooldown)
            # entity is never flagged, so a long outage fires no `stale`.
            is_stale = False
            stale_ts = None
            if self._staleness_threshold > 0 and state and not is_bad:
                # last_updated advances on same-value writes that never fire
                # state_changed, so read directly from HA state each poll.
                stale_ts = (
                    state.last_updated
                    if self._staleness_use_last_updated
                    else device.last_changed
                )
                if stale_ts:  # pragma: no branch
                    if stale_ts.tzinfo is None:  # pragma: no cover
                        stale_ts = stale_ts.replace(tzinfo=timezone.utc)
                    age = (now - stale_ts).total_seconds() / 60
                    # De-jitter: enter stale above threshold; once stale, stay stale
                    # until age falls below the exit threshold, so an age hovering on
                    # the boundary won't flip the flag every poll. The band is capped
                    # at half the threshold so it can never reach 0 (which would trap a
                    # freshly-recovered entity, age≈0, as permanently stale).
                    band = min(STALENESS_HYSTERESIS, self._staleness_threshold / 2)
                    exit_threshold = self._staleness_threshold - band
                    if age > self._staleness_threshold or (
                        device.is_stale and age > exit_threshold
                    ):
                        is_stale = True
                        _LOGGER.debug(
                            "[%s] %s is stale: last activity %.1f min ago (threshold=%d min)",
                            self.group_name,
                            entity_id,
                            age,
                            self._staleness_threshold,
                        )

            # Cooldown logic
            if is_bad:
                if device.cooldown_start is None:
                    _lc = state.last_changed if state and state.last_changed else None
                    if _lc is not None and _lc.tzinfo is None:
                        _lc = _lc.replace(tzinfo=timezone.utc)
                    device.cooldown_start = (
                        _lc if _lc is not None and _lc < now else now
                    )
                    _LOGGER.debug(
                        "[%s] %s entered bad state (%s), cooldown started",
                        self.group_name,
                        entity_id,
                        state.state if state else "unavailable",
                    )
                cooldown_elapsed = (now - device.cooldown_start).total_seconds()
                in_grace = (
                    self._startup_time is not None
                    and (now - self._startup_time).total_seconds()
                    < STARTUP_GRACE_PERIOD
                )
                if cooldown_elapsed >= self._cooldown:
                    if not device.is_offline and not in_grace:
                        _LOGGER.debug(
                            "[%s] %s went OFFLINE (cooldown=%.0fs elapsed, since=%s)",
                            self.group_name,
                            entity_id,
                            cooldown_elapsed,
                            device.cooldown_start,
                        )
                        device.is_offline = True
                        device.offline_since = device.cooldown_start
                        device.recently_offline_at = now
                        device.offline_event_count += 1
                        # Clear a stale battery % on the same pass as the offline
                        # transition, but ONLY when there is no fresh reading:
                        # a dead-battery device reads its own sensor as "unknown"
                        # (fresh_level None) and a "100%" next to a 23h-offline
                        # row is misleading (#103). A device whose battery sensor
                        # is still reporting while the tracked entity is offline
                        # keeps its last-known level (the retain contract, EC59).
                        # Doing it here (not in the battery block above) means the
                        # clear rides the same coordinator write as
                        # offline_event_count — battery_levels is unrecorded and
                        # stripped from the write-dedup compare, so a clear on a
                        # later quiet poll would be skipped and the stale % would
                        # linger indefinitely (#111 follow-up).
                        # ponytail: if a MAPPED/companion battery sensor outlives
                        # the tracked entity and dies only after this edge, the
                        # already-offline device never re-edges, so its last % is
                        # kept until recovery→offline re-edges the clear or a
                        # restart re-runs the restore guard. Cosmetic (device is
                        # already offline) and narrow (divergent-sensor setups);
                        # a dedup-safe clear on a quiet poll would reopen the
                        # write-amp trap this whole change closes — not worth it.
                        if fresh_level is None:
                            device.battery_level = None
                        pending_events.append(
                            (
                                EVENT_OFFLINE,
                                {
                                    "entity_id": entity_id,
                                    "group": self.group_name,
                                    "entry_id": self.entry.entry_id,
                                    "offline_since": device.offline_since.isoformat()
                                    if device.offline_since
                                    else None,
                                },
                                "offline",
                            )
                        )
                    elif in_grace:
                        _LOGGER.debug(
                            "[%s] %s cooldown elapsed but still in startup grace period",
                            self.group_name,
                            entity_id,
                        )
                else:
                    # Still in cooldown - record as online
                    _LOGGER.debug(
                        "[%s] %s in cooldown: %.0fs / %ds elapsed",
                        self.group_name,
                        entity_id,
                        cooldown_elapsed,
                        self._cooldown,
                    )
                    self._availability_storage.record_online(
                        entity_id,
                        self._with_unsuppress_gap(device, elapsed, elapsed, now),
                        now,
                    )
            else:
                # Device is online
                if device.is_offline:
                    _LOGGER.debug(
                        "[%s] %s RECOVERED (was offline since %s, downtime=%.0fs)",
                        self.group_name,
                        entity_id,
                        device.offline_since,
                        (now - device.offline_since).total_seconds()
                        if device.offline_since
                        else 0,
                    )
                    device.last_recovery = now
                    if device.offline_since:
                        # downtime_seconds on the event payload is the FULL physical
                        # outage (backdated to cooldown start, BEHAVIOR_REFERENCE
                        # §3). The reliability booking, though, clamps the start to
                        # the monitored window (F1 — can't be down before we watched)
                        # and floors the delta at 0 (F4 — a backward clock jump must
                        # never book negative downtime). Local eff_start, never mutate
                        # offline_since (bucket path + payload read the real value).
                        device.last_downtime_seconds = (
                            now - device.offline_since
                        ).total_seconds()
                        eff_start = device.offline_since
                        if (
                            device.monitored_since
                            and device.monitored_since > eff_start
                        ):
                            eff_start = device.monitored_since
                        # If a mid-outage suppression already booked the observed
                        # pre-suppression portion (reliability_booked_until set at
                        # the suppression-END edge), book only the remainder from
                        # there — never re-walk the suppressed span or re-add the
                        # pre-portion (Finding 1 fix, option C).
                        book_start = eff_start
                        if (
                            device.reliability_booked_until
                            and device.reliability_booked_until > book_start
                        ):
                            book_start = device.reliability_booked_until
                        device.total_offline_seconds += max(
                            0.0, (now - book_start).total_seconds()
                        )
                    device.is_offline = False
                    device.offline_since = None
                    device.recently_offline_at = None
                    device.reliability_booked_until = None
                    pending_events.append(
                        (
                            EVENT_RECOVERED,
                            {
                                "entity_id": entity_id,
                                "group": self.group_name,
                                "entry_id": self.entry.entry_id,
                                "downtime_seconds": device.last_downtime_seconds,
                            },
                            "offline",
                        )
                    )
                elif device.reliability_booked_until is not None:
                    # Fence from a suppression that ended while bad, but the outage
                    # never opened (recovered within cooldown): drop it so it can't
                    # clamp a later, unrelated outage.
                    device.reliability_booked_until = None
                    self._dirty = True
                device.cooldown_start = None
                storage = self._availability_storage
                online_s = elapsed
                if not storage.buckets.get(entity_id):
                    # ponytail: first bucket ever has a fixed 300 s total, so the
                    # unobserved lead-in of the slot would read as offline (a
                    # healthy new entity at ~10% for 5 min). Credit it with this
                    # first observed (online) state. Sum, not max: each tick's elapsed
                    # lands in the bucket holding its END, so the slot's missing
                    # time is exactly the lead-in. Survives the compact format.
                    slot = storage._get_interval_start(now)
                    online_s += (now - slot).total_seconds()
                storage.record_online(
                    entity_id,
                    self._with_unsuppress_gap(device, online_s, elapsed, now),
                    now,
                )

            # Record offline time (offline seconds are implicitly tracked
            # as total_seconds - online_seconds in the bucket).
            # Skip if still in cooldown — recorded as online above.
            if device.is_offline and not (
                is_bad
                and device.cooldown_start is not None
                and (now - device.cooldown_start).total_seconds() < self._cooldown
            ):
                self._availability_storage.record_offline(entity_id, elapsed, now)
            # Unsuppress-edge marker is one-shot: an offline edge leaves the gap
            # offline (observed state), and it must never credit a later slot.
            device.suppression_gap_from = None

            # Degraded = not offline but battery low or stale
            if is_stale and not device.is_stale:
                device.is_stale = True
                device.stale_since = stale_ts or now
                pending_events.append(
                    (
                        EVENT_STALE,
                        {
                            "entity_id": entity_id,
                            "group": self.group_name,
                            "entry_id": self.entry.entry_id,
                            "stale_since": device.stale_since.isoformat(),
                        },
                        "stale",
                    )
                )
            elif (
                not is_stale
                and device.is_stale
                and is_bad
                and self._startup_time is not None
                and (now - self._startup_time).total_seconds() < STARTUP_GRACE_PERIOD
            ):
                # Restored stale flag + entity still unavailable right after boot: it
                # cannot be judged yet. Hold the flag, or the restart fires a bogus
                # stale_recovered and then re-fires stale once the entity loads.
                pass
            elif not is_stale and device.is_stale:
                device.is_stale = False
                pending_events.append(
                    (
                        EVENT_STALE_RECOVERED,
                        {
                            "entity_id": entity_id,
                            "group": self.group_name,
                            "entry_id": self.entry.entry_id,
                            # Onset, not the recovery write that just reset age.
                            "stale_since": (
                                device.stale_since or stale_ts or now
                            ).isoformat(),
                        },
                        "stale",
                    )
                )
            else:
                device.is_stale = is_stale
            if battery_low and not device.is_low_battery:
                device.is_low_battery = True
                pending_events.append(
                    (
                        EVENT_LOW_BATTERY,
                        {
                            "entity_id": entity_id,
                            "group": self.group_name,
                            "entry_id": self.entry.entry_id,
                            "battery_level": device.battery_level,
                        },
                        "low_battery",
                    )
                )
            elif (
                not battery_low
                and device.is_low_battery
                and device.battery_level is not None
            ):
                device.is_low_battery = False
                pending_events.append(
                    (
                        EVENT_BATTERY_OK,
                        {
                            "entity_id": entity_id,
                            "group": self.group_name,
                            "entry_id": self.entry.entry_id,
                            "battery_level": device.battery_level,
                        },
                        "low_battery",
                    )
                )
            else:
                # Freeze the flag when battery_level is None (unknown/dead): only a
                # fresh numeric reading >= threshold clears low via the elif above.
                # Without the `is not None` guard, clearing a dead low battery to
                # None makes battery_low False and fires a spurious "battery
                # recovered" event.
                device.is_low_battery = battery_low or device.is_low_battery
            device.is_degraded = (not device.is_offline) and (battery_low or is_stale)

            # Signal quality transition events
            if self._signal_enabled and (
                device.signal_edge_restored and device.signal_quality is None
            ):
                # Restored edge, no reading yet: keep prev_signal_poor as is. If the
                # sensor never comes back (startup grace over), drop it silently.
                if (
                    self._startup_time is not None
                    and (now - self._startup_time).total_seconds()
                    >= STARTUP_GRACE_PERIOD
                ):
                    device.prev_signal_poor = False
                    device.signal_edge_restored = False
            elif self._signal_enabled:
                device.signal_edge_restored = False
                signal_poor = device.signal_quality == "poor"
                was_poor = device.prev_signal_poor
                if signal_poor and not was_poor:
                    pending_events.append(
                        (
                            EVENT_POOR_SIGNAL,
                            {
                                "entity_id": entity_id,
                                "group": self.group_name,
                                "entry_id": self.entry.entry_id,
                                "signal_level": device.signal_level,
                                "signal_quality": device.signal_quality,
                            },
                            "poor_signal",
                        )
                    )
                elif not signal_poor and was_poor:
                    pending_events.append(
                        (
                            EVENT_SIGNAL_OK,
                            {
                                "entity_id": entity_id,
                                "group": self.group_name,
                                "entry_id": self.entry.entry_id,
                                "signal_level": device.signal_level,
                                "signal_quality": device.signal_quality,
                            },
                            "poor_signal",
                        )
                    )
                device.prev_signal_poor = signal_poor

        # Mark dirty; persist at most once per SAVE_MIN_INTERVAL (wall-clock).
        # Gating on elapsed time, not a tick count, keeps the save rate a pure
        # ceiling regardless of how many state-change refreshes a busy group
        # fires. First dirty tick (_last_save is None) saves immediately to seed.
        # Refresh timing (Diagnostics only — the O(N) sweep cost, excluding the
        # save below which is timed on its own). No warn path here; the save warn
        # is the single load-bearing one.
        self._last_refresh_ms = (time.perf_counter() - t_refresh0) * 1000
        self._dirty = True
        if (
            self._last_save is None
            or (now - self._last_save).total_seconds() >= SAVE_MIN_INTERVAL
        ):
            try:
                await self._async_save_storage()
            except Exception:  # noqa: BLE001
                _LOGGER.warning(
                    "[%s] Failed to save storage — will retry next tick",
                    self.group_name,
                )

        # Stamp per-category count/entities once per touched category, then fire.
        # Each list reflects FINAL device_states (all transitions in this sweep
        # applied) — for a single transition per sweep this is byte-identical to
        # the old per-site build; for multiple transitions in one sweep the lists
        # are now consistent across every event rather than reflecting whichever
        # partial mid-loop state existed at each site.
        touched = {cat for _, _, cat in pending_events}
        category_ids: dict[str, list[str]] = {}
        if "offline" in touched:
            category_ids["offline"] = self._offline_entity_ids()
        if "stale" in touched:
            category_ids["stale"] = self._stale_entity_ids()
        if "low_battery" in touched:
            category_ids["low_battery"] = self._low_battery_entity_ids()
        if "poor_signal" in touched:
            category_ids["poor_signal"] = self._poor_signal_entity_ids()
        for _event_name, payload, cat in pending_events:
            ids = category_ids[cat]
            payload[f"{cat}_count"] = len(ids)
            # Copy per payload: sibling events of the same category must not alias
            # one list object (a consumer mutating a fired payload would corrupt them).
            payload[f"{cat}_entities"] = list(ids)

        try:
            for event_name, payload, _cat in pending_events:
                self.hass.bus.async_fire(event_name, payload)
        except Exception:  # pragma: no cover
            _LOGGER.warning("[%s] Failed to fire event", self.group_name, exc_info=True)

        # Bump after all state recomputation so combined sensors reading
        # collapse_generation see a generation that matches the finished device_states.
        self._collapse_generation += 1

        return EntityAvailabilityData(
            devices=dict(self._device_states),
            buckets=dict(self._availability_storage.buckets),
        )

    @property
    def collapse_active(self) -> bool:
        """Return True when device-collapse should apply to this group's values.

        Gated on BOTH collapse_devices AND use_device_names — collapse is a no-op
        unless device names are enabled (device identity drives the merge).
        """
        return self.entry.data.get(
            CONF_COLLAPSE_DEVICES, DEFAULT_COLLAPSE_DEVICES
        ) and self.entry.data.get(CONF_USE_DEVICE_NAMES, DEFAULT_USE_DEVICE_NAMES)

    def _collapsed_map(self) -> dict[str, str]:
        """Return {entity_id -> representative entity_id}, memoized per update tick.

        Delegates to the shared collapse_representatives helper. When collapse is
        inactive, every entity maps to itself (identity), so callers need no
        special-casing.
        """
        if self._collapse_map is not None:
            return self._collapse_map
        if not self.collapse_active:
            self._collapse_map = {eid: eid for eid in self._device_states}
            return self._collapse_map
        self._collapse_map = collapse_representatives(self.hass, self._device_states)
        return self._collapse_map

    def _representatives_matching(
        self, predicate: Callable[[DeviceState], bool]
    ) -> list[str]:
        """Return one entity_id per device whose members satisfy predicate.

        A device is counted once per category iff ANY of its collapsed members
        matches — so a device with an offline sibling AND a stale sibling appears
        in BOTH the offline and stale lists (each represented by a matching
        member), rather than only the single global representative's category.
        Within a device the first matching member (insertion order) is emitted.
        When collapse is inactive, rep_of maps every entity to itself, so this is
        identical to filtering every entity per-entity (pre-collapse behavior).

        Note: the emitted ID is the first entity that satisfies the predicate,
        which may differ from the global representative in entities_collapsed
        (worst-severity member). Example: device has eid_a (stale) and eid_b
        (offline, worse → global rep). entities_collapsed = [eid_b]; but
        stale_entities = [eid_a] because eid_b does not satisfy the stale
        predicate. Automations cross-referencing per-category lists against
        entities_collapsed should match by device rather than by entity_id.
        """
        rep_of = self._collapsed_map()
        seen_device: set[str] = set()
        result: list[str] = []
        for eid, d in self._device_states.items():
            if not predicate(d):
                continue
            device = rep_of.get(eid, eid)
            if device in seen_device:
                continue
            seen_device.add(device)
            result.append(eid)
        return result

    def representative_states_matching(
        self, predicate: Callable[[DeviceState], bool]
    ) -> list[DeviceState]:
        """Return representative DeviceStates matching predicate (device-collapsed when active).

        Sensors that format device rows (names, battery %) iterate these instead of
        raw device_states so their counts/rows reflect the collapse.
        """
        return [
            self._device_states[eid]
            for eid in self._representatives_matching(predicate)
        ]

    def collapsed_map(self) -> dict[str, str]:
        """Return the memoized {entity_id -> representative} map (public accessor).

        Thin wrapper over the per-tick-memoized ``_collapsed_map`` so callers that
        run many predicates over one device set (e.g. the combined group-breakdown
        build) can resolve the collapse ONCE and dedup per category themselves,
        instead of re-entering ``representative_states_matching`` per predicate.
        Identity map when collapse is inactive.
        """
        return self._collapsed_map()

    def collapsed_entities(self) -> list[str]:
        """Return monitored entities collapsed to one representative per device-key.

        Preserves monitored_entities order. When collapse is inactive, returns the
        full membership unchanged. This is the row source the card renders, so
        len(filtered representatives) == visible rows for every category.
        """
        rep_of = self._collapsed_map()
        seen: set[str] = set()
        result: list[str] = []
        for eid in self._entities:
            rep = rep_of.get(eid, eid)
            if rep in seen:
                continue
            seen.add(rep)
            result.append(rep)
        return result

    def collapsed_member_map(self) -> dict[str, list[str]]:
        """Return {representative_entity_id -> [all member entity_ids]} when collapse is active.

        Empty when collapse is inactive. Each list is ordered: representative first,
        remaining members in _collapsed_map insertion order. Rep is always present in
        eids (collapse_representatives maps every entity including the rep to itself),
        so the [rep, *rest] construction is safe.

        NOTE: CombinedGroupSensor builds its own row_members inline from merged_states
        rather than calling this method (it has a different key space). Keep both
        implementations semantically in sync when changing collapse logic.
        """
        if not self.collapse_active:
            return {}
        rep_of = self._collapsed_map()
        members: dict[str, list[str]] = {}
        for eid, rep in rep_of.items():
            members.setdefault(rep, []).append(eid)
        # Only emit entries with >1 member — singleton rows are trivial/unchanged.
        return {
            rep: [rep, *[e for e in eids if e != rep]]
            for rep, eids in members.items()
            if len(eids) > 1
        }

    def _offline_entity_ids(self) -> list[str]:
        """Return offline, non-suppressed, essential entity_ids (device-collapsed when active)."""
        return self._representatives_matching(
            lambda d: d.is_offline and not d.is_suppressed and not d.is_non_essential
        )

    def _low_battery_entity_ids(self) -> list[str]:
        """Return low-battery, non-suppressed, essential entity_ids (device-collapsed when active)."""
        return self._representatives_matching(
            lambda d: (
                d.is_low_battery and not d.is_suppressed and not d.is_non_essential
            )
        )

    def _stale_entity_ids(self) -> list[str]:
        """Return stale, non-suppressed, essential entity_ids (device-collapsed when active)."""
        return self._representatives_matching(
            lambda d: d.is_stale and not d.is_suppressed and not d.is_non_essential
        )

    def _get_battery_level(self, entity_id: str) -> int | None:
        """Get battery level for an entity using configured mapping or auto-detection."""
        # Explicit mapping wins over own-state: the user owns this field, so a
        # configured mapping (even an entity mapped to itself) is authoritative.
        # An unmapped entity falls through to the own-state device_class=battery
        # branch below.
        battery_map = self.entry.data.get(CONF_BATTERY_ENTITY_MAP)
        if battery_map is not None and entity_id in battery_map:
            mapped = battery_map[entity_id]
            if not mapped:
                return None
            bat_state = self.hass.states.get(mapped)
            if bat_state and bat_state.state not in ("unavailable", "unknown", None):
                # binary_sensor battery: "on" = low (0%), "off" = ok (100%)
                if mapped.startswith("binary_sensor."):
                    level = 0 if bat_state.state == "on" else 100
                else:
                    level = self._parse_battery_state(bat_state.state)
                _LOGGER.debug(
                    "[%s] Battery for %s via map->%s: %s%%",
                    self.group_name,
                    entity_id,
                    mapped,
                    level,
                )
                return level
            return None

        state = self.hass.states.get(entity_id)
        if (
            state
            and state.attributes.get("device_class") == "battery"
            and state.state not in ("unavailable", "unknown", None)
        ):
            level = self._parse_battery_state(state.state)
            _LOGGER.debug(
                "[%s] Battery for %s via own state (device_class=battery): %s%%",
                self.group_name,
                entity_id,
                level,
            )
            return level

        # Auto-detection fallback: no map or entity not in map
        if state and state.attributes:
            # `is not None`, not `or`: a real 0% reading (dead battery) is falsy and
            # must NOT fall through to a sibling/guessed sensor (that would silently
            # report another sensor's level for a flat battery). Also keeps this branch
            # aligned with _get_battery_source, so value and provenance can't diverge.
            battery = state.attributes.get("battery_level")
            if battery is None:
                battery = state.attributes.get("battery")
            if battery is not None:
                level = self._parse_battery_state(str(battery).replace("%", ""))
                _LOGGER.debug(
                    "[%s] Battery for %s via attribute: %s%%",
                    self.group_name,
                    entity_id,
                    level,
                )
                return level

        battery_from_registry = self._get_battery_from_device_registry(entity_id)
        if battery_from_registry is not None:
            _LOGGER.debug(
                "[%s] Battery for %s via device registry: %s%%",
                self.group_name,
                entity_id,
                battery_from_registry,
            )
            return battery_from_registry

        parts = entity_id.split(".", 1)
        if len(parts) == 2:  # pragma: no branch
            battery_entity = f"sensor.{parts[1]}_battery"
            bat_state = self.hass.states.get(battery_entity)
            if bat_state and bat_state.state not in ("unavailable", "unknown", None):
                level = self._parse_battery_state(bat_state.state)
                _LOGGER.debug(
                    "[%s] Battery for %s via guessed entity %s: %s%%",
                    self.group_name,
                    entity_id,
                    battery_entity,
                    level,
                )
                return level

        return None

    @staticmethod
    def _parse_battery_state(value: str) -> int | None:
        """Parse a battery state string into an integer level."""
        if value.lower() == "low":
            return 0
        try:
            return int(float(value))
        except (ValueError, TypeError):
            return None

    def _battery_sibling_of(
        self, entity_id: str, *, require_usable_state: bool = False
    ) -> str | None:
        """Return the entity_id of a device_class=battery sibling on the same device.

        Single sibling-selection path shared by the value getter (registry branch) and
        the source getter, so the two can't drift onto different sensors. Iterates the
        device's entities in registry order and returns the first battery sibling.

        ``require_usable_state=True`` (value path) skips a sibling whose state is
        unavailable/unknown/None or doesn't parse to a level, so the level actually
        comes back — matching where a usable reading lives. ``False`` (source path,
        default) is provenance-only and availability-blind: which sensor supplies the
        battery doesn't change because it blipped unavailable, and a source flipping to
        None mid-blip would wildcard-merge and flap the identity this collapse
        stabilizes. Returns the sibling's entity_id, or None.
        """
        ent_reg = er.async_get(self.hass)
        entry = ent_reg.async_get(entity_id)
        if not entry or not entry.device_id:
            return None
        for ent in er.async_entries_for_device(ent_reg, entry.device_id):
            if ent.entity_id == entity_id:
                continue
            if ent.original_device_class != SensorDeviceClass.BATTERY and (
                ent.device_class != SensorDeviceClass.BATTERY
            ):
                continue
            if require_usable_state:
                bat_state = self.hass.states.get(ent.entity_id)
                if not bat_state or bat_state.state in ("unavailable", "unknown", None):
                    continue
                if self._parse_battery_state(bat_state.state) is None:
                    continue
            return ent.entity_id
        return None

    def _get_battery_from_device_registry(self, entity_id: str) -> int | None:
        """Look up battery level via the device registry (shared sibling selection)."""
        sibling = self._battery_sibling_of(entity_id, require_usable_state=True)
        if sibling is None:
            return None
        bat_state = self.hass.states.get(sibling)
        # Selection already guaranteed a usable, parseable state.
        return self._parse_battery_state(bat_state.state)

    def _get_signal_level(self, entity_id: str) -> int | None:
        """Get signal level from the configured signal sensor for an entity."""
        mapping = self._signal_map.get(entity_id)
        if not mapping:
            return None
        sensor_id = mapping.get("sensor", "")
        if not sensor_id:
            return None
        state = self.hass.states.get(sensor_id)
        if not state or state.state in ("unavailable", "unknown"):
            return None
        try:
            return int(float(state.state))
        except (ValueError, TypeError):
            return None

    def _get_battery_source(self, entity_id: str) -> str | None:
        """Return WHICH sensor supplies this entity's battery (collapse provenance).

        Mirrors _get_battery_level's precedence branch-for-branch so the source always
        matches the value's origin (drift between the two would resurface the wrong-merge
        bug this prevents): explicit map → the mapped sensor; own device_class=battery
        state → own id; own battery_level/battery attribute → own id; a sibling
        device_class=battery entity on the same device → that sibling; the guessed
        ``sensor.<slug>_battery`` entity → that guess. None means "no known source" and
        acts as a wildcard in the collapse meet — so two DISTINCT batteries on one device
        each resolve to a concrete, different id and never wrongly merge into one row.

        Provenance is deliberately NOT gated on the source being currently available
        (unlike the value path, which must clear on unavailable): which sensor supplies
        the battery doesn't change because that sensor blipped unavailable for one poll,
        and a source flipping to None mid-blip would wildcard-merge the row and flap the
        exact identity this collapse stabilizes. So the sibling lookup here is
        availability-blind (``require_usable_state=False``) while the value path's is
        usable-state-gated. On a device with two battery siblings where the first is
        chronically unavailable, source names that first sibling while the value comes
        from the second (usable) one — an accepted cosmetic provenance mismatch, NOT a
        merge hazard: both members of the device compute the same (first) sibling, so the
        row identity stays stable and never flaps.
        """
        state = self.hass.states.get(entity_id)
        battery_map = self.entry.data.get(CONF_BATTERY_ENTITY_MAP)
        if battery_map is not None and entity_id in battery_map:
            return battery_map[entity_id] or None
        if state and state.attributes.get("device_class") == "battery":
            return entity_id
        if (
            state
            and state.attributes
            and (
                state.attributes.get("battery_level") is not None
                or state.attributes.get("battery") is not None
            )
        ):
            return entity_id
        sibling = self._battery_sibling_of(entity_id)
        if sibling is not None:
            return sibling
        parts = entity_id.split(".", 1)
        if len(parts) == 2:  # pragma: no branch
            guessed = f"sensor.{parts[1]}_battery"
            if self.hass.states.get(guessed) is not None:
                return guessed
        return None

    def _get_signal_source(self, entity_id: str) -> str | None:
        """Return WHICH sensor supplies this entity's signal (collapse provenance).

        Signal is map-only, so the source is the mapped sensor id, or None (wildcard).
        """
        if not self._signal_enabled:
            return None
        mapping = self._signal_map.get(entity_id)
        if not mapping:
            return None
        return mapping.get("sensor") or None

    def _signal_unit_of(self, entity_id: str) -> str | None:
        """Return the signal unit for an entity from its mapping, or None."""
        if not self._signal_enabled:
            return None
        mapping = self._signal_map.get(entity_id)
        if not mapping:
            return None
        nt = mapping.get("network_type", "generic")
        return SIGNAL_NETWORK_TYPES.get(nt, SIGNAL_NETWORK_TYPES["generic"])["unit"]

    def _classify_signal(
        self, entity_id: str, level: int, prev: SignalQuality | None = None
    ) -> SignalQuality:
        """Classify signal level as 'good', 'ok', or 'poor' based on network type.

        >= works for both higher-is-better (LQI/%) and lower-is-better (dBm) scales.
        De-jitter, POOR/OK BOUNDARY ONLY: if the entity was already 'poor', the level
        must clear the poor/ok boundary by SIGNAL_HYSTERESIS to leave 'poor', so a level
        resting on that boundary won't flip 'poor' (the sole quality feeding a recorded
        count) every poll. The shift is toward 'ok' on the >= scale for both directions.
        The good/ok boundary is intentionally NOT de-jittered — it feeds no recorded
        count, so a good/ok wobble is display-only, not write amplification.

        This returns the RAW candidate quality (classify + hysteresis). The caller gates
        it through _commit_signal, which debounces the poor<->non-poor boundary before
        the result commits to device.signal_quality.
        """
        mapping = self._signal_map.get(entity_id, {})
        nt = mapping.get("network_type", "generic")
        thresholds = SIGNAL_NETWORK_TYPES.get(nt, SIGNAL_NETWORK_TYPES["generic"])
        if level >= thresholds["good"]:
            return "good"
        ok_threshold = thresholds["ok"]
        if prev == "poor":
            ok_threshold += SIGNAL_HYSTERESIS
        if level >= ok_threshold:
            return "ok"
        return "poor"

    def _commit_signal(
        self, device: DeviceState, candidate: SignalQuality, now: datetime
    ) -> SignalQuality:
        """Debounce the poor<->non-poor boundary (wall-clock); return the quality to commit.

        candidate is the raw _classify_signal output (classify + hysteresis already
        applied). A crossing of the poor<->non-poor boundary must persist for
        SIGNAL_DEBOUNCE_SECONDS of REAL TIME before it commits — a flapping RSSI
        never holds that long and is kept at the committed value, killing the
        poor-signal count/event spam. Wall-clock, not a refresh count: refreshes are
        state-change driven (_handle_state_change coalesces every push), so a chatty
        push sensor fires many refreshes per second and a poll-count debounce would
        clear in moments. Measuring elapsed time is immune to push rate — a 30s-polled
        sensor and a push-every-2s sensor both need the same real duration.

        good<->ok moves and the very first reading commit instantly (good/ok feeds
        no recorded count). A reading after a None gap seeds instantly too, unless
        it is poor: that re-entry is a non-poor->poor crossing held at None, so a
        poor/unavailable flap cannot bypass the debounce. Debounce stacks AFTER
        hysteresis: while a cross is held, device.signal_quality stays at prev, so
        the next refresh's hysteresis still applies — both mechanisms resist
        leaving 'poor'.
        """
        prev = device.signal_quality
        first = not device.signal_seen
        device.signal_seen = True
        if prev is None and (first or candidate != "poor"):
            device.signal_pending_poor = None
            device.signal_pending_since = None
            return candidate
        candidate_poor = candidate == "poor"
        committed_poor = prev == "poor"
        # No poor-boundary cross (incl. good<->ok): commit instantly, reset pending.
        if candidate_poor == committed_poor:
            device.signal_pending_poor = None
            device.signal_pending_since = None
            return candidate
        # Poor-boundary cross. New direction (first disagreeing refresh, or a reversal
        # of an in-flight pending) stamps the start time and holds the committed value.
        if device.signal_pending_poor != candidate_poor:
            device.signal_pending_poor = candidate_poor
            device.signal_pending_since = now
            return prev
        # Same pending direction persists — commit once it has held long enough.
        elapsed = (now - device.signal_pending_since).total_seconds()
        # Clock moved backward (NTP correction, restart) since the crossing was
        # stamped → elapsed is negative. Re-stamp and keep holding rather than let a
        # bad clock either strand the pending forever or (if it later jumps forward)
        # shortcut the wait. The crossing simply restarts its window from here.
        if elapsed < 0:
            device.signal_pending_since = now
            return prev
        if elapsed >= SIGNAL_DEBOUNCE_SECONDS:
            device.signal_pending_poor = None
            device.signal_pending_since = None
            return candidate
        return prev

    def _poor_signal_entity_ids(self) -> list[str]:
        """Return poor-signal, non-suppressed, essential entity_ids (device-collapsed when active)."""
        return self._representatives_matching(
            lambda d: (
                d.signal_quality == "poor"
                and not d.is_suppressed
                and not d.is_non_essential
            )
        )

    def _poor_signal_ne_entity_ids(self) -> list[str]:
        """Return poor-signal, non-suppressed, non-essential entity_ids (device-collapsed when active)."""
        return self._representatives_matching(
            lambda d: (
                d.signal_quality == "poor"
                and not d.is_suppressed
                and d.is_non_essential
            )
        )

    def _ok_signal_entity_ids(self) -> list[str]:
        """Return ok-signal, non-suppressed, essential entity_ids (device-collapsed when active)."""
        return self._representatives_matching(
            lambda d: (
                d.signal_quality == "ok"
                and not d.is_suppressed
                and not d.is_non_essential
            )
        )
