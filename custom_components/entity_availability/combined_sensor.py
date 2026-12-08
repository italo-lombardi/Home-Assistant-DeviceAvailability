"""Combined group sensor for Entity Availability."""

from __future__ import annotations

import dataclasses
import logging
import re
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, ClassVar

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_BAD_STATES,
    CONF_BATTERY_ENTITY_MAP,
    CONF_BATTERY_THRESHOLD,
    CONF_COMBINED_GROUPS,
    CONF_COMBINED_GROUPS_OVERRIDES,
    CONF_GROUP_NAME,
    CONF_SIGNAL_ENABLED,
    CONF_SIGNAL_ENTITY_MAP,
    CONF_STALENESS_THRESHOLD,
    CONF_USE_DEVICE_NAMES,
    DEFAULT_BAD_STATES,
    DM_CACHE_PREFIX,
    DOMAIN,
    EVENT_BATTERY_OK,
    EVENT_LOW_BATTERY,
    EVENT_OFFLINE,
    EVENT_POOR_SIGNAL,
    EVENT_RECOVERED,
    EVENT_SIGNAL_OK,
    EVENT_STALE,
    EVENT_STALE_RECOVERED,
    NE_OVERRIDE_ALL_ESSENTIAL,
    NE_OVERRIDE_ALL_NON_ESSENTIAL,
    NE_OVERRIDE_KEEP,
    NO_AREA_SENTINEL,
    SIGNAL_MEMBER_CHANGED,
)
from .coordinator import EntityAvailabilityCoordinator
from .helpers import (
    collapse_representatives,
    render_name_list,
    resolve_area_name,
    resolve_display_name,
)
from .models import DeviceState
from .write_dedup import WriteDedupMixin, transition_sig

_LOGGER = logging.getLogger(__name__)

MAX_STATE_LENGTH = 255

# Bus event → count-category for the combined relay. All eight per-group events
# are relayed; the falling-edge events reuse their rising-edge category's set
# (the flipped entity is already excluded by set membership on the fresh
# snapshot). The category drives which fleet {cat}_count / {cat}_entities fields
# the relay restamps.
_RELAY_RISING = frozenset(
    {EVENT_OFFLINE, EVENT_LOW_BATTERY, EVENT_STALE, EVENT_POOR_SIGNAL}
)
_RELAY_EVENT_CATS = {
    EVENT_OFFLINE: "offline",
    EVENT_RECOVERED: "offline",
    EVENT_LOW_BATTERY: "low_battery",
    EVENT_BATTERY_OK: "low_battery",
    EVENT_STALE: "stale",
    EVENT_STALE_RECOVERED: "stale",
    EVENT_POOR_SIGNAL: "poor_signal",
    EVENT_SIGNAL_OK: "poor_signal",
}


def _apply_ne_override(d: DeviceState, mode: str) -> DeviceState:
    """Return a copy of d with is_non_essential forced by the override mode.

    Only creates a new object when the override actually changes the flag —
    avoids allocation on the common 'keep' path.
    """
    if mode == NE_OVERRIDE_ALL_ESSENTIAL and d.is_non_essential:
        return dataclasses.replace(d, is_non_essential=False)
    if mode == NE_OVERRIDE_ALL_NON_ESSENTIAL and not d.is_non_essential:
        return dataclasses.replace(d, is_non_essential=True)
    return d


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up combined group sensors."""
    group_name = entry.data[CONF_GROUP_NAME]
    group_slug = re.sub(r"[^a-z0-9_]+", "_", group_name.lower()).strip("_")
    if not group_slug:
        group_slug = entry.entry_id[:8].lower()
    combined_entry_ids: list[str] = entry.data.get(CONF_COMBINED_GROUPS, [])
    ne_overrides: dict[str, str] = entry.data.get(CONF_COMBINED_GROUPS_OVERRIDES, {})

    # Self-heal stale member ids: drop any member whose config entry no longer
    # exists (a deleted group — e.g. replaced by a same-named label group with a
    # new entry_id). Use async_get_entry (entry presence), NOT hass.data /
    # coordinator presence: a valid member may simply not be set up yet due to
    # load ordering, and must be kept. Only genuinely-deleted ids are pruned.
    # Persists the cleaned list back once so the orphan stops recurring in logs.
    live_ids = [
        eid for eid in combined_entry_ids if hass.config_entries.async_get_entry(eid)
    ]
    if len(live_ids) != len(combined_entry_ids):
        dropped = [e for e in combined_entry_ids if e not in live_ids]
        _LOGGER.info(
            "[%s] pruning %d stale member group id(s) with no config entry: %s",
            group_name,
            len(dropped),
            dropped,
        )
        combined_entry_ids = live_ids
        ne_overrides = {k: v for k, v in ne_overrides.items() if k in live_ids}
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_COMBINED_GROUPS: combined_entry_ids,
                CONF_COMBINED_GROUPS_OVERRIDES: ne_overrides,
            },
        )

    async_add_entities(
        [
            CombinedGroupSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedOfflineCountSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedOfflineEntitiesSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedLowBatterySensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedLowBatteryCountSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedRecentlyOfflineSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedRecentlyRecoveredSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedAffectedAreasCountSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedAffectedAreasSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedAffectedAreasRecentlyOfflineSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
            CombinedAffectedAreasRecentlyRecoveredSensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            ),
        ]
    )


def _device_info(entry_id: str, group_name: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name=f"Entity Availability - [Combined] {group_name}",
        manufacturer="Entity Availability",
        entry_type=DeviceEntryType.SERVICE,
    )


def _friendly_name(
    hass: HomeAssistant, entity_id: str, use_device_names: bool = False
) -> str:
    return resolve_display_name(hass, entity_id, use_device_names)


class CombinedSubscriptionMixin:
    """Keep one listener per member coordinator *instance*.

    A member options edit reloads the member, which stores a NEW coordinator
    under the same entry_id; HA never calls the old listener removers, so an
    entry_id-keyed "already subscribed" set would stay pinned to the dead
    coordinator (combined entities freeze, old coordinator leaks). Keying on
    identity re-subscribes on the swap and drops dead/removed members.
    ``SIGNAL_MEMBER_CHANGED`` (sent on member setup/unload) pushes a re-read, so
    the entity needs no polling.
    """

    hass: HomeAssistant
    _combined_entry_ids: list[str]
    _on_coordinator_update: Callable[[], None] | None = None

    def _init_subscriptions(self) -> None:
        self._subs: dict[
            str, tuple[EntityAvailabilityCoordinator, Callable[[], None]]
        ] = {}

    def _subscribe_members(self) -> None:
        """Create the update callback, subscribe, and listen for member swaps."""
        self._on_coordinator_update = self._make_update_callback()
        self._active_coordinators()
        self.async_on_remove(  # type: ignore[attr-defined]
            async_dispatcher_connect(
                self.hass, SIGNAL_MEMBER_CHANGED, self._on_member_changed
            )
        )

    def _make_update_callback(self) -> Callable[[], None]:
        """Return the coordinator update callback. Subclasses may override."""

        @callback
        def _on_coordinator_update() -> None:
            if self._ea_should_write():  # type: ignore[attr-defined]
                self.async_write_ha_state()  # type: ignore[attr-defined]

        return _on_coordinator_update

    @callback
    def _on_member_changed(self, entry_id: str) -> None:
        if entry_id in self._combined_entry_ids and self._on_coordinator_update:
            self._active_coordinators()
            self._on_coordinator_update()

    def _unsubscribe_all(self) -> None:
        for _, unsub in self._subs.values():
            unsub()
        self._subs.clear()

    def _active_coordinators(self) -> list[EntityAvailabilityCoordinator]:
        domain_data = self.hass.data.get(DOMAIN, {})
        live = {
            eid: c
            for eid in self._combined_entry_ids
            if isinstance(c := domain_data.get(eid), EntityAvailabilityCoordinator)
        }
        if self._on_coordinator_update is not None:
            for eid in [e for e, (c, _) in self._subs.items() if live.get(e) is not c]:
                self._subs.pop(eid)[1]()  # dead/swapped/removed member
            for eid, coord in live.items():
                if eid not in self._subs:
                    self._subs[eid] = (
                        coord,
                        coord.async_add_listener(self._on_coordinator_update),
                    )
        return list(live.values())


class CombinedSensorBase(CombinedSubscriptionMixin, WriteDedupMixin, SensorEntity):
    """Base class for combined group sensors — handles coordinator subscriptions."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def _ea_current_value(self) -> Any:
        return self.native_value

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        group_name: str,
        group_slug: str,
        combined_entry_ids: list[str],
        ne_overrides: dict[str, str] | None = None,
    ) -> None:
        self.hass = hass
        self._entry = entry
        self._group_slug = group_slug
        self._init_subscriptions()
        self._combined_entry_ids = combined_entry_ids
        self._ne_overrides: dict[str, str] = ne_overrides or {}
        self._attr_device_info = _device_info(entry.entry_id, group_name)
        # Per-tick collapsed device map: built once per combined group per tick
        # and shared across the group's sensors via the per-entry store (see
        # _dm_store / _build_device_map). _dm_full_cache is this sensor's handoff
        # for _device_map_cached; _dm_rk_groups is the row_key→group-names
        # side-output restored from the shared build.
        self._dm_full_cache: tuple[dict, dict, dict] | None = None
        self._dm_rk_groups: dict[str, set[str]] = {}

    async def async_added_to_hass(self) -> None:
        """Subscribe to all included coordinators."""
        await super().async_added_to_hass()
        self._subscribe_members()

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from all coordinators."""
        self._unsubscribe_all()
        self._ea_reset_cache()
        await super().async_will_remove_from_hass()

    def _active_coordinators(self) -> list[EntityAvailabilityCoordinator]:
        active = super()._active_coordinators()
        if len(active) != len(self._combined_entry_ids):
            _LOGGER.debug(
                "[%s] _active_coordinators: %d/%d active",
                self.entity_id,
                len(active),
                len(self._combined_entry_ids),
            )
        return active

    @property
    def available(self) -> bool:
        """Return False when all source coordinators have been unloaded."""
        is_available = len(self._active_coordinators()) > 0
        if not is_available:
            _LOGGER.debug(
                "[%s] unavailable: all source coordinators unloaded",
                self.entity_id,
            )
        return is_available

    def _dm_store(self) -> dict[tuple, Any]:
        """Return this combined entry's SHARED device-map cache.

        One store per combined entry (created in __init__.async_setup_entry,
        dropped on unload), shared by all ~15 of the entry's sensors so the
        collapsed map is built ONCE per tick, not once per sensor. Scoped to the
        entry so a reload cannot serve a stale map under a recurring
        (entry_ids, generations=0) key. Falls back to a private dict if the slot
        is missing (defensive — e.g. a sensor read racing teardown).
        """
        domain_data = self.hass.data.get(DOMAIN, {})
        store = domain_data.get(f"{DM_CACHE_PREFIX}{self._entry.entry_id}")
        if store is None:
            # Slot gone (unload race) — degrade to a per-call throwaway so a
            # late read still returns a correct map without resurrecting state.
            store = {}
        return store

    def _build_device_map(
        self,
        coords: list[EntityAvailabilityCoordinator],
    ) -> dict[str, Any]:
        """Return the representative device map across coordinators (one per row).

        Entities from use_device_names groups auto-collapse by device key.
        Drives the combined total and event downtime lookups. Memoized per tick
        in the combined entry's SHARED store (built once, read by every sensor).
        The key is (source coordinators, per-coord collapse_generations): it never
        needs an ne_overrides or owning-id term because the store is scoped per
        combined entry (ne_overrides + config are frozen for the store's
        lifetime — any change triggers a reload that destroys the store).
        """
        # Coordinator OBJECTS (identity-hashed, ref held so the id can't be
        # reused): a reloaded member restarts its generation near 0 under the
        # same entry_id, so (entry_ids, generations) alone could collide with
        # the dead coordinator's cached map.
        cache_key = (
            tuple(coords),
            tuple(c.collapse_generation for c in coords),
        )
        store = self._dm_store()
        cached = store.get(cache_key)
        if cached is not None:
            collapsed, merged, rep_of, udn_map, rk_groups = cached
            # Restore the rk_groups side-output onto this sensor so row_groups
            # (which reads self._dm_rk_groups) sees the shared build's result.
            self._dm_rk_groups = rk_groups
            self._dm_full_cache = (merged, rep_of, udn_map)
            return collapsed
        # Miss: build once (sets self._dm_rk_groups as its side output), then
        # publish the whole tuple to the shared store for the group's siblings.
        merged, rep_of, udn_map = self._device_map_of(coords)
        reps = dict.fromkeys(rep_of.values())
        collapsed = {eid: merged[eid] for eid in reps}
        # Single-entry store: only the current generation's map is live; drop
        # any prior-generation key so the store never grows (and never holds a
        # stale map's DeviceState refs alive).
        store.clear()
        store[cache_key] = (collapsed, merged, rep_of, udn_map, self._dm_rk_groups)
        self._dm_full_cache = (merged, rep_of, udn_map)
        return collapsed

    def _device_map_cached(
        self, coords: list[EntityAvailabilityCoordinator]
    ) -> tuple[dict[str, Any], dict[str, str], dict[str, bool]]:
        """Return (merged, rep_of, udn_map) — cached per tick via _build_device_map."""
        self._build_device_map(coords)
        assert self._dm_full_cache is not None  # always set by _build_device_map
        return self._dm_full_cache

    def _device_map_of(
        self, coords: list[EntityAvailabilityCoordinator]
    ) -> tuple[dict[str, Any], dict[str, str], dict[str, bool]]:
        """Return (merged states, row_key→rep, row_key→use_device_names).

        Row key equals entity_id when the entity appears in only one group or
        all groups share identical config (same battery sensor, signal sensor,
        non_essential flag, bad_states).  When the same entity_id appears in
        multiple groups with DIFFERENT config, each group gets its own row keyed
        as ``entity_id::coord_entry_id`` so each interpretation is visible.

        An entity is auto-collapsible when its owning group is collapse-active
        (use_device_names=True AND collapse_devices=True) — the same gate a
        standalone group uses. Groups that are not collapse-active keep their
        entities as individual rows, so combined mirrors each source group's
        own collapse setting.
        """
        seen_fingerprint: dict[str, tuple] = {}
        merged: dict[str, Any] = {}
        collapsible: set[str] = set()
        udn_map: dict[str, bool] = {}
        # row_key → set of owning source group names. Authoritative because the
        # coord→row_key assignment only exists here: a same-fingerprint merge
        # keeps one ``eid`` key owned by BOTH coords (union), while a split
        # ``eid::entry_id`` key is owned by exactly the one coord that produced
        # it. Reconstructing this from entity_id alone (outside this loop) would
        # wrongly union split rows. Consumed by extra_state_attributes.
        rk_groups: dict[str, set[str]] = {}

        for coord in coords:
            udn = coord.entry.data.get(CONF_USE_DEVICE_NAMES, False)
            collapse_active = coord.collapse_active
            battery_map = coord.entry.data.get(CONF_BATTERY_ENTITY_MAP, {})
            # Label groups auto-build their signal map at runtime (not in entry.data);
            # use it only while signal monitoring is on, else the stored map, so a
            # signal-off label group still merges with an identical static group.
            signal_map = (
                coord.signal_map
                if coord.entry.data.get(CONF_SIGNAL_ENABLED, False)
                else coord.entry.data.get(CONF_SIGNAL_ENTITY_MAP, {})
            )
            bad_states = tuple(
                sorted(coord.entry.data.get(CONF_BAD_STATES, DEFAULT_BAD_STATES))
            )
            mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)
            for eid, d_raw in coord.device_states.items():
                d = _apply_ne_override(d_raw, mode)
                fingerprint = (
                    udn,
                    battery_map.get(eid),
                    signal_map.get(eid),
                    d.is_non_essential,
                    bad_states,
                )
                if eid not in seen_fingerprint:
                    seen_fingerprint[eid] = fingerprint
                    row_key = eid
                elif seen_fingerprint[eid] == fingerprint:
                    # Deterministic merge precedence (order-independent):
                    # 1. Unsuppressed beats suppressed — a per-group mute should not
                    #    silence the entity in combined when another group monitors it.
                    # 2. Both suppressed: indefinite (suppress_until=None) beats expiry;
                    #    later expiry beats earlier expiry.
                    # Note: swaps the whole DeviceState (offline_since, battery, etc.
                    # come from the winner too — same physical entity, acceptable).
                    cur = merged[eid]
                    if (cur.is_suppressed and not d.is_suppressed) or (
                        cur.is_suppressed
                        and d.is_suppressed
                        and cur.suppress_until is not None
                        and (
                            d.suppress_until is None
                            or d.suppress_until > cur.suppress_until
                        )
                    ):
                        merged[eid] = d
                    # Shared across groups with identical config → one row owned
                    # by every such coordinator.
                    rk_groups.setdefault(eid, set()).add(coord.group_name)
                    continue
                else:
                    row_key = f"{eid}::{coord.entry.entry_id}"
                merged[row_key] = d
                udn_map[row_key] = udn
                rk_groups.setdefault(row_key, set()).add(coord.group_name)
                if collapse_active:
                    collapsible.add(row_key)

        self._dm_rk_groups = rk_groups
        if not collapsible:
            return merged, {rk: rk for rk in merged}, udn_map
        return (
            merged,
            collapse_representatives(self.hass, merged, collapsible),
            udn_map,
        )

    @staticmethod
    def _collapsed_match(
        merged: dict[str, Any],
        rep_of: dict[str, str],
        predicate: Callable[[Any], bool],
    ) -> list[str]:
        """Return one row_key per device with ≥1 member matching predicate."""
        seen_device: set[str] = set()
        result: list[str] = []
        for rk, d in merged.items():
            if not predicate(d):
                continue
            device = rep_of.get(rk, rk)
            if device in seen_device:
                continue
            seen_device.add(device)
            result.append(rk)
        return result

    @classmethod
    def _collapsed_match_count(
        cls,
        merged: dict[str, Any],
        rep_of: dict[str, str],
        predicate: Callable[[Any], bool],
    ) -> int:
        """Count matching devices, deduped by entity_id.

        ``_collapsed_match`` collapses by DEVICE (udn ``rep_of``), but a shared
        entity_id monitored by two member groups with divergent per-group config
        (e.g. signal_map — see ``_device_map_of``) has no shared udn, so it stays
        two rows. Those two rows are one physical entity, so the headline COUNT
        must collapse them to 1 — matching ``combined_summary`` which dedups via
        ``_eids``. The 2-row split is still correct for DISPLAY lists (each row
        carries its own per-group interpretation); only the count collapses.
        """
        return len(
            {
                merged[rk].entity_id
                for rk in cls._collapsed_match(merged, rep_of, predicate)
            }
        )

    def _collapsed_recovery_pairs(
        self, predicate: Callable[[EntityAvailabilityCoordinator, Any], bool]
    ) -> list[tuple[EntityAvailabilityCoordinator, Any]]:
        """Return collapse-gated, name-sorted (coord, DeviceState) pairs for a
        per-coord recovery-window predicate.

        The predicate is applied while the owning coordinator is still in scope so
        each device is judged against ITS OWN group's recovery window (windows differ
        per source group). Survivors then collapse through the SAME source-aware
        ``rep_of`` map severity uses (built once by ``_device_map_cached`` across all
        coords): one row per representative. Because it is the identical map, the
        recovery list and the offline/battery/count lists agree at every grain —
        including multi-source devices, where two battery sensors on one physical
        device stay two rows in both. Non-collapse-active groups map each row to
        itself (never collapse), device-less entities map to themselves, and a device
        split across two collapse-active groups merges to one row because ``rep_of``
        is cross-coord. Sorted by resolved display name (casefold) with entity_id
        tiebreak; identical display strings then fold to ``"<name> {N}"`` at render,
        so a collapse-off device with two entities never renders "Name, Name".
        """
        coords = self._active_coordinators()
        merged, rep_of, _ = self._device_map_cached(coords)
        # row_key lookup: an entity appears in ``merged`` keyed by entity_id, or by
        # ``entity_id::entry_id`` when the same entity_id is monitored by two groups
        # with different config. Same key derivation _device_map_of used.
        seen: set[str] = set()
        result: list[tuple[EntityAvailabilityCoordinator, Any]] = []
        for coord in coords:
            ne_mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)
            for d_raw in coord.device_states.values():
                d = _apply_ne_override(d_raw, ne_mode)
                if not predicate(coord, d):
                    continue
                split_key = f"{d.entity_id}::{coord.entry.entry_id}"
                row_key = split_key if split_key in merged else d.entity_id
                rep = rep_of.get(row_key, row_key)
                if rep in seen:
                    continue
                seen.add(rep)
                result.append((coord, d))
        result.sort(
            key=lambda cd: (
                self._pair_name(*cd).casefold(),
                cd[1].entity_id,
            )
        )
        return result

    def _pair_name(self, coord: EntityAvailabilityCoordinator, d: Any) -> str:
        """Resolve the display name for a (coord, DeviceState) pair."""
        return _friendly_name(
            self.hass, d.entity_id, coord.entry.data.get(CONF_USE_DEVICE_NAMES, False)
        )


class CombinedGroupSensor(CombinedSensorBase):
    """Sensor showing total entity count across multiple groups."""

    _attr_icon = "mdi:format-list-group"
    # No state_class: see GroupSummarySensor.

    # Per-entity list/dict attrs: large, no historical value. This set is now
    # load-bearing for two concerns: (1) keeping recorder rows small, and
    # (2) the write-dedup comparison (WriteDedupMixin._ea_dedup_attrs excludes
    # exactly these keys). Any volatile attr this sensor emits MUST be listed
    # here — otherwise it advances every tick and re-introduces the per-tick
    # redundant-write amplification even though the recorder would strip it.
    _unrecorded_attributes = frozenset(
        {
            "display_names",
            "entities",
            "entities_collapsed",
            "row_entity_ids",
            "row_members",
            "row_groups",
            "non_essential_rows",
            "groups",
            "offline_entities",
            "stale_entities",
            "poor_signal_entities",
            "offline_entities_non_essential",
            "stale_entities_non_essential",
            "poor_signal_entities_non_essential",
            "low_battery_entities",
            "low_battery_entities_non_essential",
            "non_essential_entities",
            "battery_levels",
            "signal_levels",
            "signal_units",
            "ok_signal_entities",
            "suppressed_until",
            "offline_since",
            "last_seen",
        }
    )

    def _ea_dedup_attrs(self) -> Any:
        """Widen the write-dedup compare to see collapsed-row membership changes.

        ``row_members`` and ``offline_entities_non_essential`` are unrecorded (so
        they never amplify recorder rows), but that also removes them from the
        write-dedup compare. When a non-essential tier settle keeps the collapsed
        ROW COUNT flat, ``native_value`` (``len(reps)``) is unchanged and every
        moved list is unrecorded, so ``_ea_should_write`` would skip the write and
        freeze a stale attrs dict on the live state the card reads. We fold a
        compact signature of the rep→members STRUCTURE (entity ids only, never
        volatile values like battery/signal) back into the compared view so a real
        membership change triggers a write. Drifting readings cannot move it, so
        the per-tick write-amp reduction (see ``_unrecorded_attributes``) holds.

        ``row_groups`` (rep to source group names) is likewise unrecorded, so it
        is folded in too: a group rename or a membership move that leaves the
        collapsed row COUNT and member structure flat would otherwise skip the
        write and freeze a stale group label on the live state the card reads.
        Group names are config strings, not drifting readings, so this cannot
        reintroduce per-tick amplification.
        """
        # Start of a dedup compare = start of an update turn. Force a rebuild so
        # this compare and HA's subsequent state read share ONE fresh build and
        # never reuse a dict from an earlier turn (which would compare stale attrs
        # and defeat dedup if a mutation reached device_states without bumping the
        # collapse generation). Raw external reads still honor the generation key.
        self._attrs_cache_key = None
        stored = super()._ea_dedup_attrs()
        # CombinedGroupSensor.extra_state_attributes always returns a populated
        # dict, so super() (which passes non-dicts straight through) always
        # returns a dict here.
        attrs = self.extra_state_attributes
        rowsig = tuple(
            sorted(
                (rep, tuple(members))
                for rep, members in (attrs.get("row_members") or {}).items()
            )
        )
        groupsig = tuple(
            sorted(
                (rep, tuple(names))
                for rep, names in (attrs.get("row_groups") or {}).items()
            )
        )
        # Unrecorded transition/config data the card reads. Since combined
        # sensors are push-only (no 30s poll to re-publish), a swap that keeps
        # every count flat (A recovers as B goes offline in one refresh) or a
        # rename must still write. Ids/timestamps/names only — never drifting
        # readings (battery_levels, signal_levels, last_seen stay excluded).
        statesig = transition_sig(attrs)
        # Per-member `groups` breakdown (counts, id lists, names, flags only):
        # a change in ONE member (e.g. a shared entity suppressed in one group,
        # its merged row kept from the other) leaves every combined value flat.
        groupssig = tuple(
            sorted(
                (
                    gid,
                    tuple(
                        sorted(
                            (k, tuple(v) if isinstance(v, list) else v)
                            for k, v in g.items()
                        )
                    ),
                )
                for gid, g in (attrs.get("groups") or {}).items()
            )
        )
        return {
            **stored,
            "_ea_rowsig": rowsig,
            "_ea_groupsig": groupsig,
            "_ea_statesig": statesig,
            "_ea_groupssig": groupssig,
        }

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_summary"
        self.entity_id = (
            f"sensor.entity_availability_combined_{self._group_slug}_combined_summary"
        )
        self._attr_translation_key = "combined_summary"
        self._unsub_bus: list[Callable[[], None]] = []
        # Relayed shared-entity edges: open = relayed bad, seen = ever relayed.
        self._relay_open: set[tuple[str, str]] = set()
        self._relay_seen: set[tuple[str, str]] = set()
        # Memo of the heavy aggregated attrs dict, keyed on the same per-tick key
        # as the shared device map (entry_ids + collapse generations).
        # _ea_dedup_attrs also forces a rebuild at each turn start — see
        # extra_state_attributes.
        self._attrs_cache_key: tuple | None = None
        self._attrs_cache: dict[str, Any] | None = None

    def _ea_reset_cache(self) -> None:
        """Also drop the attrs memo so a re-added instance rebuilds from scratch."""
        super()._ea_reset_cache()
        self._attrs_cache_key = None
        self._attrs_cache = None

    def _make_update_callback(self) -> Callable[[], None]:
        """Return the coordinator update callback — state write only.

        Combined events are NOT fired from here. They are relayed from the
        per-group coordinators' bus events in ``_relay_event`` (registered in
        ``async_added_to_hass``), so the fire path never touches sensor state.
        """

        @callback
        def _on_update() -> None:
            if self._ea_should_write():
                self.async_write_ha_state()

        return _on_update

    # Predicate per count category — device-collapsed, non-suppressed, essential
    # only. low_battery is NOT gated on is_offline here (the event-set semantics):
    # the attribute build at the poor_signal/battery block IS offline-gated — that
    # is deliberately a different number and stays as is.
    _RELAY_PREDICATES: ClassVar[dict] = {
        "offline": lambda d: d.is_offline,
        "stale": lambda d: d.is_stale,
        "low_battery": lambda d: d.is_low_battery,
        "poor_signal": lambda d: d.signal_quality == "poor",
    }

    def _relay_fleet_snapshot(
        self, flipped_entity_id: str, cat: str
    ) -> tuple[int, list[str], list[str], list[str], bool]:
        """Fresh per-event fleet recompute. Returns (count, sorted entities,
        source_groups, owner_entry_ids, merged_bad) for flipped_entity_id;
        ``merged_bad`` is whether any merged combined row of it matches `cat`. Local only — never
        touches state. ``owner_entry_ids`` is the sorted entry_ids of the currently
        active member coordinators that own flipped_entity_id — the relay gates its
        fire on being the first of these, so an entity shared across N member groups
        relays exactly once (see ``_relay``).

        Reads coord.device_states directly via ``_device_map_of`` (NOT the memoized
        ``_device_map_cached``). The shared map is keyed on (entry_ids, per-coord
        collapse_generation), and a coordinator bumps its generation only AFTER it
        fires (coordinator.py fire → generation bump). A bus event lands mid-sweep,
        BEFORE the bump, so the shared store is still keyed on the pre-bump
        generation: a cached read would return the map built before this transition
        — stale by the very entity that just flipped. Populating the shared store
        here would be worse: it would write the per-combined-entry store under that
        same pre-bump key, so every OTHER sensor's state read
        (native_value/extra_state_attributes) would then hit the relay's throwaway
        map instead of rebuilding — corrupting the state count (combined low_battery
        read 0/1/2 nondeterministically). So bypass the store entirely: build a
        private map via _device_map_of, never touch the shared store.
        """
        base = cat if cat in self._RELAY_PREDICATES else None
        if base is None:  # pragma: no cover — relay only passes the 4 base cats
            raise ValueError(f"_relay_fleet_snapshot: unknown cat {cat!r}")
        predicate = self._RELAY_PREDICATES[base]

        coords = self._active_coordinators()
        # Private, uncached build off the live device_states — never read or write
        # the per-combined-entry shared device-map store (invariant #1).
        merged, rep_of, _ = self._device_map_of(coords)

        # dict.fromkeys dedups by entity_id while preserving sorted order: a shared
        # entity split into divergent rows (no shared udn — see _device_map_of /
        # _collapsed_match_count) maps to the same entity_id, so the relayed event's
        # {cat}_count and {cat}_entities count it ONCE, matching the combined count
        # sensors. Without this the event payload re-inflates the shared entity (2)
        # and lists its entity_id twice.
        def counted(d: Any) -> bool:
            return predicate(d) and not d.is_suppressed and not d.is_non_essential

        entities = list(
            dict.fromkeys(
                sorted(
                    merged[rk].entity_id
                    for rk in self._collapsed_match(merged, rep_of, counted)
                )
            )
        )
        # The combined view of the flipped entity (any of its merged rows, before
        # device collapse): what the combined counts reflect, so the relay gate
        # follows it rather than whichever owner happened to fire.
        merged_bad = any(
            d.entity_id == flipped_entity_id and counted(d) for d in merged.values()
        )
        # source_groups for the flipped entity: bare-entity_id → owning group names,
        # straight from device_states across all coords (NOT _dm_rk_groups, which
        # keys on collapsed row_key). Mirrors the retired _on_update build.
        owners = [coord for coord in coords if flipped_entity_id in coord.device_states]
        groups = sorted(coord.group_name for coord in owners)
        # Single-fire gate owners: build from the SAME predicate the combined
        # count/entities use (essential AND unsuppressed — see predicate above),
        # NOT from the raw fire set. Why the distinction matters:
        #   - Suppressed: a coordinator skips firing a child event for a suppressed
        #     entity (coordinator.py:696 `if device.is_suppressed: ... continue`
        #     before every pending_events.append). So excluding suppressed from the
        #     gate matches both the fire path and the count.
        #   - Non-essential: NE does NOT gate firing — an NE device flows past 696
        #     and DOES hit pending_events.append (is_non_essential is set but never
        #     `continue`s). We still exclude it here so the gate stays aligned with
        #     the COUNT: if the gate included NE, an all-NE entity (count==0, since
        #     the count predicate drops NE) would elect a firing NE owner and relay
        #     a spurious count==0 combined event. Aligning to the count predicate —
        #     not the fire set — guarantees owner_entry_ids[0] is a coord whose
        #     relayed event carries count>=1.
        # device_states membership is NOT gated (a suppressed entity stays in the
        # coord's device_states), so a plain membership walk would elect a min-id
        # owner that never fires, and the gate (src != owner_entry_ids[0]) would
        # reject the sibling that DID fire → zero combined events for a real
        # transition.
        firing_owners = [
            coord
            for coord in owners
            if (d_raw := coord.device_states.get(flipped_entity_id)) is not None
            and not (
                d := _apply_ne_override(
                    d_raw,
                    self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP),
                )
            ).is_suppressed
            and not d.is_non_essential
        ]
        owner_entry_ids = sorted(coord.entry.entry_id for coord in firing_owners)
        return len(entities), entities, groups, owner_entry_ids, merged_bad

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Relay the per-group coordinators' bus events as combined events. Each of
        # the eight events fired by a member group is re-fired under THIS combined
        # entry's entry_id, with the fleet-aggregate fields (count/entities) and
        # source_groups restamped for the whole combined fleet. Per-entity edge
        # fields (offline_since, battery_level, stale_since, signal_level, …) pass
        # straight through from the child payload — the coordinator already stamped
        # them pre-fire, so the relay never re-derives them (no lossy rollup).
        #
        # Firing from the bus listener — NOT the coordinator update callback — keeps
        # the fire path entirely off sensor state: the relay reads the incoming
        # payload + a local fleet snapshot, fires, and discards. Nothing it computes
        # is stashed where native_value/attributes/state would see it, so the relay
        # is write-amp-neutral (it fires iff a member group already fired).
        for event_name, cat in _RELAY_EVENT_CATS.items():
            self._unsub_bus.append(
                self.hass.bus.async_listen(
                    event_name, self._make_relay_listener(event_name, cat)
                )
            )

    async def async_will_remove_from_hass(self) -> None:
        for unsub in self._unsub_bus:
            unsub()
        self._unsub_bus.clear()
        self._relay_open.clear()
        self._relay_seen.clear()
        await super().async_will_remove_from_hass()

    def _relay_other_bad(
        self, entity_id: str, cat: str, owner_ids: list[str], src_entry_id: str
    ) -> bool:
        """True if an eligible owner OTHER than the source still has `cat` set."""
        predicate = self._RELAY_PREDICATES[cat]
        for coord in self._active_coordinators():
            eid = coord.entry.entry_id
            if eid == src_entry_id or eid not in owner_ids:
                continue
            d = coord.device_states.get(entity_id)
            if d is not None and predicate(d):
                return True
        return False

    def _make_relay_listener(self, event_name: str, cat: str) -> Callable[[Any], None]:
        """Return a bus listener that re-fires `event_name` under this combined entry."""
        member_ids = set(self._combined_entry_ids)

        @callback
        def _relay(event: Any) -> None:
            src = event.data
            src_entry_id = src.get("entry_id")
            # Only relay events from THIS combined group's member groups.
            if src_entry_id not in member_ids:
                return
            # Nesting guard — never relay another combined group's event.
            # ponytail: guard is belt-and-suspenders — picker already excludes
            # combined (config_flow.py 250/909); keeps relay correct if that regresses.
            src_coord = self.hass.data.get(DOMAIN, {}).get(src_entry_id)
            if src_coord is None or not isinstance(
                src_coord, EntityAvailabilityCoordinator
            ):
                return

            entity_id = src.get("entity_id")
            count, entities, source_groups, owner_entry_ids, merged_bad = (
                self._relay_fleet_snapshot(entity_id, cat)
            )
            # Single-fire gate per (entity, category) edge. An entity shared across
            # N member groups makes each coordinator fire its own child event, at its
            # own time (cooldowns, grace and thresholds are per group). Only eligible
            # owners (essential, unsuppressed — the count predicate) may relay.
            # The edge follows the MERGED combined row (what the combined counts
            # show), not whichever owner fires first: shared entities with the
            # same config merge to one owner's state, so a sibling with a shorter
            # cooldown can fire before that row (and the count) moves.
            #   rising: relays and opens the edge once the merged row is bad;
            #     later siblings are dropped — unless no other owner is still bad
            #     (the previous recovery was missed: self-heal a stuck edge).
            #   falling: relays once the merged row is good, closing the edge; a
            #     second falling for an already-closed edge is dropped.
            # (Replaces "min entry_id only", which dropped every event when the
            # lowest-id owner had not transitioned itself.)
            if src_entry_id not in owner_entry_ids:
                return
            key = (entity_id, cat)
            other_bad = self._relay_other_bad(
                entity_id, cat, owner_entry_ids, src_entry_id
            )
            if event_name in _RELAY_RISING:
                if not merged_bad:
                    # Remember the edge was seen so this owner's later recovery
                    # is not relayed as an orphan `recovered` without an `offline`.
                    self._relay_seen.add(key)
                    return
                if key in self._relay_open and other_bad:
                    return
                self._relay_open.add(key)
            else:
                if merged_bad or (
                    key in self._relay_seen and key not in self._relay_open
                ):
                    return
                self._relay_open.discard(key)
            self._relay_seen.add(key)
            # Passthrough every per-entity field from the child payload, then
            # override identity (group/entry_id → this combined entry) and the
            # fleet-aggregate fields (child carried its own scoped count).
            payload = dict(src)
            payload["group"] = self._entry.data.get(CONF_GROUP_NAME, "")
            payload["entry_id"] = self._entry.entry_id
            payload[f"{cat}_count"] = count
            payload[f"{cat}_entities"] = entities
            payload["source_groups"] = source_groups
            self.hass.bus.async_fire(event_name, payload)

        return _relay

    @property
    def native_value(self) -> int:
        active = self._active_coordinators()
        _, rep_of, _ = self._device_map_cached(active)
        reps = dict.fromkeys(rep_of.values())
        return len(reps)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the aggregated attrs, memoized to collapse repeated builds.

        The build below is the heaviest path in the integration (~20
        ``representative_states_matching`` passes per active coordinator plus the
        merged/row-member scans). Each write cycle builds it at least twice: once
        through ``_ea_dedup_attrs`` (the dedup compare) and once when HA reads the
        attrs during ``async_write_ha_state`` — no ``await`` between, so state
        cannot change mid-cycle.

        The memo is keyed on the same ``(coordinators, collapse_generations)`` tuple
        the device map uses, so a raw external read (template/UI poll) rebuilds as
        soon as any member coordinator advances its generation. On the write path,
        ``_ea_dedup_attrs`` additionally forces a rebuild at the top of every turn
        (sets ``_attrs_cache_key = None``) so the dedup compare never trusts a dict
        from an earlier turn even if a mutation reached ``device_states`` without
        bumping the generation (e.g. a direct suppress poke). Belt and braces: the
        generation key covers external reads, the per-turn clear covers dedup.
        """
        active = self._active_coordinators()
        key = (tuple(active), tuple(c.collapse_generation for c in active))
        if self._attrs_cache_key == key and self._attrs_cache is not None:
            return self._attrs_cache
        attrs = self._build_extra_state_attributes(active)
        self._attrs_cache_key = key
        self._attrs_cache = attrs
        return attrs

    def _build_extra_state_attributes(
        self, active: list[EntityAvailabilityCoordinator]
    ) -> dict[str, Any]:
        groups: dict[str, Any] = {}

        registry = er.async_get(self.hass)
        for coord in active:
            # Route per-group counts through the coordinator's collapse-aware helpers
            # so the group-breakdown rows match the group's own (possibly collapsed)
            # sensor values.
            #
            # Apply the per-group NE override: _g wraps the predicate so it sees
            # the overridden is_non_essential rather than the raw coordinator flag.
            ne_mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)

            # Hoist: build the override-adjusted device list ONCE per group, then
            # run every category predicate as a plain filter over it. The old _g
            # re-entered representative_states_matching per predicate, re-walking
            # device_states AND re-applying _apply_ne_override ~18x (2.2M override
            # calls in prod). _collapsed_map is already memoized per tick, so the
            # only redundant work was the scan + override — collapsed here to one
            # pass. Insertion order preserved (device_states is ordered) because
            # first-match-per-device identity depends on it.
            rep_of = coord.collapsed_map()
            overridden = [
                (eid, _apply_ne_override(d_raw, ne_mode))
                for eid, d_raw in coord.device_states.items()
            ]

            def _g(pred, _rows=overridden, _rep=rep_of) -> list[str]:
                # Reproduce _representatives_matching EXACTLY: one representative
                # row_key per device whose first matching member satisfies pred,
                # in insertion order. Each predicate dedups independently (its own
                # seen set) so a device can appear in offline AND stale under
                # DIFFERENT member ids — the per-category first-match identity
                # documented at coordinator.py _representatives_matching.
                seen_device: set[str] = set()
                result: list[str] = []
                for eid, d in _rows:
                    if not pred(d):
                        continue
                    device = _rep.get(eid, eid)
                    if device in seen_device:
                        continue
                    seen_device.add(device)
                    result.append(eid)
                return result

            g_non_essential = len(_g(lambda d: d.is_non_essential))
            g_total = len(_g(lambda d: not d.is_non_essential))
            g_offline_entities = _g(
                lambda d: (
                    d.is_offline and not d.is_suppressed and not d.is_non_essential
                )
            )
            g_offline = len(g_offline_entities)
            g_suppressed = len(_g(lambda d: d.is_suppressed and not d.is_non_essential))
            g_non_essential_suppressed = len(
                _g(lambda d: d.is_non_essential and d.is_suppressed)
            )
            if coord.collapse_active:
                # Explicit online predicate: a collapsed device with a suppressed +
                # an unsuppressed sibling lands in two buckets, so subtraction would
                # undercount online.
                g_online = len(
                    _g(
                        lambda d: (
                            not d.is_offline
                            and not d.is_suppressed
                            and not d.is_non_essential
                        )
                    )
                )
            else:
                g_online = g_total - g_offline - g_suppressed
            g_stale_entities = _g(
                lambda d: d.is_stale and not d.is_suppressed and not d.is_non_essential
            )
            g_stale = len(g_stale_entities)
            g_poor_signal_entities = _g(
                lambda d: (
                    d.signal_quality == "poor"
                    and not d.is_suppressed
                    and not d.is_non_essential
                )
            )
            g_poor_signal_entities_ne = _g(
                lambda d: (
                    d.signal_quality == "poor"
                    and not d.is_suppressed
                    and d.is_non_essential
                )
            )
            g_stale_entities_ne = _g(
                lambda d: d.is_stale and not d.is_suppressed and d.is_non_essential
            )
            g_low_battery = len(
                _g(
                    lambda d: (
                        d.is_low_battery
                        and not d.is_suppressed
                        and not d.is_offline
                        and not d.is_non_essential
                    )
                )
            )
            battery_map = coord.entry.data.get(CONF_BATTERY_ENTITY_MAP, {})
            if battery_map:
                g_battery_powered = sum(1 for v in battery_map.values() if v)
            else:
                g_battery_powered = len(
                    _g(lambda d: d.battery_level is not None and not d.is_suppressed)
                )
            gname = coord.group_name
            gsummary = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{coord.entry.entry_id}_group_summary"
            )
            if gsummary is None:
                _LOGGER.warning(
                    "Could not find group summary entity for %s", coord.entry.entry_id
                )
            g_offline_entities_ne = _g(
                lambda d: d.is_non_essential and d.is_offline and not d.is_suppressed
            )
            g_non_essential_offline = len(g_offline_entities_ne)
            g_non_essential_online = len(
                _g(
                    lambda d: (
                        d.is_non_essential and not d.is_suppressed and not d.is_offline
                    )
                )
            )
            g_non_essential_stale = len(
                _g(lambda d: d.is_non_essential and not d.is_suppressed and d.is_stale)
            )
            g_non_essential_low_battery = len(
                _g(
                    lambda d: (
                        d.is_non_essential and not d.is_suppressed and d.is_low_battery
                    )
                )
            )
            groups[coord.entry.entry_id] = {
                "name": gname,
                "entity_id": gsummary,
                "total": g_total,
                "online": g_online,
                "offline": g_offline,
                "offline_entities": g_offline_entities,
                "offline_entities_non_essential": g_offline_entities_ne,
                "stale": g_stale,
                "stale_entities": g_stale_entities,
                "stale_entities_non_essential": g_stale_entities_ne,
                "low_battery": g_low_battery,
                "suppressed": g_suppressed,
                "non_essential": g_non_essential,
                "non_essential_suppressed": g_non_essential_suppressed,
                "non_essential_offline": g_non_essential_offline,
                "non_essential_online": g_non_essential_online,
                "non_essential_stale": g_non_essential_stale,
                "non_essential_low_battery": g_non_essential_low_battery,
                "battery_enabled": coord.entry.data.get(CONF_BATTERY_THRESHOLD, 0) > 0,
                "staleness_enabled": coord.entry.data.get(CONF_STALENESS_THRESHOLD, 0)
                > 0,
                "battery_powered": g_battery_powered,
                "signal_enabled": coord._signal_enabled,
                # Per-group poor_signal is NOT deduped — a shared entity counts in each group's row.
                # The combined total (poor_signal_count below) IS deduped via merged_states.
                "poor_signal": len(g_poor_signal_entities),
                "poor_signal_entities": g_poor_signal_entities,
                "poor_signal_entities_non_essential": g_poor_signal_entities_ne,
                "non_essential_poor_signal": len(g_poor_signal_entities_ne),
            }

        # Full merged states + device-key map: category lists dedupe by DEVICE so a
        # device with siblings in different categories appears in each. total/membership
        # use the representative set (one row per device).
        merged_states, rep_of, udn_map = self._device_map_cached(active)

        def _m(pred) -> list[str]:
            return self._collapsed_match(merged_states, rep_of, pred)

        def _eids(rks: list[str]) -> list[str]:
            return list(dict.fromkeys(merged_states[rk].entity_id for rk in rks))

        # entities_collapsed: representative row keys (one per device when
        # use_device_names groups auto-collapse, else all row keys).
        reps = dict.fromkeys(rep_of.values())
        collapsed_entities = list(reps)
        # raw_entities: real entity_ids in insertion order, deduped.
        raw_entities = list(
            dict.fromkeys(merged_states[rk].entity_id for rk in merged_states)
        )
        offline_entities = _m(
            lambda d: d.is_offline and not d.is_suppressed and not d.is_non_essential
        )
        stale_entities = _m(
            lambda d: d.is_stale and not d.is_suppressed and not d.is_non_essential
        )
        poor_signal_entities = _m(
            lambda d: (
                d.signal_quality == "poor"
                and not d.is_suppressed
                and not d.is_non_essential
            )
        )
        offline_entities_non_essential = _m(
            lambda d: d.is_non_essential and d.is_offline and not d.is_suppressed
        )
        stale_entities_non_essential = _m(
            lambda d: d.is_non_essential and d.is_stale and not d.is_suppressed
        )
        poor_signal_entities_non_essential = _m(
            lambda d: (
                d.is_non_essential
                and d.signal_quality == "poor"
                and not d.is_suppressed
            )
        )
        low_battery_entities = _m(
            lambda d: (
                d.is_low_battery
                and not d.is_suppressed
                and not d.is_offline
                and not d.is_non_essential
            )
        )
        low_battery_entities_non_essential = _m(
            lambda d: d.is_low_battery and d.is_non_essential and not d.is_suppressed
        )
        # Counts dedup by entity_id via _eids: a shared entity split into
        # multiple rows (divergent per-group config, e.g. signal_map — see
        # _device_map_of) must count ONCE, matching the *_entities attrs below
        # which already _eids(). Without this the count (raw row_keys) and the
        # attr list (deduped) disagree for the same bucket. The 2-row split is
        # still correct for DISPLAY (each row carries its own signal reading);
        # only the headline COUNT collapses.
        total = len(_eids(collapsed_entities))  # rows, like every other count
        offline = len(_eids(offline_entities))
        low_battery = len(_eids(low_battery_entities))
        non_essential_entities = _m(
            lambda d: d.is_non_essential and not d.is_suppressed
        )
        non_essential_suppressed = len(
            _eids(_m(lambda d: d.is_non_essential and d.is_suppressed))
        )
        non_essential = len(_eids(non_essential_entities)) + non_essential_suppressed
        suppressed = len(
            _eids(_m(lambda d: d.is_suppressed and not d.is_non_essential))
        )
        online = len(
            _eids(
                _m(
                    lambda d: (
                        not d.is_offline
                        and not d.is_suppressed
                        and not d.is_non_essential
                    )
                )
            )
        )
        stale = len(_eids(stale_entities))
        non_essential_online = len(
            _eids(
                _m(
                    lambda d: (
                        d.is_non_essential and not d.is_offline and not d.is_suppressed
                    )
                )
            )
        )
        non_essential_offline = len(_eids(offline_entities_non_essential))
        # Dedup battery_powered by collecting device entity_ids (not battery sensor ids).
        # battery_map keys are device entity_ids; battery_level path is already keyed by eid.
        # Using one set handles mixed-config groups without double-counting.
        battery_powered_eids: set[str] = set()
        for coord in active:
            battery_map = coord.entry.data.get(CONF_BATTERY_ENTITY_MAP, {})
            if battery_map:
                battery_powered_eids.update(
                    eid for eid, sid in battery_map.items() if sid
                )
            else:
                ne_mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)
                for eid, d_raw in coord.device_states.items():
                    d = _apply_ne_override(d_raw, ne_mode)
                    if d.battery_level is not None and not d.is_suppressed:
                        battery_powered_eids.add(eid)
        battery_powered = len(battery_powered_eids)
        # Feature-enabled flags: battery/staleness columns must NEVER appear when the
        # feature is disabled (threshold=0), even if counts happen to be non-zero.
        battery_enabled = any(
            coord.entry.data.get(CONF_BATTERY_THRESHOLD, 0) > 0 for coord in active
        )
        staleness_enabled = any(
            coord.entry.data.get(CONF_STALENESS_THRESHOLD, 0) > 0 for coord in active
        )
        signal_enabled = any(coord._signal_enabled for coord in active)
        poor_signal_count = len(_eids(poor_signal_entities)) if signal_enabled else 0
        display_names: dict[str, str] = {}
        battery_levels: dict[str, Any] = {}
        signal_levels: dict[str, Any] = {}
        signal_units: dict[str, Any] = {}
        suppressed_until: dict[str, Any] = {}
        offline_since: dict[str, Any] = {}
        last_seen: dict[str, Any] = {}
        ok_signal_eids: set[str] = set()
        for rk, d in merged_states.items():
            eid = d.entity_id
            use_device_names = udn_map.get(rk, False)
            display_names[rk] = _friendly_name(self.hass, eid, use_device_names)
            if d.battery_level is not None:
                battery_levels[rk] = d.battery_level
            if d.signal_level is not None:
                signal_levels[rk] = d.signal_level
            if d.signal_unit is not None:
                signal_units[rk] = d.signal_unit
            if d.is_suppressed:  # None = indefinite; key presence = suppressed
                suppressed_until[rk] = (
                    d.suppress_until.isoformat() if d.suppress_until else None
                )
            if d.offline_since is not None:
                offline_since[rk] = d.offline_since.isoformat()
            # DeviceState only tracks `last_changed` (the coordinator reads
            # `last_updated` directly off the live HA State object for the
            # staleness calculation itself, but never persists it here) —
            # so use_last_updated_map does not apply to this attribute.
            if d.last_changed is not None:
                last_seen[rk] = d.last_changed.isoformat()
            if (
                signal_enabled
                and d.signal_quality == "ok"
                and not d.is_suppressed
                and not d.is_non_essential
            ):
                ok_signal_eids.add(rk)
        # row_groups: rep row_key → sorted list of source group names.
        #
        # _dm_rk_groups (built by _device_map_of) maps each merged row_key to its
        # authoritative owning group(s): a split row ``eid::entry_id`` to its one
        # coordinator, a shared same-config row to the union. We fold member row
        # keys onto their representative so a collapsed device shows the union of
        # its members' groups.
        #
        # row_groups shares display_names' live-staleness-on-rename trade-off:
        # both are unrecorded and derived, so a bare group rename only surfaces
        # on the next real write. _ea_dedup_attrs folds a row_groups signature
        # into the write-dedup compare so a membership/name CHANGE still writes.
        # _device_map_of guarantees every row_key in rep_of also has a
        # _dm_rk_groups entry (both are built in its loop), so no guard here.
        row_groups: dict[str, set[str]] = {}
        for rk, rep in rep_of.items():
            row_groups.setdefault(rep, set()).update(self._dm_rk_groups[rk])
        row_groups = {rep: sorted(names) for rep, names in row_groups.items()}

        status_color = (
            "red"
            if offline > 0
            else "yellow"
            if (low_battery > 0 or stale > 0 or poor_signal_count > 0)
            else "green"
        )
        status = (
            "offline"
            if offline > 0
            else "degraded"
            if status_color == "yellow"
            else "ok"
        )
        attrs: dict[str, Any] = {
            "total_entities": total,
            "online": online,
            "offline": offline,
            "stale": stale,
            "low_battery": low_battery,
            "suppressed": suppressed,
            "non_essential_suppressed": non_essential_suppressed,
            "non_essential": non_essential,
            "non_essential_online": non_essential_online,
            "non_essential_offline": non_essential_offline,
            # Includes suppressed NE (matches the per-group summary) so the card
            # can hide a suppressed NE row when non-essential display is off.
            "non_essential_entities": _eids(_m(lambda d: d.is_non_essential)),
            # Row keys (not entity ids): an entity NE in one member and essential
            # in another splits into two rows sharing an entity_id, so only the
            # row key tells the card which row is non-essential.
            "non_essential_rows": list(
                dict.fromkeys(
                    rep_of.get(rk, rk) for rk in _m(lambda d: d.is_non_essential)
                )
            ),
            "battery_powered": battery_powered,
            "battery_enabled": battery_enabled,
            "staleness_enabled": staleness_enabled,
            "signal_enabled": signal_enabled,
            "poor_signal": poor_signal_count,
            "status": status,
            "status_color": status_color,
            "groups": groups,
            # Card actions target this id; services expand it to every member.
            "entry_id": self._entry.entry_id,
            "entities": raw_entities,
            "entities_collapsed": collapsed_entities,
            "row_entity_ids": {
                rk: merged_states[rk].entity_id
                for rk in merged_states
                if rk != merged_states[rk].entity_id
            },
            "row_members": {
                # ponytail: O(n×m) — iterates rep_of per collapsed rep. Acceptable
                # at current cardinality (<500 entities); refactor to a grouping pass
                # (like collapsed_member_map) if scale becomes a concern.
                rep: members
                for rep in collapsed_entities
                if len(
                    members := list(
                        dict.fromkeys(
                            [merged_states[rep].entity_id]
                            + [
                                merged_states[rk].entity_id
                                for rk in rep_of
                                if rep_of[rk] == rep and rk != rep
                            ]
                        )
                    )
                )
                > 1
            },
            "display_names": display_names,
            "row_groups": row_groups,
            "battery_levels": battery_levels,
            "signal_levels": signal_levels,
            "signal_units": signal_units,
            "suppressed_until": suppressed_until,
            "offline_since": offline_since,
            "last_seen": last_seen,
            "ok_signal_entities": _eids(sorted(ok_signal_eids)),  # stable order
            "offline_entities": _eids(offline_entities),
            "stale_entities": _eids(stale_entities),
            "poor_signal_entities": _eids(poor_signal_entities),
            "offline_entities_non_essential": _eids(offline_entities_non_essential),
            "stale_entities_non_essential": _eids(stale_entities_non_essential),
            "poor_signal_entities_non_essential": _eids(
                poor_signal_entities_non_essential
            ),
            "low_battery_entities": _eids(low_battery_entities),
            "low_battery_entities_non_essential": _eids(
                low_battery_entities_non_essential
            ),
        }
        domain_data = self.hass.data.get(DOMAIN, {})
        missing = [
            eid
            for eid in self._combined_entry_ids
            if not isinstance(domain_data.get(eid), EntityAvailabilityCoordinator)
        ]
        if missing:
            _LOGGER.debug(
                "[%s] missing_groups detected: %s",
                self.entity_id,
                missing,
            )
            attrs["missing_groups"] = missing
        return attrs


class CombinedOfflineCountSensor(CombinedSensorBase):
    """Sensor showing count of offline devices across all included groups."""

    _attr_icon = "mdi:alert-circle"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_offline_count"
        self.entity_id = (
            f"sensor.entity_availability_combined_{self._group_slug}_offline_count"
        )
        self._attr_translation_key = "offline_count"

    @property
    def native_value(self) -> int:
        merged, rep_of, _ = self._device_map_cached(self._active_coordinators())
        return self._collapsed_match_count(
            merged,
            rep_of,
            lambda d: d.is_offline and not d.is_suppressed and not d.is_non_essential,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        merged, rep_of, _ = self._device_map_cached(self._active_coordinators())
        offline = self._collapsed_match(
            merged,
            rep_of,
            lambda d: d.is_offline and not d.is_suppressed and not d.is_non_essential,
        )
        return {
            "entities": [merged[rk].entity_id for rk in offline],
            "count": len({merged[rk].entity_id for rk in offline}),
        }


class CombinedOfflineEntitiesSensor(CombinedSensorBase):
    """Sensor showing comma-separated list of offline entities across all included groups."""

    _attr_icon = "mdi:devices"

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_offline_entities"
        self.entity_id = (
            f"sensor.entity_availability_combined_{self._group_slug}_offline_entities"
        )
        self._attr_translation_key = "offline_entities"

    @property
    def native_value(self) -> str:
        coords = self._active_coordinators()
        merged, rep_of, udn = self._device_map_cached(coords)
        offline = [
            _friendly_name(self.hass, merged[rk].entity_id, udn.get(rk, False))
            for rk in self._collapsed_match(
                merged,
                rep_of,
                lambda d: (
                    d.is_offline and not d.is_suppressed and not d.is_non_essential
                ),
            )
        ]
        return render_name_list(offline, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        merged, rep_of, _ = self._device_map_cached(self._active_coordinators())
        offline = self._collapsed_match(
            merged,
            rep_of,
            lambda d: d.is_offline and not d.is_suppressed and not d.is_non_essential,
        )
        return {
            "entities": [merged[rk].entity_id for rk in offline],
            "count": len({merged[rk].entity_id for rk in offline}),
        }


class CombinedLowBatterySensor(CombinedSensorBase):
    """Sensor showing comma-separated list of low battery entities across all included groups."""

    _attr_icon = "mdi:battery-alert"

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_low_battery"
        self.entity_id = (
            f"sensor.entity_availability_combined_{self._group_slug}_low_battery"
        )
        self._attr_translation_key = "low_battery"

    @property
    def native_value(self) -> str:
        coords = self._active_coordinators()
        merged, rep_of, udn = self._device_map_cached(coords)
        low = [
            f"{_friendly_name(self.hass, merged[rk].entity_id, udn.get(rk, False))} ({merged[rk].battery_level}%)"
            for rk in self._collapsed_match(
                merged,
                rep_of,
                lambda d: (
                    d.is_low_battery
                    and not d.is_suppressed
                    and not d.is_offline
                    and not d.is_non_essential
                ),
            )
        ]
        return render_name_list(low, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        merged, rep_of, _ = self._device_map_cached(self._active_coordinators())
        devices: dict[str, Any] = {
            merged[rk].entity_id: f"{merged[rk].battery_level}%"
            for rk in self._collapsed_match(
                merged,
                rep_of,
                lambda d: (
                    d.is_low_battery
                    and not d.is_suppressed
                    and not d.is_offline
                    and not d.is_non_essential
                ),
            )
        }
        return {"devices": devices, "count": len(devices)}


class CombinedLowBatteryCountSensor(CombinedSensorBase):
    """Sensor showing total low battery count across all included groups."""

    _attr_icon = "mdi:battery-alert-variant-outline"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_low_battery_count"
        self.entity_id = (
            f"sensor.entity_availability_combined_{self._group_slug}_low_battery_count"
        )
        self._attr_translation_key = "low_battery_count"

    @property
    def native_value(self) -> int:
        merged, rep_of, _ = self._device_map_cached(self._active_coordinators())
        return self._collapsed_match_count(
            merged,
            rep_of,
            lambda d: (
                d.is_low_battery
                and not d.is_suppressed
                and not d.is_offline
                and not d.is_non_essential
            ),
        )


class CombinedRecentlyOfflineSensor(CombinedSensorBase):
    """Sensor showing entities that recently went offline across all included groups."""

    _attr_icon = "mdi:lan-disconnect"
    _attr_has_entity_name = True

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_recently_offline"
        self.entity_id = (
            f"sensor.entity_availability_combined_{self._group_slug}_recently_offline"
        )
        self._attr_translation_key = "recently_offline"

    def _matching_devices(self):
        return self._collapsed_recovery_pairs(
            lambda coord, d: (
                d.is_offline
                and not d.is_suppressed
                and not d.is_non_essential
                and d.recently_offline_at is not None
                and (datetime.now(timezone.utc) - d.recently_offline_at).total_seconds()
                <= coord.recovery_window_minutes * 60
            )
        )

    @property
    def native_value(self) -> str:
        pairs = self._matching_devices()
        return render_name_list(
            [self._pair_name(coord, d) for coord, d in pairs], MAX_STATE_LENGTH
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        pairs = self._matching_devices()
        eids = [d.entity_id for _, d in pairs]
        # One row per interpretation, but count by entity_id like offline_count.
        return {"entities": eids, "count": len(set(eids))}


class CombinedRecentlyRecoveredSensor(CombinedSensorBase):
    """Sensor showing entities that recently recovered across all included groups."""

    _attr_icon = "mdi:lan-connect"
    _attr_has_entity_name = True

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_recently_recovered"
        self.entity_id = (
            f"sensor.entity_availability_combined_{self._group_slug}_recently_recovered"
        )
        self._attr_translation_key = "recently_recovered"

    def _matching_devices(self):
        return self._collapsed_recovery_pairs(
            lambda coord, d: (
                not d.is_offline
                and not d.is_suppressed
                and not d.is_non_essential
                and d.last_recovery is not None
                and (datetime.now(timezone.utc) - d.last_recovery).total_seconds()
                <= coord.recovery_window_minutes * 60
            )
        )

    @property
    def native_value(self) -> str:
        pairs = self._matching_devices()
        return render_name_list(
            [self._pair_name(coord, d) for coord, d in pairs], MAX_STATE_LENGTH
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        pairs = self._matching_devices()
        eids = [d.entity_id for _, d in pairs]
        # One row per interpretation, but count by entity_id like offline_count.
        return {"entities": eids, "count": len(set(eids))}


class CombinedAffectedAreasCountSensor(CombinedSensorBase):
    """Sensor showing count of unique areas with offline entities across all groups.

    NOTE: Affected-areas sensors are intentionally NOT device-collapsed (single or
    combined). Entities of the same device share an area, so collapse can't change
    the affected-area set — it would be a no-op.
    """

    _attr_icon = "mdi:home-alert"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_affected_areas_count"
        self.entity_id = f"sensor.entity_availability_combined_{self._group_slug}_affected_areas_count"
        self._attr_translation_key = "affected_areas_count"

    @property
    def native_value(self) -> int:
        areas: set[str] = set()
        for coord in self._active_coordinators():
            ne_mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)
            for d_raw in coord.device_states.values():
                d = _apply_ne_override(d_raw, ne_mode)
                if d.is_offline and not d.is_suppressed and not d.is_non_essential:
                    area = resolve_area_name(self.hass, d.entity_id)
                    areas.add(area if area else NO_AREA_SENTINEL)
        return len(areas)


class CombinedAffectedAreasSensor(CombinedSensorBase):
    """Sensor showing sorted comma-separated areas with offline entities across all groups."""

    _attr_icon = "mdi:home-group"
    _attr_has_entity_name = True

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = f"{entry.entry_id}_combined_affected_areas"
        self.entity_id = (
            f"sensor.entity_availability_combined_{self._group_slug}_affected_areas"
        )
        self._attr_translation_key = "affected_areas"
        self._cached_areas: list[str] = []
        self._cached_unassigned: list[str] = []

    def _refresh_cache(self) -> list[str]:
        areas: set[str] = set()
        unassigned: list[str] = []
        for coord in self._active_coordinators():
            ne_mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)
            for d_raw in coord.device_states.values():
                d = _apply_ne_override(d_raw, ne_mode)
                if d.is_offline and not d.is_suppressed and not d.is_non_essential:
                    area = resolve_area_name(self.hass, d.entity_id)
                    if area:
                        areas.add(area)
                    else:
                        areas.add(NO_AREA_SENTINEL)
                        unassigned.append(d.entity_id)
        self._cached_areas = sorted(areas)
        self._cached_unassigned = unassigned
        return self._cached_areas

    @property
    def native_value(self) -> str:
        areas = self._refresh_cache()
        if not areas:
            return "None"
        result = ", ".join(areas)
        return (
            result[: MAX_STATE_LENGTH - 3] + "..."
            if len(result) > MAX_STATE_LENGTH - 3
            else result
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "areas": self._cached_areas,
            "count": len(self._cached_areas),
            "unassigned_entities": self._cached_unassigned,
        }


class CombinedAffectedAreasRecentlyOfflineSensor(CombinedSensorBase):
    """Sensor showing areas where an entity went offline within the window across all groups."""

    _attr_icon = "mdi:home-clock"
    _attr_has_entity_name = True

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = (
            f"{entry.entry_id}_combined_affected_areas_recently_offline"
        )
        self.entity_id = f"sensor.entity_availability_combined_{self._group_slug}_affected_areas_recently_offline"
        self._attr_translation_key = "affected_areas_recently_offline"

    def _matching_areas(self) -> list[str]:
        now = datetime.now(timezone.utc)
        areas: set[str] = set()
        for coord in self._active_coordinators():
            cutoff = coord.recovery_window_minutes * 60
            ne_mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)
            for d_raw in coord.device_states.values():
                d = _apply_ne_override(d_raw, ne_mode)
                if (
                    d.is_offline
                    and not d.is_suppressed
                    and not d.is_non_essential
                    and d.recently_offline_at is not None
                    and (now - d.recently_offline_at).total_seconds() <= cutoff
                ):
                    area = resolve_area_name(self.hass, d.entity_id)
                    areas.add(area if area else NO_AREA_SENTINEL)
        return sorted(areas)

    @property
    def native_value(self) -> str:
        areas = self._matching_areas()
        if not areas:
            return "None"
        result = ", ".join(areas)
        return (
            result[: MAX_STATE_LENGTH - 3] + "..."
            if len(result) > MAX_STATE_LENGTH - 3
            else result
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        areas = self._matching_areas()
        return {"areas": areas, "count": len(areas)}


class CombinedAffectedAreasRecentlyRecoveredSensor(CombinedSensorBase):
    """Sensor showing areas fully recovered within the window across all groups."""

    _attr_icon = "mdi:home-heart"
    _attr_has_entity_name = True

    def __init__(
        self, hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides=None
    ):
        super().__init__(
            hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
        )
        self._attr_unique_id = (
            f"{entry.entry_id}_combined_affected_areas_recently_recovered"
        )
        self.entity_id = f"sensor.entity_availability_combined_{self._group_slug}_affected_areas_recently_recovered"
        self._attr_translation_key = "affected_areas_recently_recovered"

    def _matching_areas(self) -> list[str]:
        now = datetime.now(timezone.utc)

        # Build combined area → [(coord, device)] across all active coordinators
        area_pairs: dict[str, list] = {}
        for coord in self._active_coordinators():
            ne_mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)
            for d_raw in coord.device_states.values():
                d = _apply_ne_override(d_raw, ne_mode)
                if d.is_suppressed or d.is_non_essential:
                    continue
                area = resolve_area_name(self.hass, d.entity_id) or NO_AREA_SENTINEL
                area_pairs.setdefault(area, []).append((coord, d))

        recovered: list[str] = []
        for area, pairs in area_pairs.items():
            if any(d.is_offline for _, d in pairs):
                continue
            if any(
                d.last_recovery is not None
                and (now - d.last_recovery).total_seconds()
                <= coord_p.recovery_window_minutes * 60
                for coord_p, d in pairs
            ):
                recovered.append(area)

        return sorted(recovered)

    @property
    def native_value(self) -> str:
        areas = self._matching_areas()
        if not areas:
            return "None"
        result = ", ".join(areas)
        return (
            result[: MAX_STATE_LENGTH - 3] + "..."
            if len(result) > MAX_STATE_LENGTH - 3
            else result
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        areas = self._matching_areas()
        return {"areas": areas, "count": len(areas)}
