"""Tests for combined group sensor entities."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.entity_availability.combined_sensor import (
    MAX_STATE_LENGTH,
    CombinedAffectedAreasCountSensor,
    CombinedAffectedAreasRecentlyOfflineSensor,
    CombinedAffectedAreasRecentlyRecoveredSensor,
    CombinedAffectedAreasSensor,
    CombinedGroupSensor,
    CombinedLowBatteryCountSensor,
    CombinedLowBatterySensor,
    CombinedOfflineCountSensor,
    CombinedOfflineEntitiesSensor,
    CombinedRecentlyOfflineSensor,
    CombinedRecentlyRecoveredSensor,
    async_setup_entry,
)
from custom_components.entity_availability.const import (
    CONF_AVAILABILITY_WINDOWS,
    CONF_BATTERY_ENTITY_MAP,
    CONF_BATTERY_THRESHOLD,
    CONF_COLLAPSE_DEVICES,
    CONF_COMBINED_GROUPS,
    CONF_COMBINED_GROUPS_OVERRIDES,
    CONF_ENTITIES,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    CONF_RECOVERY_WINDOW,
    CONF_STALENESS_THRESHOLD,
    CONF_STALENESS_USE_LAST_UPDATED,
    CONF_USE_DEVICE_NAMES,
    DEFAULT_AVAILABILITY_WINDOWS,
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    ENTRY_TYPE_GROUP,
    EVENT_BATTERY_OK,
    EVENT_LOW_BATTERY,
    EVENT_POOR_SIGNAL,
    EVENT_SIGNAL_OK,
    EVENT_STALE,
    EVENT_STALE_RECOVERED,
)
from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)
from custom_components.entity_availability.models import DeviceState

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_group_entry(entry_id: str, name: str, entities: list[str]) -> MockConfigEntry:
    """Return a MockConfigEntry representing a monitor group."""
    return MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title=name,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: name,
            CONF_ENTITIES: entities,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
        },
        entry_id=entry_id,
        unique_id=f"{DOMAIN}_{name.lower().replace(' ', '_')}",
    )


def _make_combined_entry(
    entry_id: str, name: str, combined_ids: list[str]
) -> MockConfigEntry:
    """Return a MockConfigEntry representing a combined group."""
    return MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title=name,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: name,
            CONF_COMBINED_GROUPS: combined_ids,
        },
        entry_id=entry_id,
        unique_id=f"{DOMAIN}_combined_{name.lower().replace(' ', '_')}",
    )


@pytest.fixture
def group_entry_a() -> MockConfigEntry:
    return _make_group_entry(
        "entry_a", "Group A", ["binary_sensor.a1", "binary_sensor.a2"]
    )


@pytest.fixture
def group_entry_b() -> MockConfigEntry:
    return _make_group_entry("entry_b", "Group B", ["binary_sensor.b1"])


@pytest.fixture
def combined_entry(group_entry_a, group_entry_b) -> MockConfigEntry:
    return _make_combined_entry("combined_1", "Combined", ["entry_a", "entry_b"])


@pytest.fixture
def coordinator_a(mock_hass: HomeAssistant, group_entry_a: MockConfigEntry):
    """Coordinator for group A with pre-populated device states."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, group_entry_a)
        coord._device_states = {
            "binary_sensor.a1": DeviceState(
                entity_id="binary_sensor.a1",
                is_offline=False,
            ),
            "binary_sensor.a2": DeviceState(
                entity_id="binary_sensor.a2",
                is_offline=True,
                offline_since=datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
            ),
        }
    return coord


@pytest.fixture
def coordinator_b(mock_hass: HomeAssistant, group_entry_b: MockConfigEntry):
    """Coordinator for group B with pre-populated device states."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, group_entry_b)
        coord._device_states = {
            "binary_sensor.b1": DeviceState(
                entity_id="binary_sensor.b1",
                is_offline=False,
            ),
        }
    return coord


@pytest.fixture
def coordinators(coordinator_a, coordinator_b):
    return [coordinator_a, coordinator_b]


# ---------------------------------------------------------------------------
# CombinedSensorBase: subscription lifecycle
# ---------------------------------------------------------------------------


class TestCombinedSensorBase:
    """Tests for the base subscription/unsubscription mechanism."""

    def _make_sensor(self, hass, entry, coordinators):
        """Instantiate a minimal concrete subclass (CombinedGroupSensor)."""
        return CombinedGroupSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    async def test_async_added_subscribes_all_coordinators(
        self, mock_hass, combined_entry, coordinators
    ):
        """async_added_to_hass registers a listener on every coordinator."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._make_sensor(mock_hass, combined_entry, coordinators)

        fired = []

        def _fake_add_listener(callback):
            fired.append(True)
            # Return an unsub callable
            return lambda: None

        for coord in coordinators:
            coord.async_add_listener = _fake_add_listener

        await sensor.async_added_to_hass()
        assert len(fired) == len(coordinators)

    async def test_async_will_remove_calls_unsubs(
        self, mock_hass, combined_entry, coordinators
    ):
        """async_will_remove_from_hass calls every unsub and clears the list."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._make_sensor(mock_hass, combined_entry, coordinators)

        unsub_called = []

        def _unsub():
            unsub_called.append(True)

        sensor._subs = {
            "entry_a": (coordinators[0], _unsub),
            "entry_b": (coordinators[1], _unsub),
        }
        await sensor.async_will_remove_from_hass()

        assert len(unsub_called) == 2
        assert sensor._subs == {}

    def test_active_coordinators_filters_unloaded(
        self, mock_hass, combined_entry, coordinators
    ):
        """_active_coordinators returns only coordinators still in hass.data."""
        # Only entry_a is loaded
        mock_hass.data[DOMAIN] = {"entry_a": coordinators[0]}
        sensor = self._make_sensor(mock_hass, combined_entry, coordinators)
        active = sensor._active_coordinators()
        assert len(active) == 1
        assert coordinators[0] in active

    def test_active_coordinators_returns_all_when_all_loaded(
        self, mock_hass, combined_entry, coordinators
    ):
        """All coordinators returned when all are loaded."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._make_sensor(mock_hass, combined_entry, coordinators)
        assert len(sensor._active_coordinators()) == 2

    async def test_active_coordinators_late_subscribe(
        self, mock_hass, combined_entry, coordinators
    ):
        """A coordinator absent at setup time is subscribed on first _active_coordinators() call."""
        mock_hass.data[DOMAIN] = {"entry_a": coordinators[0]}

        early_calls = []
        late_calls = []
        coordinators[0].async_add_listener = lambda cb: (
            early_calls.append(cb) or (lambda: None)
        )
        coordinators[1].async_add_listener = lambda cb: (
            late_calls.append(cb) or (lambda: None)
        )

        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Combined",
            "combined",
            ["entry_a", "entry_b"],
        )
        await sensor.async_added_to_hass()
        assert "entry_a" in sensor._subs
        assert "entry_b" not in sensor._subs
        assert len(early_calls) == 1

        mock_hass.data[DOMAIN]["entry_b"] = coordinators[1]
        active = sensor._active_coordinators()

        assert len(active) == 2
        assert len(late_calls) == 1
        assert "entry_b" in sensor._subs

    async def test_source_group_reload_resubscribes(
        self, mock_hass, combined_entry, coordinators
    ):
        """When a source coordinator is replaced (group reload), combined re-subscribes."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }

        unsub_calls = []
        new_sub_calls = []

        def _make_unsub(calls):
            def _unsub():
                calls.append(True)

            return _unsub

        coordinators[0].async_add_listener = lambda cb: _make_unsub(unsub_calls)
        coordinators[1].async_add_listener = lambda cb: lambda: None

        sensor = self._make_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        assert "entry_a" in sensor._subs

        # Simulate group A reload: HA stores a NEW coordinator under the same
        # entry_id and never calls the combined entity's listener remover (audit A2).

        new_coord = MagicMock(spec=coordinators[0].__class__)
        new_coord.entry = coordinators[0].entry
        new_coord.async_add_listener = lambda cb: (
            new_sub_calls.append(cb) or (lambda: None)
        )
        mock_hass.data[DOMAIN]["entry_a"] = new_coord

        sensor._active_coordinators()
        assert "entry_a" in sensor._subs
        assert len(new_sub_calls) == 1

    def test_available_true_when_at_least_one_coordinator_loaded(
        self, mock_hass, combined_entry, coordinators
    ):
        """available returns True when at least one coordinator is active."""
        mock_hass.data[DOMAIN] = {"entry_a": coordinators[0]}
        sensor = self._make_sensor(mock_hass, combined_entry, coordinators)
        assert sensor.available is True

    def test_available_false_when_all_coordinators_unloaded(
        self, mock_hass, combined_entry, coordinators
    ):
        """available returns False when no coordinator is in hass.data."""
        mock_hass.data[DOMAIN] = {}
        sensor = self._make_sensor(mock_hass, combined_entry, coordinators)
        assert sensor.available is False

    def test_available_false_when_hass_data_has_non_coordinator_value(
        self, mock_hass, combined_entry, coordinators
    ):
        """available returns False when hass.data entry is not an EntityAvailabilityCoordinator."""
        mock_hass.data[DOMAIN] = {"entry_a": "not_a_coordinator", "entry_b": object()}
        sensor = self._make_sensor(mock_hass, combined_entry, coordinators)
        assert sensor.available is False

    def test_missing_groups_uses_isinstance_check(
        self, mock_hass, combined_entry, coordinators
    ):
        """missing_groups flags entries whose hass.data value is not a coordinator."""
        # entry_a has a non-coordinator value — should be flagged as missing
        mock_hass.data[DOMAIN] = {
            "entry_a": "not_a_coordinator",
            "entry_b": coordinators[1],
        }
        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Combined",
            "combined",
            ["entry_a", "entry_b"],
        )
        attrs = sensor.extra_state_attributes
        assert "missing_groups" in attrs
        assert "entry_a" in attrs["missing_groups"]
        assert "entry_b" not in attrs["missing_groups"]


# ---------------------------------------------------------------------------
# CombinedGroupSensor
# ---------------------------------------------------------------------------


class TestCombinedGroupSensor:
    """Tests for CombinedGroupSensor."""

    def _sensor(self, hass, entry, coordinators):
        return CombinedGroupSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_native_value_total_entities(self, mock_hass, combined_entry, coordinators):
        """native_value is the total entity count across groups (2 + 1 = 3)."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 3

    def test_native_value_suppressed_not_excluded(
        self, mock_hass, combined_entry, coordinators
    ):
        """Suppressed devices do not affect total entity count."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].is_suppressed = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 3

    def test_native_value_multiple_groups(
        self, mock_hass, combined_entry, coordinators
    ):
        """Total entity count sums across groups regardless of offline state."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 3

    def test_attributes_breakdown(self, mock_hass, combined_entry, coordinators):
        """extra_state_attributes has groups, totals and offline_entities."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes

        assert attrs["total_entities"] == 3  # a1, a2, b1
        assert attrs["offline"] == 1  # a2
        assert attrs["online"] == 2
        assert "binary_sensor.a2" in attrs["offline_entities"]
        assert "groups" in attrs
        assert "entry_a" in attrs["groups"]
        assert "entry_b" in attrs["groups"]
        assert attrs["groups"]["entry_a"]["name"] == "Group A"
        assert "entities" in attrs
        assert set(attrs["entities"]) == {
            "binary_sensor.a1",
            "binary_sensor.a2",
            "binary_sensor.b1",
        }
        assert len(attrs["entities"]) == len(set(attrs["entities"])), (
            "entities must be deduplicated"
        )
        assert "display_names" in attrs
        assert set(attrs["display_names"].keys()) == {
            "binary_sensor.a1",
            "binary_sensor.a2",
            "binary_sensor.b1",
        }

    def test_attributes_entities_deduplicated(self, mock_hass, group_entry_a):
        """entities list has no duplicates when the same entity appears in two source groups."""
        shared_entry = _make_group_entry(
            "entry_shared", "Shared Group", ["binary_sensor.a1", "binary_sensor.shared"]
        )
        combined = _make_combined_entry(
            "combined_dup", "Dup", ["entry_a", "entry_shared"]
        )

        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, group_entry_a)
            coord_a._device_states = {
                "binary_sensor.a1": DeviceState(entity_id="binary_sensor.a1"),
                "binary_sensor.a2": DeviceState(entity_id="binary_sensor.a2"),
            }
            coord_shared = EntityAvailabilityCoordinator(mock_hass, shared_entry)
            coord_shared._device_states = {
                "binary_sensor.a1": DeviceState(entity_id="binary_sensor.a1"),
                "binary_sensor.shared": DeviceState(entity_id="binary_sensor.shared"),
            }

        mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_shared": coord_shared}
        sensor = CombinedGroupSensor(
            mock_hass,
            combined,
            "Dup",
            "dup",
            ["entry_a", "entry_shared"],
        )
        entities = sensor.extra_state_attributes["entities"]
        assert entities.count("binary_sensor.a1") == 1, (
            "duplicate entity_id in entities list"
        )
        assert set(entities) == {
            "binary_sensor.a1",
            "binary_sensor.a2",
            "binary_sensor.shared",
        }

    def test_counts_deduplicated_when_entity_shared(self, mock_hass):
        """Scalar counts (offline, online, total) are not doubled for shared entities."""
        entry_a = _make_group_entry("entry_a", "Group A", ["binary_sensor.a1"])
        shared_entry = _make_group_entry(
            "entry_shared", "Shared Group", ["binary_sensor.a1", "binary_sensor.shared"]
        )
        combined = _make_combined_entry(
            "combined_dup", "Dup", ["entry_a", "entry_shared"]
        )

        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "binary_sensor.a1": DeviceState(
                    entity_id="binary_sensor.a1", is_offline=True
                ),
            }
            coord_shared = EntityAvailabilityCoordinator(mock_hass, shared_entry)
            coord_shared._device_states = {
                "binary_sensor.a1": DeviceState(
                    entity_id="binary_sensor.a1", is_offline=True
                ),
                "binary_sensor.shared": DeviceState(entity_id="binary_sensor.shared"),
            }

        mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_shared": coord_shared}
        sensor = CombinedGroupSensor(
            mock_hass,
            combined,
            "Dup",
            "dup",
            ["entry_a", "entry_shared"],
        )
        attrs = sensor.extra_state_attributes
        assert attrs["total_entities"] == 2, "a1 + shared, deduped"
        assert attrs["offline"] == 1, "a1 shared across groups must count once"
        assert attrs["online"] == 1, "shared entity online count must not double"

    def test_row_groups_maps_entity_to_source_groups(self, mock_hass):
        """row_groups attr: each row → its source group name(s), shared → both."""
        entry_a = _make_group_entry("entry_a", "Group A", ["binary_sensor.a1"])
        shared_entry = _make_group_entry(
            "entry_shared", "Shared Group", ["binary_sensor.a1", "binary_sensor.shared"]
        )
        combined = _make_combined_entry(
            "combined_rg", "RG", ["entry_a", "entry_shared"]
        )

        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "binary_sensor.a1": DeviceState(entity_id="binary_sensor.a1"),
            }
            coord_shared = EntityAvailabilityCoordinator(mock_hass, shared_entry)
            coord_shared._device_states = {
                "binary_sensor.a1": DeviceState(entity_id="binary_sensor.a1"),
                "binary_sensor.shared": DeviceState(entity_id="binary_sensor.shared"),
            }

        mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_shared": coord_shared}
        sensor = CombinedGroupSensor(
            mock_hass, combined, "RG", "rg", ["entry_a", "entry_shared"]
        )
        row_groups = sensor.extra_state_attributes["row_groups"]
        assert row_groups["binary_sensor.a1"] == ["Group A", "Shared Group"], (
            "shared entity lists both source groups, sorted"
        )
        assert row_groups["binary_sensor.shared"] == ["Shared Group"]

    def test_row_groups_split_row_shows_only_its_own_group(self, mock_hass):
        """A shared entity split across different-config groups: each split row
        shows only its OWN group, never the union (keying by row_key, not eid)."""
        entry_a = _make_group_entry("sa", "Group A", ["binary_sensor.shared"])
        entry_b = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group B",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: "Group B",
                CONF_ENTITIES: ["binary_sensor.shared"],
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
            entry_id="sb",
        )
        combined = _make_combined_entry("sc", "Split", ["sa", "sb"])

        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "binary_sensor.shared": DeviceState(entity_id="binary_sensor.shared"),
            }
            coord_b = EntityAvailabilityCoordinator(mock_hass, entry_b)
            coord_b._device_states = {
                "binary_sensor.shared": DeviceState(
                    entity_id="binary_sensor.shared", is_non_essential=True
                ),
            }

        mock_hass.data[DOMAIN] = {"sa": coord_a, "sb": coord_b}
        sensor = CombinedGroupSensor(
            mock_hass, combined, "Split", "split", ["sa", "sb"]
        )
        row_groups = sensor.extra_state_attributes["row_groups"]
        # Two rows: bare "binary_sensor.shared" (Group A) and the split
        # "binary_sensor.shared::sb" (Group B). Neither unions the other.
        assert row_groups.get("binary_sensor.shared") == ["Group A"]
        assert row_groups.get("binary_sensor.shared::sb") == ["Group B"]
        for names in row_groups.values():
            assert names != ["Group A", "Group B"], "split rows must not union"

    def test_row_groups_change_triggers_write(self, mock_hass):
        """A group-membership/name change with flat row structure must still
        advance the write-dedup signature (no stale label frozen on live state)."""
        entry_a = _make_group_entry("wa", "Group A", ["binary_sensor.w1"])
        combined = _make_combined_entry("wc", "W", ["wa"])
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "binary_sensor.w1": DeviceState(entity_id="binary_sensor.w1"),
            }
        mock_hass.data[DOMAIN] = {"wa": coord_a}
        sensor = CombinedGroupSensor(mock_hass, combined, "W", "w", ["wa"])

        before = sensor._ea_dedup_attrs()
        # Rename the source group (config string change) — row count and member
        # structure are unchanged, so only the group signature should move. The
        # device-map cache is keyed by collapse generation, not group name, so a
        # rebuild (as happens on the entry reload a rename triggers) is forced
        # here to re-prime _dm_rk_groups with the new name.
        with patch.object(
            type(coord_a),
            "group_name",
            new_callable=PropertyMock,
            return_value="Renamed Group",
        ):
            sensor._dm_full_cache = None
            after = sensor._ea_dedup_attrs()
        assert before["_ea_groupsig"] != after["_ea_groupsig"], (
            "group rename must change the dedup signature so state writes"
        )

    def test_combined_attr_churn_does_not_write(self, mock_hass):
        """Churn-only tick (an UNRECORDED attr changes, count + structure frozen)
        must NOT advance the combined's write-dedup signature — the live-smoke
        analogue of EC89, but deterministic and fully observable in-process.

        This is the genuine spurious-write guard: EC89 over HTTP can only be a
        PASS/INCONCLUSIVE canary (it cannot distinguish our churn from a legit
        cross-group collapse write without in-process access to collapse state).
        Here we have that access, so we can assert the real invariant: a change to
        a field the combined publishes ONLY as an unrecorded attr (battery_levels)
        is stripped from `_ea_dedup_attrs` → no write. The companion mutant
        (removing `battery_levels` from `_unrecorded_attributes`) makes this red,
        proving the unrecorded set is load-bearing for churn-stability.
        """
        entry_a = _make_group_entry("wa", "Group A", ["binary_sensor.w1"])
        combined = _make_combined_entry("wc", "W", ["wa"])
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "binary_sensor.w1": DeviceState(
                    entity_id="binary_sensor.w1",
                    is_offline=False,
                    battery_level=80,
                ),
            }
        mock_hass.data[DOMAIN] = {"wa": coord_a}
        sensor = CombinedGroupSensor(mock_hass, combined, "W", "w", ["wa"])

        # Baseline: capture native_value + the dedup signature before churn.
        count_before = sensor.native_value
        before = sensor._ea_dedup_attrs()
        # Prime the write-dedup: first call publishes, second is the stable
        # baseline (should_write False when nothing changed).
        assert sensor._ea_should_write() is True  # first publish
        assert sensor._ea_should_write() is False  # stable, nothing changed

        # Pure churn: mutate ONLY an unrecorded field (battery_level → the
        # battery_levels map, which is in _unrecorded_attributes). Do NOT touch
        # is_offline/is_suppressed/collapse inputs and do NOT bump the collapse
        # generation. Force a dedup rebuild (the attrs memo is keyed on
        # entry_ids + collapse generations, so without a bump it would hit the
        # stale memo instead of re-reading the live device_state).
        coord_a._device_states["binary_sensor.w1"].battery_level = 15
        sensor._dm_full_cache = None
        after = sensor._ea_dedup_attrs()
        count_after = sensor.native_value

        # Guard against this silently becoming a STATE-MOVE test (the exact alias
        # the EC89 rework kills, one layer down): the rep count must be identical
        # pre/post. If a future edit makes the churn flip a collapse input, count
        # moves and the dedup SHOULD advance — but then it's not churn.
        assert count_after == count_before, (
            "churn must not change native_value; if it does this is a state move, "
            "not a churn-only tick"
        )
        # The dedup signature must be unchanged → no write on churn-only.
        assert after == before, (
            "an unrecorded-attr churn must not advance the combined write-dedup "
            "signature (battery_levels is in _unrecorded_attributes)"
        )
        # And the dedup decision itself: a churn-only tick must NOT write. (Reds
        # the sanity mutant _ea_should_write→always-True, complementing the
        # unrecorded-set-completeness mutant the `after == before` assert catches.)
        assert sensor._ea_should_write() is False, (
            "churn-only tick must not trigger a combined write"
        )

    def test_row_groups_collapsed_device_unions_member_groups(self, mock_hass):
        """A device collapsed from two source groups shows the UNION of both
        groups on its single representative row (the fold-onto-rep path)."""

        # Both groups collapse-active (udn + collapse) so their entities fold by
        # device key into one representative row.
        def _collapse_entry(entry_id, name, entities):
            return MockConfigEntry(
                version=1,
                domain=DOMAIN,
                title=name,
                data={
                    CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                    CONF_GROUP_NAME: name,
                    CONF_ENTITIES: entities,
                    CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                    CONF_COLLAPSE_DEVICES: True,
                    CONF_USE_DEVICE_NAMES: True,
                },
                entry_id=entry_id,
            )

        entry_a = _collapse_entry("ca", "Group A", ["binary_sensor.dev_a"])
        entry_b = _collapse_entry("cb", "Group B", ["binary_sensor.dev_b"])
        combined = _make_combined_entry("cc", "Collapsed", ["ca", "cb"])
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "binary_sensor.dev_a": DeviceState(entity_id="binary_sensor.dev_a"),
            }
            coord_b = EntityAvailabilityCoordinator(mock_hass, entry_b)
            coord_b._device_states = {
                "binary_sensor.dev_b": DeviceState(entity_id="binary_sensor.dev_b"),
            }
        mock_hass.data[DOMAIN] = {"ca": coord_a, "cb": coord_b}
        sensor = CombinedGroupSensor(mock_hass, combined, "C", "c", ["ca", "cb"])

        # Both entities resolve to the SAME device -> identical collapse_key ->
        # one representative row.
        ent_reg = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "shared_dev"
        ent_entry.area_id = None
        ent_reg.async_get.return_value = ent_entry
        dev_reg = MagicMock()
        device = MagicMock()
        device.name_by_user = None
        device.name = "Shared Device"
        dev_reg.async_get.return_value = device
        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg,
            ),
        ):
            row_groups = sensor.extra_state_attributes["row_groups"]

        # Exactly one representative row, carrying the union of both groups.
        assert len(row_groups) == 1, f"expected one collapsed row, got {row_groups}"
        (names,) = row_groups.values()
        assert names == ["Group A", "Group B"], (
            "collapsed device must union its members' source groups"
        )

    def test_row_groups_rebuilds_on_coordinator_replacement(self, mock_hass):
        """End-to-end D1: a source-group rename replaces its coordinator (fresh
        collapse_generation), which busts the device-map cache so row_groups
        re-primes with the new name — no manual cache clearing."""
        entry_a = _make_group_entry("ra", "Group A", ["binary_sensor.r1"])
        combined = _make_combined_entry("rc", "R", ["ra"])

        def _coord(entry):
            with patch.object(
                EntityAvailabilityCoordinator,
                "_async_save_storage",
                new_callable=AsyncMock,
            ):
                c = EntityAvailabilityCoordinator(mock_hass, entry)
            c._device_states = {
                "binary_sensor.r1": DeviceState(entity_id="binary_sensor.r1"),
            }
            # Simulate a coordinator that has ticked (generation advanced).
            c._collapse_generation = 3
            return c

        coord_old = _coord(entry_a)
        mock_hass.data[DOMAIN] = {"ra": coord_old}
        sensor = CombinedGroupSensor(mock_hass, combined, "R", "r", ["ra"])
        assert sensor.extra_state_attributes["row_groups"] == {
            "binary_sensor.r1": ["Group A"]
        }

        # Rename reloads the source group: a NEW coordinator object with the new
        # title and a reset (then first-refresh-bumped) generation replaces it.
        renamed = _make_group_entry("ra", "Renamed Group", ["binary_sensor.r1"])
        coord_new = _coord(renamed)
        coord_new._collapse_generation = 1  # fresh coordinator, differs from old 3
        mock_hass.data[DOMAIN] = {"ra": coord_new}

        # No manual cache busting: the differing collapse_generation must bust it.
        assert sensor.extra_state_attributes["row_groups"] == {
            "binary_sensor.r1": ["Renamed Group"]
        }, "rename must surface without manual cache clearing"

    def test_dm_rk_groups_and_full_cache_set_in_lockstep(self, mock_hass):
        """_dm_rk_groups and _dm_full_cache (rep_of) must be populated together by
        _device_map_of. The row_groups fold indexes self._dm_rk_groups[rk] without
        a guard, relying on this invariant — guard it so a future refactor that
        sets one cache without the other fails loudly here."""
        entry_a = _make_group_entry("la", "Group A", ["binary_sensor.l1"])
        combined = _make_combined_entry("lc", "L", ["la"])
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "binary_sensor.l1": DeviceState(entity_id="binary_sensor.l1"),
            }
        mock_hass.data[DOMAIN] = {"la": coord_a}
        sensor = CombinedGroupSensor(mock_hass, combined, "L", "l", ["la"])

        # Fresh instance: neither cache primed yet.
        assert sensor._dm_full_cache is None
        assert sensor._dm_rk_groups == {}

        merged, rep_of, _ = sensor._device_map_cached(sensor._active_coordinators())
        # After a build both are set, and every rep_of key has a _dm_rk_groups
        # entry (the no-guard fold's precondition).
        assert sensor._dm_full_cache is not None
        assert sensor._dm_rk_groups != {}
        missing = [rk for rk in rep_of if rk not in sensor._dm_rk_groups]
        assert missing == [], f"rep_of keys absent from _dm_rk_groups: {missing}"

    def test_attributes_battery_powered_via_device_states(
        self, mock_hass, combined_entry, coordinators
    ):
        """battery_powered counts devices with battery_level set when no battery map."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 80
        coordinators[1]._device_states["binary_sensor.b1"].battery_level = 55
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert attrs["battery_powered"] == 2
        assert attrs["groups"]["entry_a"]["battery_powered"] == 1
        assert attrs["groups"]["entry_b"]["battery_powered"] == 1

    def test_attributes_populate_per_entity_maps(
        self, mock_hass, combined_entry, coordinators
    ):
        """battery_levels/signal_levels/signal_units/suppressed_until/offline_since/
        last_seen/ok_signal_entities maps populate from device state."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        a1 = coordinators[0]._device_states["binary_sensor.a1"]
        a1.battery_level = 77
        a1.signal_level = -60
        a1.signal_unit = "dBm"
        a1.signal_quality = "ok"
        a1.last_changed = datetime(2026, 1, 2, 9, 0, 0, tzinfo=timezone.utc)
        b1 = coordinators[1]._device_states["binary_sensor.b1"]
        b1.is_suppressed = True
        b1.suppress_until = datetime(2026, 1, 3, 9, 0, 0, tzinfo=timezone.utc)
        # Shared entity_id in both coords: second pass finds it already in the
        # last_seen map (first-wins dedup skip branch).
        coordinators[1]._device_states["binary_sensor.a1"] = DeviceState(
            entity_id="binary_sensor.a1",
            last_changed=datetime(2026, 1, 4, 9, 0, 0, tzinfo=timezone.utc),
        )
        # signal must be enabled on a source group for signal maps / ok list.
        coordinators[0]._signal_enabled = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert attrs["battery_levels"]["binary_sensor.a1"] == 77
        assert attrs["signal_levels"]["binary_sensor.a1"] == -60
        assert attrs["signal_units"]["binary_sensor.a1"] == "dBm"
        assert "binary_sensor.a1" in attrs["ok_signal_entities"]
        assert "binary_sensor.a2" in attrs["offline_since"]
        assert "binary_sensor.b1" in attrs["suppressed_until"]
        assert "binary_sensor.a1" in attrs["last_seen"]

    def test_last_seen_uses_last_changed_when_staleness_use_last_updated(
        self, mock_hass, combined_entry
    ):
        """last_seen uses last_changed regardless of staleness_use_last_updated flag.

        Regression test for GitHub #85: DeviceState has no last_updated field;
        the old code raised AttributeError when staleness_use_last_updated=True.
        Uses a real coordinator built from entry data with the flag set — mirrors
        the actual prod flow that triggered the crash.
        """
        lc = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)
        group_entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group ULU",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: "Group ULU",
                CONF_ENTITIES: ["binary_sensor.x1"],
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_STALENESS_USE_LAST_UPDATED: True,
            },
            entry_id="entry_ulu",
            unique_id=f"{DOMAIN}_group_ulu",
        )
        group_entry.add_to_hass(mock_hass)
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord = EntityAvailabilityCoordinator(mock_hass, group_entry)
            coord._device_states["binary_sensor.x1"] = DeviceState(
                entity_id="binary_sensor.x1", last_changed=lc
            )
        mock_hass.data[DOMAIN] = {"entry_ulu": coord}
        combined = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Combined ULU",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
                CONF_GROUP_NAME: "Combined ULU",
                CONF_COMBINED_GROUPS: ["entry_ulu"],
            },
            entry_id="combined_ulu",
            unique_id=f"{DOMAIN}_combined_ulu",
        )
        sensor = CombinedGroupSensor(
            mock_hass, combined, "Combined ULU", "combined_ulu", ["entry_ulu"]
        )
        attrs = sensor.extra_state_attributes
        assert "binary_sensor.x1" in attrs["last_seen"]
        assert attrs["last_seen"]["binary_sensor.x1"] == lc.isoformat()

    def test_attributes_battery_powered_via_battery_map(
        self, mock_hass, group_entry_a, group_entry_b, coordinators
    ):
        """battery_powered uses CONF_BATTERY_ENTITY_MAP when present."""

        group_entry_a_with_map = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: "Group A",
                CONF_ENTITIES: ["binary_sensor.a1", "binary_sensor.a2"],
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_BATTERY_ENTITY_MAP: {
                    "binary_sensor.a1": "sensor.a1_battery",
                    "binary_sensor.a2": None,
                },
            },
            entry_id="entry_a",
        )
        combined_entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Combined",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
                CONF_GROUP_NAME: "Combined",
                CONF_COMBINED_GROUPS: ["entry_a", "entry_b"],
            },
            entry_id="combined_1",
        )
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, group_entry_a_with_map)
            coord_a._device_states = {
                "binary_sensor.a1": DeviceState(entity_id="binary_sensor.a1"),
                "binary_sensor.a2": DeviceState(entity_id="binary_sensor.a2"),
            }
        mock_hass.data[DOMAIN] = {
            "entry_a": coord_a,
            "entry_b": coordinators[1],
        }
        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Combined",
            "combined",
            ["entry_a", "entry_b"],
        )
        attrs = sensor.extra_state_attributes
        # Group A: 1 non-None value in map; Group B: no map → 0
        assert attrs["groups"]["entry_a"]["battery_powered"] == 1
        assert attrs["groups"]["entry_b"]["battery_powered"] == 0
        assert attrs["battery_powered"] == 1

    def test_attributes_battery_powered_zero_when_no_battery(
        self, mock_hass, combined_entry, coordinators
    ):
        """battery_powered is 0 when no devices have battery_level set."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.extra_state_attributes["battery_powered"] == 0

    def test_battery_powered_deduplicated_via_device_states(
        self, mock_hass, group_entry_a
    ):
        """battery_powered is 1 when same entity with battery_level appears in two groups."""
        shared_entry = _make_group_entry(
            "entry_shared", "Shared", ["binary_sensor.a1", "binary_sensor.shared"]
        )
        combined = _make_combined_entry(
            "combined_bat", "Bat", ["entry_a", "entry_shared"]
        )
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, group_entry_a)
            coord_a._device_states = {
                "binary_sensor.a1": DeviceState(
                    entity_id="binary_sensor.a1", battery_level=80
                ),
            }
            coord_shared = EntityAvailabilityCoordinator(mock_hass, shared_entry)
            coord_shared._device_states = {
                "binary_sensor.a1": DeviceState(
                    entity_id="binary_sensor.a1", battery_level=80
                ),
                "binary_sensor.shared": DeviceState(entity_id="binary_sensor.shared"),
            }
        mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_shared": coord_shared}
        sensor = CombinedGroupSensor(
            mock_hass, combined, "Bat", "bat", ["entry_a", "entry_shared"]
        )
        assert sensor.extra_state_attributes["battery_powered"] == 1

    def test_battery_powered_deduplicated_mixed_config(self, mock_hass):
        """battery_powered counts entity once when one group uses battery_map and another uses battery_level for the same device."""
        entry_map = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group Map",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: "Group Map",
                CONF_ENTITIES: ["binary_sensor.a1"],
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_BATTERY_ENTITY_MAP: {"binary_sensor.a1": "sensor.a1_bat"},
            },
            entry_id="entry_map",
        )
        entry_level = _make_group_entry(
            "entry_level", "Group Level", ["binary_sensor.a1"]
        )
        combined = _make_combined_entry(
            "combined_mix", "Mix", ["entry_map", "entry_level"]
        )
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_map = EntityAvailabilityCoordinator(mock_hass, entry_map)
            coord_map._device_states = {
                "binary_sensor.a1": DeviceState(entity_id="binary_sensor.a1"),
            }
            coord_level = EntityAvailabilityCoordinator(mock_hass, entry_level)
            coord_level._device_states = {
                "binary_sensor.a1": DeviceState(
                    entity_id="binary_sensor.a1", battery_level=75
                ),
            }
        mock_hass.data[DOMAIN] = {"entry_map": coord_map, "entry_level": coord_level}
        sensor = CombinedGroupSensor(
            mock_hass, combined, "Mix", "mix", ["entry_map", "entry_level"]
        )
        assert sensor.extra_state_attributes["battery_powered"] == 1

    def test_attributes_missing_groups(self, mock_hass, combined_entry, coordinators):
        """missing_groups attribute present when a source group is not in hass.data."""
        # Only load entry_a
        mock_hass.data[DOMAIN] = {"entry_a": coordinators[0]}
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert "missing_groups" in attrs
        assert "entry_b" in attrs["missing_groups"]

    def test_groups_entity_id_none_when_summary_not_registered(
        self, mock_hass, combined_entry, coordinators, caplog
    ):
        """groups[entry_id]['entity_id'] is None and a warning is logged when the group summary sensor is not in the entity registry."""
        import logging

        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        registry_mock = MagicMock()
        registry_mock.async_get_entity_id.return_value = None
        with (
            patch(
                "custom_components.entity_availability.combined_sensor.er.async_get",
                return_value=registry_mock,
            ),
            caplog.at_level(
                logging.WARNING,
                logger="custom_components.entity_availability.combined_sensor",
            ),
        ):
            attrs = sensor.extra_state_attributes
        assert attrs["groups"]["entry_a"]["entity_id"] is None
        assert any("entry_a" in r.message for r in caplog.records)

    def test_groups_entity_id_set_when_summary_registered(
        self, mock_hass, combined_entry, coordinators
    ):
        """groups[entry_id]['entity_id'] is populated when group summary is in the registry."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        registry_mock = MagicMock()
        registry_mock.async_get_entity_id.return_value = "sensor.group_a_summary"
        with patch(
            "custom_components.entity_availability.combined_sensor.er.async_get",
            return_value=registry_mock,
        ):
            attrs = sensor.extra_state_attributes
        assert attrs["groups"]["entry_a"]["entity_id"] == "sensor.group_a_summary"

    def test_unique_id(self, mock_hass, combined_entry, coordinators):
        """unique_id uses entry_id + suffix."""
        mock_hass.data[DOMAIN] = {}
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.unique_id == "combined_1_combined_summary"

    def test_battery_enabled_false_when_all_thresholds_zero(
        self, mock_hass, combined_entry, coordinators
    ):
        """battery_enabled must be False when all groups have battery_threshold=0 — card must never show battery."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        for coord in coordinators:
            object.__setattr__(
                coord.entry, "_data", {**coord.entry.data, CONF_BATTERY_THRESHOLD: 0}
            )
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert attrs["battery_enabled"] is False

    def test_staleness_enabled_false_when_all_thresholds_zero(
        self, mock_hass, combined_entry, coordinators
    ):
        """staleness_enabled must be False when all groups have staleness_threshold=0 — card must never show stale."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        for coord in coordinators:
            object.__setattr__(
                coord.entry, "_data", {**coord.entry.data, CONF_STALENESS_THRESHOLD: 0}
            )
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert attrs["staleness_enabled"] is False

    def test_no_state_class(self, mock_hass, combined_entry, coordinators):
        """Count only changes on group edit — must not generate statistics."""
        mock_hass.data[DOMAIN] = {}
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.state_class is None

    def _setup_relay_sensor(self, mock_hass, combined_entry, coordinators):
        """Register the combined sensor on the bus; return the sensor.

        Shared by both halves of the relay test block. Populates hass.data with
        the REAL member coordinators (the relay's nesting guard checks they are
        EntityAvailabilityCoordinator instances), stubs the state write, and
        registers the eight bus listeners via async_added_to_hass.
        """
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        sensor.async_write_ha_state = lambda: None
        # The base sensor subscribes to each coordinator; a real listener arms the
        # coordinator's refresh timer and lingers past teardown. The relay path
        # fires off the bus, not these callbacks, so stub them to no-op unsubs.
        for coord in coordinators:
            coord.async_add_listener = lambda cb, ctx=None: lambda: None
        return sensor

    @staticmethod
    def _fire_group_event(hass, event_name, entry_id, entity_id, **extra):
        """Fire a per-group bus event the way a member coordinator would.

        entry_id = the firing member group's entry_id (→ relay filter matches it
        against the combined group's member set). Per-entity edge fields (battery_level,
        offline_since, stale_since, signal_level, …) go in via **extra and pass straight
        through the relay. The combined sensor re-fires the same event_name under its
        own entry_id — capture both and select by entry_id.
        """
        data = {"entity_id": entity_id, "group": "src", "entry_id": entry_id, **extra}
        hass.bus.async_fire(event_name, data)

    async def test_relay_offline_event_when_entity_goes_offline(
        self, mock_hass, combined_entry, coordinators
    ):
        """A member group's offline event is re-fired under the combined entry_id."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        events = async_capture_events(mock_hass, "entity_availability_offline")

        # a2 is offline in fixture; group A fires offline for it.
        self._fire_group_event(
            mock_hass,
            "entity_availability_offline",
            "entry_a",
            "binary_sensor.a2",
            offline_since="2026-01-01T12:00:00+00:00",
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["entity_id"] == "binary_sensor.a2"
        assert data["group"] == "Combined"
        assert "binary_sensor.a2" in data["offline_entities"]
        assert data["offline_count"] == 1
        # per-entity edge field passes straight through
        assert data["offline_since"] == "2026-01-01T12:00:00+00:00"

    async def test_relay_offline_carries_source_groups(
        self, mock_hass, combined_entry, coordinators
    ):
        """source_groups lists the group_name(s) of coordinators owning the entity."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        events = async_capture_events(mock_hass, "entity_availability_offline")
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_a", "binary_sensor.a2"
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        # a2 lives in coordinator_a (title "Group A")
        assert combined[0].data["source_groups"] == ["Group A"]

    async def test_relay_source_groups_lists_all_owning_coordinators(
        self, mock_hass, combined_entry, coordinators
    ):
        """When two coordinators own the same entity, source_groups lists both."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        # b1 owned by both coordinators and offline in both.
        coordinators[0]._device_states["binary_sensor.b1"] = DeviceState(
            entity_id="binary_sensor.b1", is_offline=True
        )
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False

        events = async_capture_events(mock_hass, "entity_availability_offline")
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_a", "binary_sensor.b1"
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        assert combined[0].data["source_groups"] == sorted(["Group A", "Group B"])

    async def test_relay_shared_entity_fires_once_when_both_owners_fire(
        self, mock_hass, combined_entry, coordinators
    ):
        """An entity owned by two member groups relays exactly ONCE.

        Both coordinators fire their own child event for the shared entity (that is
        how the per-group coordinators work — each owns its own device_states copy).
        The old diff-set design dedup'd via frozenset membership; the relay must
        reproduce single-fire via the owner gate (relay only from min active owner's
        entry_id). Without the gate this fires twice → duplicate automations.
        """
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        # b1 owned + offline in BOTH coordinators; drop the pre-existing a2 offline.
        coordinators[0]._device_states["binary_sensor.b1"] = DeviceState(
            entity_id="binary_sensor.b1", is_offline=True
        )
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False

        events = async_capture_events(mock_hass, "entity_availability_offline")
        # BOTH owners fire for the shared entity, as the real coordinators would.
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_a", "binary_sensor.b1"
        )
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_b", "binary_sensor.b1"
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1, f"shared entity must relay once, got {len(combined)}"
        # The surviving fire is from the first active owner (min entry_id = entry_a),
        # but still lists both owning groups.
        assert combined[0].data["entity_id"] == "binary_sensor.b1"
        assert combined[0].data["source_groups"] == sorted(["Group A", "Group B"])

    async def test_relay_shared_entity_relays_when_only_sibling_owner_fires(
        self, mock_hass, combined_entry, coordinators
    ):
        """If the primary (min entry_id) owner is unloaded, a surviving sibling relays.

        Gate is over CURRENTLY-ACTIVE owners — if entry_a is gone from hass.data,
        entry_b becomes the first active owner and its event must still relay (else
        the shared entity's event would be silently swallowed).
        """
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        # b1 owned + offline in both, but entry_a's coordinator is unloaded.
        coordinators[0]._device_states["binary_sensor.b1"] = DeviceState(
            entity_id="binary_sensor.b1", is_offline=True
        )
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False
        del mock_hass.data[DOMAIN]["entry_a"]

        events = async_capture_events(mock_hass, "entity_availability_offline")
        # Only the surviving sibling fires (entry_a is gone).
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_b", "binary_sensor.b1"
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1, "surviving sibling owner must still relay"
        assert combined[0].data["entity_id"] == "binary_sensor.b1"
        # Only Group B is active now.
        assert combined[0].data["source_groups"] == ["Group B"]

    async def test_relay_shared_entity_relays_when_min_owner_suppressed(
        self, mock_hass, combined_entry, coordinators
    ):
        """Shared entity suppressed in the MIN-id owner still relays via the sibling.

        A member coordinator does NOT fire a child event for a suppressed entity
        (coordinator.py: `if device.is_suppressed: ... continue` before every
        pending_events.append). But suppress does not remove the entity from the
        coord's device_states, so a plain membership walk would elect the suppressed
        min-id owner (entry_a) for the single-fire gate — and the gate would then
        reject entry_b's event, the only one actually fired → ZERO combined events
        while the fleet count still shows the entity offline. The gate must be built
        from the same predicate the count uses (essential AND unsuppressed) — not
        the raw fire set. Suppress gates firing AND the count; NE does NOT gate
        firing (an NE device still fires) but IS dropped from the count, so the gate
        excludes NE too, to stay aligned with the count rather than the fire set.
        """
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        # b1 owned by both; SUPPRESSED in entry_a (min id, never fires), active
        # + offline in entry_b (fires). Drop the pre-existing a2 offline.
        coordinators[0]._device_states["binary_sensor.b1"] = DeviceState(
            entity_id="binary_sensor.b1", is_offline=True, is_suppressed=True
        )
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False

        events = async_capture_events(mock_hass, "entity_availability_offline")
        # Only entry_b fires — entry_a is suppressed for b1, so its coordinator
        # emits no child event for this transition (mirrors the real coordinator).
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_b", "binary_sensor.b1"
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1, (
            "suppressed min-id owner must not swallow the sibling's event "
            f"(got {len(combined)} combined events)"
        )
        assert combined[0].data["entity_id"] == "binary_sensor.b1"
        # Count reflects the unsuppressed owner's view: b1 is offline.
        assert combined[0].data["offline_count"] >= 1

    async def test_relay_recovered_carries_source_groups(
        self, mock_hass, combined_entry, coordinators
    ):
        """RECOVERED event includes source_groups for the recovered entity."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        # a2 back online — recovered fires.
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False

        events = async_capture_events(mock_hass, "entity_availability_recovered")
        self._fire_group_event(
            mock_hass,
            "entity_availability_recovered",
            "entry_a",
            "binary_sensor.a2",
            downtime_seconds=42,
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        assert combined[0].data["source_groups"] == ["Group A"]

    async def test_relay_recovered_event_when_entity_recovers(
        self, mock_hass, combined_entry, coordinators
    ):
        """recovered re-fire: flipped entity excluded from the fleet snapshot."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False

        events = async_capture_events(mock_hass, "entity_availability_recovered")
        self._fire_group_event(
            mock_hass,
            "entity_availability_recovered",
            "entry_a",
            "binary_sensor.a2",
            downtime_seconds=42,
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["entity_id"] == "binary_sensor.a2"
        assert data["offline_count"] == 0
        assert data["offline_entities"] == []
        assert data["downtime_seconds"] == 42

    async def test_relay_ignores_non_member_group(
        self, mock_hass, combined_entry, coordinators
    ):
        """An event from a group NOT in the combined member set is not re-fired."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        events = async_capture_events(mock_hass, "entity_availability_offline")
        # entry_stranger is not a member of combined_1.
        self._fire_group_event(
            mock_hass,
            "entity_availability_offline",
            "entry_stranger",
            "binary_sensor.x",
        )
        await mock_hass.async_block_till_done()

        assert [e for e in events if e.data["entry_id"] == "combined_1"] == []

    async def test_relay_nesting_guard_skips_missing_coordinator(
        self, mock_hass, combined_entry, coordinators
    ):
        """A member entry_id with no real coordinator in hass.data is not relayed.

        Belt-and-suspenders nesting guard: the member must resolve to an
        EntityAvailabilityCoordinator. A combined (or stale) entry would not.
        """
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        # entry_a is a member but its coordinator is gone from hass.data.
        del mock_hass.data[DOMAIN]["entry_a"]

        events = async_capture_events(mock_hass, "entity_availability_offline")
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_a", "binary_sensor.a2"
        )
        await mock_hass.async_block_till_done()

        assert [e for e in events if e.data["entry_id"] == "combined_1"] == []

    async def test_relay_fan_out_two_entities_offline(
        self, mock_hass, combined_entry, coordinators
    ):
        """Two member groups each firing offline → two combined re-fires.

        Relay re-fires once per child event (no collapse across children); each
        carries the same whole-fleet snapshot.
        """
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        # a2 already offline; make b1 offline too so the fleet snapshot = {a2, b1}.
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True

        events = async_capture_events(mock_hass, "entity_availability_offline")
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_a", "binary_sensor.a2"
        )
        self._fire_group_event(
            mock_hass, "entity_availability_offline", "entry_b", "binary_sensor.b1"
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 2
        assert {e.data["entity_id"] for e in combined} == {
            "binary_sensor.a2",
            "binary_sensor.b1",
        }
        for e in combined:
            assert e.data["offline_count"] == 2
            assert set(e.data["offline_entities"]) == {
                "binary_sensor.a2",
                "binary_sensor.b1",
            }

    async def test_relay_offline_payload_matches_individual_group_shape(
        self, mock_hass, combined_entry, coordinators
    ):
        """Combined offline event has entity_id, group, entry_id, counts, source_groups."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()

        events = async_capture_events(mock_hass, "entity_availability_offline")
        self._fire_group_event(
            mock_hass,
            "entity_availability_offline",
            "entry_a",
            "binary_sensor.a2",
            offline_since="2026-01-01T12:00:00+00:00",
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["entity_id"] == "binary_sensor.a2"
        assert data["group"] == "Combined"
        assert data["entry_id"] == "combined_1"
        assert data["offline_count"] == 1
        assert "binary_sensor.a2" in data["offline_entities"]
        assert data["offline_since"] == "2026-01-01T12:00:00+00:00"
        assert isinstance(data["offline_since"], str)
        assert data["source_groups"] == ["Group A"]

    async def test_relay_low_battery_event_when_entity_goes_low(
        self, mock_hass, combined_entry, coordinators
    ):
        """A member group's low_battery event is re-fired under the combined entry_id."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        # live state drives the fleet count; payload battery_level passes through
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True

        events = async_capture_events(mock_hass, EVENT_LOW_BATTERY)
        self._fire_group_event(
            mock_hass, EVENT_LOW_BATTERY, "entry_a", "binary_sensor.a1", battery_level=8
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["entity_id"] == "binary_sensor.a1"
        assert data["group"] == "Combined"
        assert data["battery_level"] == 8
        assert data["low_battery_count"] == 1
        assert "binary_sensor.a1" in data["low_battery_entities"]
        assert data["source_groups"] == ["Group A"]

    async def test_relay_battery_ok_event_when_entity_recovers(
        self, mock_hass, combined_entry, coordinators
    ):
        """battery_ok falling edge: recovered entity excluded, count reflects remaining."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = False

        events = async_capture_events(mock_hass, EVENT_BATTERY_OK)
        self._fire_group_event(
            mock_hass, EVENT_BATTERY_OK, "entry_a", "binary_sensor.a1", battery_level=75
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["entity_id"] == "binary_sensor.a1"
        assert data["battery_level"] == 75
        assert data["low_battery_count"] == 0
        assert data["low_battery_entities"] == []
        assert data["source_groups"] == ["Group A"]

    async def test_relay_fan_out_two_entities_low_battery(
        self, mock_hass, combined_entry, coordinators
    ):
        """Two child groups each fire low_battery → two combined re-fires, count=2 both."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True
        coordinators[1]._device_states["binary_sensor.b1"].is_low_battery = True

        events = async_capture_events(mock_hass, EVENT_LOW_BATTERY)
        self._fire_group_event(
            mock_hass, EVENT_LOW_BATTERY, "entry_a", "binary_sensor.a1", battery_level=5
        )
        self._fire_group_event(
            mock_hass, EVENT_LOW_BATTERY, "entry_b", "binary_sensor.b1", battery_level=9
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 2
        assert {e.data["entity_id"] for e in combined} == {
            "binary_sensor.a1",
            "binary_sensor.b1",
        }
        for e in combined:
            assert e.data["low_battery_count"] == 2
            assert set(e.data["low_battery_entities"]) == {
                "binary_sensor.a1",
                "binary_sensor.b1",
            }

    async def test_relay_low_battery_payload_shape(
        self, mock_hass, combined_entry, coordinators
    ):
        """Re-fired low_battery payload carries the full combined key set."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True

        events = async_capture_events(mock_hass, EVENT_LOW_BATTERY)
        self._fire_group_event(
            mock_hass,
            EVENT_LOW_BATTERY,
            "entry_a",
            "binary_sensor.a1",
            battery_level=12,
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        assert set(combined[0].data.keys()) >= {
            "entity_id",
            "group",
            "entry_id",
            "battery_level",
            "low_battery_count",
            "low_battery_entities",
            "source_groups",
        }

    async def test_relay_stale_event_when_entity_goes_stale(
        self, mock_hass, combined_entry, coordinators
    ):
        """NEW combined event: stale is re-fired under the combined entry_id.

        Combined never fired stale pre-unify (only per-group coordinators did);
        the relay path now surfaces it with a device-collapsed fleet snapshot.
        """
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        coordinators[0]._device_states["binary_sensor.a1"].is_stale = True

        events = async_capture_events(mock_hass, EVENT_STALE)
        self._fire_group_event(
            mock_hass,
            EVENT_STALE,
            "entry_a",
            "binary_sensor.a1",
            stale_since="2026-11-02T00:00:00+00:00",
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["entity_id"] == "binary_sensor.a1"
        assert data["group"] == "Combined"
        assert data["stale_since"] == "2026-11-02T00:00:00+00:00"
        assert data["stale_count"] == 1
        assert "binary_sensor.a1" in data["stale_entities"]
        assert data["source_groups"] == ["Group A"]

    async def test_relay_stale_recovered_excludes_recovered(
        self, mock_hass, combined_entry, coordinators
    ):
        """stale_recovered falling edge: recovered entity excluded, count = remaining."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        coordinators[0]._device_states["binary_sensor.a1"].is_stale = False

        events = async_capture_events(mock_hass, EVENT_STALE_RECOVERED)
        self._fire_group_event(
            mock_hass,
            EVENT_STALE_RECOVERED,
            "entry_a",
            "binary_sensor.a1",
            stale_since="2026-11-02T00:00:00+00:00",
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["stale_count"] == 0
        assert data["stale_entities"] == []
        assert data["source_groups"] == ["Group A"]

    async def test_relay_poor_signal_event(
        self, mock_hass, combined_entry, coordinators
    ):
        """NEW combined event: poor_signal re-fired; count from signal_quality=='poor'."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        coordinators[0]._device_states["binary_sensor.a1"].signal_quality = "poor"

        events = async_capture_events(mock_hass, EVENT_POOR_SIGNAL)
        self._fire_group_event(
            mock_hass,
            EVENT_POOR_SIGNAL,
            "entry_a",
            "binary_sensor.a1",
            signal_level=-95,
            signal_quality="poor",
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["entity_id"] == "binary_sensor.a1"
        assert data["signal_level"] == -95
        assert data["poor_signal_count"] == 1
        assert "binary_sensor.a1" in data["poor_signal_entities"]
        assert data["source_groups"] == ["Group A"]

    async def test_relay_signal_ok_excludes_recovered(
        self, mock_hass, combined_entry, coordinators
    ):
        """signal_ok falling edge: recovered entity excluded (quality no longer 'poor')."""
        sensor = self._setup_relay_sensor(mock_hass, combined_entry, coordinators)
        await sensor.async_added_to_hass()
        coordinators[0]._device_states["binary_sensor.a1"].signal_quality = "ok"

        events = async_capture_events(mock_hass, EVENT_SIGNAL_OK)
        self._fire_group_event(
            mock_hass,
            EVENT_SIGNAL_OK,
            "entry_a",
            "binary_sensor.a1",
            signal_level=-70,
            signal_quality="ok",
        )
        await mock_hass.async_block_till_done()

        combined = [e for e in events if e.data["entry_id"] == "combined_1"]
        assert len(combined) == 1
        data = combined[0].data
        assert data["poor_signal_count"] == 0
        assert data["poor_signal_entities"] == []

    def test_unrecorded_attributes_covers_all_per_entity_keys(self):
        """All large per-entity keys must be excluded from recorder."""
        expected_unrecorded = {
            "display_names",
            "row_groups",
            "entities",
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
        assert expected_unrecorded <= CombinedGroupSensor._unrecorded_attributes


# ---------------------------------------------------------------------------
# CombinedOfflineCountSensor
# ---------------------------------------------------------------------------


class TestCombinedOfflineCountSensor:
    """Tests for CombinedOfflineCountSensor."""

    def _sensor(self, hass, entry, coordinators):
        return CombinedOfflineCountSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_native_value_sums_offline(self, mock_hass, combined_entry, coordinators):
        """native_value counts unsuppressed offline devices across groups."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 1

    def test_native_value_suppressed_excluded(
        self, mock_hass, combined_entry, coordinators
    ):
        """Suppressed offline devices not counted."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].is_suppressed = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 0

    def test_native_value_multiple_groups(
        self, mock_hass, combined_entry, coordinators
    ):
        """Offline count sums across all groups."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 2

    def test_attributes(self, mock_hass, combined_entry, coordinators):
        """extra_state_attributes has entities list and count."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert attrs["count"] == 1
        assert "binary_sensor.a2" in attrs["entities"]

    def test_entity_id(self, mock_hass, combined_entry, coordinators):
        """entity_id uses combined slug."""
        mock_hass.data[DOMAIN] = {}
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert (
            sensor.entity_id
            == "sensor.entity_availability_combined_combined_offline_count"
        )

    def test_unique_id(self, mock_hass, combined_entry, coordinators):
        """unique_id uses entry_id + suffix."""
        mock_hass.data[DOMAIN] = {}
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.unique_id == "combined_1_combined_offline_count"


# ---------------------------------------------------------------------------
# CombinedOfflineEntitiesSensor
# ---------------------------------------------------------------------------


class TestCombinedOfflineEntitiesSensor:
    """Tests for CombinedOfflineEntitiesSensor."""

    def _sensor(self, hass, entry, coordinators):
        return CombinedOfflineEntitiesSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_native_value_none_when_all_online(
        self, mock_hass, combined_entry, coordinators
    ):
        """Returns 'None' string when no devices are offline."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == "None"

    def test_native_value_uses_friendly_name(
        self, mock_hass, combined_entry, coordinators
    ):
        """Offline device shown with its friendly name."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        mock_hass.states.async_set(
            "binary_sensor.a2", STATE_UNAVAILABLE, {"friendly_name": "Sensor A2"}
        )
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert "Sensor A2" in sensor.native_value

    def test_native_value_truncates_at_255(
        self, mock_hass, combined_entry, coordinators
    ):
        """native_value is truncated to MAX_STATE_LENGTH chars."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # Add many offline devices with long names
        for i in range(30):
            eid = f"binary_sensor.long_{i:03d}"
            coordinators[0]._device_states[eid] = DeviceState(
                entity_id=eid, is_offline=True
            )
            mock_hass.states.async_set(
                eid,
                STATE_UNAVAILABLE,
                {"friendly_name": f"Very Long Device Name Number {i:03d}"},
            )
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        value = sensor.native_value
        assert len(value) <= MAX_STATE_LENGTH
        assert value.endswith("...")

    def test_native_value_suppressed_excluded(
        self, mock_hass, combined_entry, coordinators
    ):
        """Suppressed devices not shown in offline list."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].is_suppressed = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == "None"

    def test_extra_state_attributes(self, mock_hass, combined_entry, coordinators):
        """extra_state_attributes has entities list and count."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert "entities" in attrs
        assert "count" in attrs
        assert attrs["count"] == 1
        assert "binary_sensor.a2" in attrs["entities"]


# ---------------------------------------------------------------------------
# CombinedLowBatterySensor
# ---------------------------------------------------------------------------


class TestCombinedLowBatterySensor:
    """Tests for CombinedLowBatterySensor."""

    def _sensor(self, hass, entry, coordinators):
        return CombinedLowBatterySensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_native_value_none_when_no_low_battery(
        self, mock_hass, combined_entry, coordinators
    ):
        """Returns 'None' when no devices have low battery."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == "None"

    def test_native_value_shows_battery_level(
        self, mock_hass, combined_entry, coordinators
    ):
        """Low-battery devices shown with percentage."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 12
        mock_hass.states.async_set(
            "binary_sensor.a1", STATE_ON, {"friendly_name": "Sensor A1"}
        )
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert "Sensor A1 (12%)" in sensor.native_value

    def test_extra_state_attributes(self, mock_hass, combined_entry, coordinators):
        """extra_state_attributes has devices map and count."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 8
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert attrs["count"] == 1
        assert attrs["devices"]["binary_sensor.a1"] == "8%"

    def test_combined_low_battery_sensor_excludes_offline_devices(
        self, mock_hass, combined_entry, coordinators
    ):
        """Offline+low-battery device must not appear in native_value or extra_state_attributes."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 7
        coordinators[0]._device_states["binary_sensor.a1"].is_offline = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == "None"
        attrs = sensor.extra_state_attributes
        assert attrs["count"] == 0
        assert "binary_sensor.a1" not in attrs["devices"]


# ---------------------------------------------------------------------------
# CombinedLowBatteryCountSensor
# ---------------------------------------------------------------------------


class TestCombinedLowBatteryCountSensor:
    """Tests for CombinedLowBatteryCountSensor."""

    def _sensor(self, hass, entry, coordinators):
        return CombinedLowBatteryCountSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_native_value_zero_when_none(self, mock_hass, combined_entry, coordinators):
        """Returns 0 when no low-battery devices."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 0

    def test_native_value_counts_across_groups(
        self, mock_hass, combined_entry, coordinators
    ):
        """Counts low-battery devices across all groups."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 5
        coordinators[1]._device_states["binary_sensor.b1"].is_low_battery = True
        coordinators[1]._device_states["binary_sensor.b1"].battery_level = 10
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 2

    def test_native_value_excludes_suppressed(
        self, mock_hass, combined_entry, coordinators
    ):
        """Suppressed low-battery devices not counted."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 5
        coordinators[0]._device_states["binary_sensor.a1"].is_suppressed = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 0

    def test_combined_low_battery_count_excludes_offline_devices(
        self, mock_hass, combined_entry, coordinators
    ):
        """Offline+low-battery device must not be counted — it belongs in offline metrics."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 5
        coordinators[0]._device_states["binary_sensor.a1"].is_offline = True
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 0

    def test_unique_id(self, mock_hass, combined_entry, coordinators):
        """unique_id uses entry_id + suffix."""
        mock_hass.data[DOMAIN] = {}
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert sensor.unique_id == "combined_1_combined_low_battery_count"


# ---------------------------------------------------------------------------
# Regression: stale entity with healthy battery must NOT appear as low battery
# ---------------------------------------------------------------------------


class TestStaleButHealthyBatteryNotLowBattery:
    """Regression tests: stale entities with battery above threshold excluded from combined low-battery sensors."""

    def test_stale_healthy_battery_not_counted_by_combined_low_battery_count(
        self, mock_hass, combined_entry, coordinators
    ):
        """Stale entity with battery above threshold is NOT counted as low battery in combined sensor."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # Stale but healthy: is_degraded=True, is_stale=True, is_low_battery=False
        coordinators[0]._device_states["binary_sensor.a1"].is_degraded = True
        coordinators[0]._device_states["binary_sensor.a1"].is_stale = True
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = False
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 50
        sensor = CombinedLowBatteryCountSensor(
            mock_hass,
            combined_entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )
        assert sensor.native_value == 0

    def test_genuine_low_battery_still_counted_by_combined_sensor(
        self, mock_hass, combined_entry, coordinators
    ):
        """Entity with battery genuinely below threshold IS counted as low battery in combined sensor."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].is_degraded = True
        coordinators[0]._device_states["binary_sensor.a1"].is_low_battery = True
        coordinators[0]._device_states["binary_sensor.a1"].battery_level = 15
        sensor = CombinedLowBatteryCountSensor(
            mock_hass,
            combined_entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )
        assert sensor.native_value == 1


# ---------------------------------------------------------------------------
# async_setup_entry: coordinator list
# ---------------------------------------------------------------------------


class TestAsyncSetupEntry:
    """Tests for the combined_sensor.async_setup_entry function."""

    async def test_setup_builds_coordinator_list_from_hass_data(
        self, mock_hass: HomeAssistant, group_entry_a, group_entry_b, combined_entry
    ):
        """Only coordinators present in hass.data[DOMAIN] are used."""
        coord_a = MagicMock(spec=EntityAvailabilityCoordinator)
        coord_a.entry = group_entry_a
        # entry_b not loaded — should be skipped
        mock_hass.data[DOMAIN] = {"entry_a": coord_a}

        group_entry_a.add_to_hass(mock_hass)
        group_entry_b.add_to_hass(mock_hass)
        combined_entry.add_to_hass(mock_hass)

        added = []

        def _fake_add(entities):
            added.extend(entities)

        await async_setup_entry(mock_hass, combined_entry, _fake_add)
        # Sensors were registered
        assert len(added) > 0

    async def test_setup_registers_six_sensors(
        self, mock_hass: HomeAssistant, group_entry_a, group_entry_b, combined_entry
    ):
        """async_setup_entry registers exactly 6 sensors (including recently_offline/recovered)."""
        coord_a = MagicMock(spec=EntityAvailabilityCoordinator)
        coord_a.entry = group_entry_a
        coord_b = MagicMock(spec=EntityAvailabilityCoordinator)
        coord_b.entry = group_entry_b
        mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_b": coord_b}

        group_entry_a.add_to_hass(mock_hass)
        group_entry_b.add_to_hass(mock_hass)
        combined_entry.add_to_hass(mock_hass)

        added = []

        def _fake_add(entities):
            added.extend(entities)

        await async_setup_entry(mock_hass, combined_entry, _fake_add)
        assert len(added) == 11
        types = {type(s) for s in added}
        assert CombinedOfflineCountSensor in types
        assert CombinedRecentlyOfflineSensor in types
        assert CombinedRecentlyRecoveredSensor in types

    async def test_setup_self_heals_dead_member_id(
        self, mock_hass: HomeAssistant, group_entry_a, group_entry_b
    ):
        """A member id with no config entry (deleted group) is pruned from the
        combined's stored combined_groups + overrides on setup; live members kept."""
        group_entry_a.add_to_hass(mock_hass)
        group_entry_b.add_to_hass(mock_hass)
        combined = _make_combined_entry(
            "c_heal", "Heal", ["entry_a", "dead_id", "entry_b"]
        )
        combined.add_to_hass(mock_hass)
        mock_hass.config_entries.async_update_entry(
            combined,
            data={
                **combined.data,
                CONF_COMBINED_GROUPS_OVERRIDES: {"dead_id": "keep", "entry_a": "keep"},
            },
        )

        await async_setup_entry(mock_hass, combined, lambda e: None)

        assert combined.data[CONF_COMBINED_GROUPS] == ["entry_a", "entry_b"]
        assert "dead_id" not in combined.data[CONF_COMBINED_GROUPS_OVERRIDES]
        assert combined.data[CONF_COMBINED_GROUPS_OVERRIDES] == {"entry_a": "keep"}

    async def test_setup_no_rewrite_when_all_members_live(
        self, mock_hass: HomeAssistant, group_entry_a, group_entry_b, combined_entry
    ):
        """All members resolve → async_update_entry NOT called (no spurious reload)."""
        group_entry_a.add_to_hass(mock_hass)
        group_entry_b.add_to_hass(mock_hass)
        combined_entry.add_to_hass(mock_hass)

        with patch.object(mock_hass.config_entries, "async_update_entry") as upd:
            await async_setup_entry(mock_hass, combined_entry, lambda e: None)

        upd.assert_not_called()


# ---------------------------------------------------------------------------
# CombinedRecentlyOfflineSensor
# ---------------------------------------------------------------------------

_NOW = datetime(2026, 5, 9, 12, 0, 0, tzinfo=timezone.utc)


def _make_recently_offline_sensor(hass, entry, coordinators):
    return CombinedRecentlyOfflineSensor(
        hass,
        entry,
        "Combined",
        "combined",
        [c.entry.entry_id for c in coordinators],
    )


def _make_recently_recovered_sensor(hass, entry, coordinators):
    return CombinedRecentlyRecoveredSensor(
        hass,
        entry,
        "Combined",
        "combined",
        [c.entry.entry_id for c in coordinators],
    )


class TestCombinedRecentlyOfflineSensor:
    """Tests for CombinedRecentlyOfflineSensor."""

    def test_native_value_none_when_no_recent_offline(
        self, mock_hass, combined_entry, coordinators
    ):
        """Returns 'None' when no devices went offline recently."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == "None"

    def test_native_value_within_window(self, mock_hass, combined_entry, coordinators):
        """Returns friendly name of device that went offline within window."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].recently_offline_at = (
            _NOW - timedelta(minutes=2)
        )
        mock_hass.states.async_set(
            "binary_sensor.a2", STATE_UNAVAILABLE, {"friendly_name": "Sensor A2"}
        )
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
        assert "Sensor A2" in value

    def test_native_value_outside_window_excluded(
        self, mock_hass, combined_entry, coordinators
    ):
        """Device that went offline beyond the window is excluded."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # Default recovery_window_minutes = 5; set offline 10 min ago
        coordinators[0]._device_states["binary_sensor.a2"].recently_offline_at = (
            _NOW - timedelta(minutes=10)
        )
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
        assert value == "None"

    def test_aggregates_across_groups(self, mock_hass, combined_entry, coordinators):
        """Devices from multiple groups all appear in native_value."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].recently_offline_at = (
            _NOW - timedelta(minutes=1)
        )
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        coordinators[1]._device_states["binary_sensor.b1"].recently_offline_at = (
            _NOW - timedelta(minutes=1)
        )
        mock_hass.states.async_set(
            "binary_sensor.a2", STATE_UNAVAILABLE, {"friendly_name": "Sensor A2"}
        )
        mock_hass.states.async_set(
            "binary_sensor.b1", STATE_UNAVAILABLE, {"friendly_name": "Sensor B1"}
        )
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes
        assert attrs["count"] == 2
        assert "binary_sensor.a2" in attrs["entities"]
        assert "binary_sensor.b1" in attrs["entities"]

    def test_suppressed_excluded(self, mock_hass, combined_entry, coordinators):
        """Suppressed devices not included even if recently_offline_at is set."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        d = coordinators[0]._device_states["binary_sensor.a2"]
        d.recently_offline_at = _NOW - timedelta(minutes=1)
        d.is_suppressed = True
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
        assert value == "None"

    def test_non_essential_excluded(self, mock_hass, combined_entry, coordinators):
        """Non-essential offline devices are excluded from combined recently offline."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        d = coordinators[0]._device_states["binary_sensor.a2"]
        d.recently_offline_at = _NOW - timedelta(minutes=1)
        d.is_non_essential = True
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
            attrs = sensor.extra_state_attributes
        assert value == "None"
        assert "binary_sensor.a2" not in attrs["entities"]

    def test_truncates_long_value(self, mock_hass, combined_entry, coordinators):
        """native_value truncated to MAX_STATE_LENGTH."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        for i in range(30):
            eid = f"binary_sensor.recent_{i:03d}"
            coordinators[0]._device_states[eid] = DeviceState(
                entity_id=eid,
                is_offline=True,
                recently_offline_at=_NOW - timedelta(minutes=1),
            )
            mock_hass.states.async_set(
                eid,
                STATE_UNAVAILABLE,
                {"friendly_name": f"Very Long Device Name Number {i:03d}"},
            )
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
        assert len(value) <= MAX_STATE_LENGTH
        assert value.endswith("...")

    def test_uses_per_group_window(self, mock_hass, combined_entry, coordinators):
        """Each group's own recovery_window_minutes is used for filtering."""
        from custom_components.entity_availability.const import CONF_RECOVERY_WINDOW

        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # Give coord_a a 5-min window and coord_b a 1-min window via entry data
        coordinators[0].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**coordinators[0].entry.data, CONF_RECOVERY_WINDOW: 5},
            entry_id="entry_a",
        )
        coordinators[1].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group B",
            data={**coordinators[1].entry.data, CONF_RECOVERY_WINDOW: 1},
            entry_id="entry_b",
        )
        # a2 went offline 3 min ago — within coord_a 5-min window
        coordinators[0]._device_states["binary_sensor.a2"].recently_offline_at = (
            _NOW - timedelta(minutes=3)
        )
        # b1 went offline 3 min ago — outside coord_b 1-min window
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        coordinators[1]._device_states["binary_sensor.b1"].recently_offline_at = (
            _NOW - timedelta(minutes=3)
        )
        mock_hass.states.async_set(
            "binary_sensor.a2", STATE_UNAVAILABLE, {"friendly_name": "Sensor A2"}
        )
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes
        assert attrs["count"] == 1
        assert "binary_sensor.a2" in attrs["entities"]
        assert "binary_sensor.b1" not in attrs["entities"]

    def test_unique_id(self, mock_hass, combined_entry, coordinators):
        mock_hass.data[DOMAIN] = {}
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        assert sensor.unique_id == "combined_1_combined_recently_offline"


# ---------------------------------------------------------------------------
# CombinedRecentlyRecoveredSensor
# ---------------------------------------------------------------------------


class TestCombinedRecentlyRecoveredSensor:
    """Tests for CombinedRecentlyRecoveredSensor."""

    def test_native_value_none_when_no_recent_recovery(
        self, mock_hass, combined_entry, coordinators
    ):
        """Returns 'None' when no devices recovered recently."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        sensor = _make_recently_recovered_sensor(
            mock_hass, combined_entry, coordinators
        )
        assert sensor.native_value == "None"

    def test_native_value_within_window(self, mock_hass, combined_entry, coordinators):
        """Returns friendly name of device that recovered within window."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].last_recovery = (
            _NOW - timedelta(minutes=2)
        )
        mock_hass.states.async_set(
            "binary_sensor.a1", STATE_ON, {"friendly_name": "Sensor A1"}
        )
        sensor = _make_recently_recovered_sensor(
            mock_hass, combined_entry, coordinators
        )
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
        assert "Sensor A1" in value

    def test_offline_devices_excluded(self, mock_hass, combined_entry, coordinators):
        """Devices still offline are not included even if last_recovery is set."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        d = coordinators[0]._device_states["binary_sensor.a2"]
        # a2 is_offline=True; set last_recovery anyway
        d.last_recovery = _NOW - timedelta(minutes=1)
        sensor = _make_recently_recovered_sensor(
            mock_hass, combined_entry, coordinators
        )
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
        assert value == "None"

    def test_aggregates_across_groups(self, mock_hass, combined_entry, coordinators):
        """Recovered devices from multiple groups all appear."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a1"].last_recovery = (
            _NOW - timedelta(minutes=1)
        )
        coordinators[1]._device_states["binary_sensor.b1"].last_recovery = (
            _NOW - timedelta(minutes=1)
        )
        mock_hass.states.async_set(
            "binary_sensor.a1", STATE_ON, {"friendly_name": "Sensor A1"}
        )
        mock_hass.states.async_set(
            "binary_sensor.b1", STATE_ON, {"friendly_name": "Sensor B1"}
        )
        sensor = _make_recently_recovered_sensor(
            mock_hass, combined_entry, coordinators
        )
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes
        assert attrs["count"] == 2
        assert "binary_sensor.a1" in attrs["entities"]
        assert "binary_sensor.b1" in attrs["entities"]

    def test_uses_per_group_window(self, mock_hass, combined_entry, coordinators):
        """Each group's own recovery_window_minutes is used."""
        from custom_components.entity_availability.const import CONF_RECOVERY_WINDOW

        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**coordinators[0].entry.data, CONF_RECOVERY_WINDOW: 5},
            entry_id="entry_a",
        )
        coordinators[1].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group B",
            data={**coordinators[1].entry.data, CONF_RECOVERY_WINDOW: 1},
            entry_id="entry_b",
        )
        # a1 recovered 3 min ago — within coord_a 5-min window
        coordinators[0]._device_states["binary_sensor.a1"].last_recovery = (
            _NOW - timedelta(minutes=3)
        )
        # b1 recovered 3 min ago — outside coord_b 1-min window
        coordinators[1]._device_states["binary_sensor.b1"].last_recovery = (
            _NOW - timedelta(minutes=3)
        )
        mock_hass.states.async_set(
            "binary_sensor.a1", STATE_ON, {"friendly_name": "Sensor A1"}
        )
        sensor = _make_recently_recovered_sensor(
            mock_hass, combined_entry, coordinators
        )
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes
        assert attrs["count"] == 1
        assert "binary_sensor.a1" in attrs["entities"]
        assert "binary_sensor.b1" not in attrs["entities"]

    def test_non_essential_excluded(self, mock_hass, combined_entry, coordinators):
        """Non-essential recovered devices are excluded from combined recently recovered."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        d = coordinators[0]._device_states["binary_sensor.a1"]
        d.last_recovery = _NOW - timedelta(minutes=2)
        d.is_non_essential = True
        sensor = _make_recently_recovered_sensor(
            mock_hass, combined_entry, coordinators
        )
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
            attrs = sensor.extra_state_attributes
        assert value == "None"
        assert "binary_sensor.a1" not in attrs["entities"]

    def test_unique_id(self, mock_hass, combined_entry, coordinators):
        mock_hass.data[DOMAIN] = {}
        sensor = _make_recently_recovered_sensor(
            mock_hass, combined_entry, coordinators
        )
        assert sensor.unique_id == "combined_1_combined_recently_recovered"


# ---------------------------------------------------------------------------
# CombinedSensorBase — coordinator callback fires async_write_ha_state (line 108)
# ---------------------------------------------------------------------------


class TestCombinedSensorBaseCallbackFires:
    """Test that the coordinator update callback invokes async_write_ha_state."""

    async def test_coordinator_callback_calls_write_ha_state(
        self, mock_hass, combined_entry, coordinators
    ):
        """The _on_coordinator_update callback invokes async_write_ha_state."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }

        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

        write_state_calls = []
        sensor.async_write_ha_state = lambda: write_state_calls.append(True)

        captured_callbacks = []

        def fake_add_listener(callback):
            captured_callbacks.append(callback)
            return lambda: None

        for coord in coordinators:
            coord.async_add_listener = fake_add_listener

        await sensor.async_added_to_hass()

        assert len(captured_callbacks) >= 1
        captured_callbacks[0]()

        assert len(write_state_calls) == 1


# ---------------------------------------------------------------------------
# group_slug sanitization — forward slash and special chars (GH issue)
# ---------------------------------------------------------------------------


async def test_combined_sensor_setup_entry_slug_sanitizes_slash_in_group_name(
    mock_hass: HomeAssistant, group_entry_a, group_entry_b
) -> None:
    """Combined group names with slashes produce valid entity IDs (no slash in slug)."""
    combined_entry = _make_combined_entry(
        "slash_combined_entry",
        "Motion/Presence Combined",
        ["entry_a", "entry_b"],
    )
    coord_a = MagicMock(spec=EntityAvailabilityCoordinator)
    coord_a.entry = group_entry_a
    coord_b = MagicMock(spec=EntityAvailabilityCoordinator)
    coord_b.entry = group_entry_b
    mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_b": coord_b}

    group_entry_a.add_to_hass(mock_hass)
    group_entry_b.add_to_hass(mock_hass)
    combined_entry.add_to_hass(mock_hass)

    added = []

    def _fake_add(entities):
        added.extend(entities)

    await async_setup_entry(mock_hass, combined_entry, _fake_add)

    for entity in added:
        assert "/" not in entity.entity_id, (
            f"entity_id '{entity.entity_id}' contains forward slash"
        )


async def test_combined_sensor_slug_fallback(
    mock_hass: HomeAssistant, group_entry_a, group_entry_b
) -> None:
    """All-special-char group name falls back to entry_id[:8] for the slug."""
    combined_entry = _make_combined_entry(
        "abcdef1234567890",
        "!!!",
        ["entry_a", "entry_b"],
    )
    coord_a = MagicMock(spec=EntityAvailabilityCoordinator)
    coord_a.entry = group_entry_a
    coord_b = MagicMock(spec=EntityAvailabilityCoordinator)
    coord_b.entry = group_entry_b
    mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_b": coord_b}

    group_entry_a.add_to_hass(mock_hass)
    group_entry_b.add_to_hass(mock_hass)
    combined_entry.add_to_hass(mock_hass)

    added = []

    def _fake_add(entities):
        added.extend(entities)

    await async_setup_entry(mock_hass, combined_entry, _fake_add)

    assert len(added) > 0
    for entity in added:
        assert "abcdef12" in entity.entity_id


# ---------------------------------------------------------------------------
# CombinedOfflineEntitiesSensor — use_device_names feature
# ---------------------------------------------------------------------------


class TestCombinedOfflineEntitiesSensorWithDeviceNames:
    """Tests for CombinedOfflineEntitiesSensor use_device_names behaviour."""

    def _sensor(self, hass, entry, coordinators):
        return CombinedOfflineEntitiesSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_uses_device_name_from_first_active_coordinator(
        self, mock_hass, combined_entry, coordinators
    ):
        """When use_device_names=True, device name from registry is used."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # Set use_device_names=True on the first coordinator's entry
        coordinators[0].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**coordinators[0].entry.data, CONF_USE_DEVICE_NAMES: True},
            entry_id="entry_a",
        )

        ent_reg_mock = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "dev_abc"
        ent_reg_mock.async_get.return_value = ent_entry

        dev_reg_mock = MagicMock()
        device = MagicMock()
        device.name_by_user = None
        device.name = "My Smart Sensor"
        dev_reg_mock.async_get.return_value = device

        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg_mock,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg_mock,
            ),
        ):
            sensor = self._sensor(mock_hass, combined_entry, coordinators)
            value = sensor.native_value

        assert "My Smart Sensor" in value

    def test_falls_back_when_use_device_names_false(
        self, mock_hass, combined_entry, coordinators
    ):
        """When use_device_names=False, friendly_name from state is used (regression)."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**coordinators[0].entry.data, CONF_USE_DEVICE_NAMES: False},
            entry_id="entry_a",
        )
        mock_hass.states.async_set(
            "binary_sensor.a2", "unavailable", {"friendly_name": "Fallback Name"}
        )
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        assert "Fallback Name" in sensor.native_value

    def test_handles_empty_coordinators_gracefully(
        self, mock_hass, combined_entry, coordinators
    ):
        """No crash when _active_coordinators() returns empty list."""
        # No entries loaded — all coordinators inactive
        mock_hass.data[DOMAIN] = {}
        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        # native_value should not raise; offline list will be empty
        assert sensor.native_value == "None"


# ---------------------------------------------------------------------------
# CombinedRecentlyOfflineSensor — use_device_names feature
# ---------------------------------------------------------------------------


class TestCombinedRecentlyOfflineSensorWithDeviceNames:
    """Tests for CombinedRecentlyOfflineSensor use_device_names behaviour."""

    def test_uses_device_name_when_flag_set(
        self, mock_hass, combined_entry, coordinators
    ):
        """When use_device_names=True, device registry name appears in native_value."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**coordinators[0].entry.data, CONF_USE_DEVICE_NAMES: True},
            entry_id="entry_a",
        )
        coordinators[0]._device_states["binary_sensor.a2"].recently_offline_at = (
            _NOW - timedelta(minutes=1)
        )

        ent_reg_mock = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "dev_xyz"
        ent_reg_mock.async_get.return_value = ent_entry

        dev_reg_mock = MagicMock()
        device = MagicMock()
        device.name_by_user = "Living Room Sensor"
        device.name = "sensor"
        dev_reg_mock.async_get.return_value = device

        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)

        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg_mock,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg_mock,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            value = sensor.native_value

        assert "Living Room Sensor" in value

    def test_falls_back_when_no_coordinators(
        self, mock_hass, combined_entry, coordinators
    ):
        """No crash and returns 'None' when _active_coordinators() is empty."""
        mock_hass.data[DOMAIN] = {}
        sensor = _make_recently_offline_sensor(mock_hass, combined_entry, coordinators)
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
        assert value == "None"


# ---------------------------------------------------------------------------
# Branch coverage: _friendly_name with use_device_names=True
# line 93->98: entity has no device_id → fallback to friendly_name
# line 96->98: device found but has no name → fallback to friendly_name
# ---------------------------------------------------------------------------


class TestFriendlyNameBranches:
    """Branch coverage for _friendly_name fallback paths."""

    def _make_offline_sensor(self, hass, entry, coordinators):
        from custom_components.entity_availability.combined_sensor import (
            CombinedOfflineEntitiesSensor,
        )

        return CombinedOfflineEntitiesSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_use_device_names_entity_has_no_device_id(
        self, mock_hass, combined_entry, coordinators
    ):
        """use_device_names=True but entity has no device_id — falls back to friendly_name.

        Covers: line 93->98 (entry.device_id is None → skip device lookup).
        """
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**coordinators[0].entry.data, CONF_USE_DEVICE_NAMES: True},
            entry_id="entry_a",
        )
        mock_hass.states.async_set(
            "binary_sensor.a2",
            "unavailable",
            {"friendly_name": "Friendly A2"},
        )

        ent_reg_mock = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = None  # no device_id → branch 93->98
        ent_reg_mock.async_get.return_value = ent_entry

        with patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=ent_reg_mock,
        ):
            sensor = self._make_offline_sensor(mock_hass, combined_entry, coordinators)
            value = sensor.native_value

        assert "Friendly A2" in value

    def test_use_device_names_device_has_no_name(
        self, mock_hass, combined_entry, coordinators
    ):
        """use_device_names=True, entity has device_id but device has no name — fallback.

        Covers: line 96->98 (device found but name_by_user and name both falsy).
        """
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**coordinators[0].entry.data, CONF_USE_DEVICE_NAMES: True},
            entry_id="entry_a",
        )
        mock_hass.states.async_set(
            "binary_sensor.a2",
            "unavailable",
            {"friendly_name": "Friendly A2"},
        )

        ent_reg_mock = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "dev_nameless"
        ent_reg_mock.async_get.return_value = ent_entry

        dev_reg_mock = MagicMock()
        device = MagicMock()
        device.name_by_user = None
        device.name = None  # no name → branch 96->98
        dev_reg_mock.async_get.return_value = device

        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg_mock,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg_mock,
            ),
        ):
            sensor = self._make_offline_sensor(mock_hass, combined_entry, coordinators)
            value = sensor.native_value

        assert "Friendly A2" in value


# ---------------------------------------------------------------------------
# CombinedAffectedAreas sensors
# ---------------------------------------------------------------------------


class TestCombinedAffectedAreasSensors:
    """Tests for the 4 combined affected-areas sensors."""

    def _count_sensor(self, hass, entry, coordinators):
        return CombinedAffectedAreasCountSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def _areas_sensor(self, hass, entry, coordinators):
        return CombinedAffectedAreasSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def _recently_offline_sensor(self, hass, entry, coordinators):
        return CombinedAffectedAreasRecentlyOfflineSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def _recently_recovered_sensor(self, hass, entry, coordinators):
        return CombinedAffectedAreasRecentlyRecoveredSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    # ------------------------------------------------------------------
    # CombinedAffectedAreasCountSensor
    # ------------------------------------------------------------------

    def test_count_same_area_deduped(self, mock_hass, combined_entry, coordinators):
        """Two coordinators, both have offline entities in the same area → count=1."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        with patch(
            "custom_components.entity_availability.combined_sensor.resolve_area_name",
            return_value="Kitchen",
        ):
            sensor = self._count_sensor(mock_hass, combined_entry, coordinators)
            assert sensor.native_value == 1

    def test_count_different_areas(self, mock_hass, combined_entry, coordinators):
        """Two coordinators, offline entities in different areas → count=2."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True

        area_map = {
            "binary_sensor.a2": "Kitchen",
            "binary_sensor.b1": "Garage",
        }

        def _area_side_effect(hass, entity_id):
            return area_map.get(entity_id)

        with patch(
            "custom_components.entity_availability.combined_sensor.resolve_area_name",
            side_effect=_area_side_effect,
        ):
            sensor = self._count_sensor(mock_hass, combined_entry, coordinators)
            assert sensor.native_value == 2

    def test_count_no_active_coordinators(
        self, mock_hass, combined_entry, coordinators
    ):
        """No active coordinators → count=0."""
        mock_hass.data[DOMAIN] = {}
        with patch(
            "custom_components.entity_availability.combined_sensor.resolve_area_name",
            return_value="Kitchen",
        ):
            sensor = self._count_sensor(mock_hass, combined_entry, coordinators)
            assert sensor.native_value == 0

    # ------------------------------------------------------------------
    # CombinedAffectedAreasSensor
    # ------------------------------------------------------------------

    def test_areas_none_when_no_offline(self, mock_hass, combined_entry, coordinators):
        """All online → 'None'."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False
        with patch(
            "custom_components.entity_availability.combined_sensor.resolve_area_name",
            return_value="Kitchen",
        ):
            sensor = self._areas_sensor(mock_hass, combined_entry, coordinators)
            assert sensor.native_value == "None"

    def test_areas_union_sorted(self, mock_hass, combined_entry, coordinators):
        """Union of areas from both coords, sorted."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True

        area_map = {
            "binary_sensor.a2": "Kitchen",
            "binary_sensor.b1": "Garage",
        }

        def _area_side_effect(hass, entity_id):
            return area_map.get(entity_id)

        with patch(
            "custom_components.entity_availability.combined_sensor.resolve_area_name",
            side_effect=_area_side_effect,
        ):
            sensor = self._areas_sensor(mock_hass, combined_entry, coordinators)
            assert sensor.native_value == "Garage, Kitchen"

    # ------------------------------------------------------------------
    # CombinedAffectedAreasRecentlyOfflineSensor
    # ------------------------------------------------------------------

    def test_recently_offline_per_coordinator_window(
        self, mock_hass, combined_entry, coordinators
    ):
        """Per-coordinator window respected — one inside, one outside."""
        from datetime import timedelta

        from custom_components.entity_availability.const import CONF_RECOVERY_WINDOW

        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # coord_a has 5-min window, coord_b has 1-min window
        coordinators[0].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**coordinators[0].entry.data, CONF_RECOVERY_WINDOW: 5},
            entry_id="entry_a",
        )
        coordinators[1].entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group B",
            data={**coordinators[1].entry.data, CONF_RECOVERY_WINDOW: 1},
            entry_id="entry_b",
        )
        # a2 went offline 3 min ago (within coord_a 5-min window)
        coordinators[0]._device_states["binary_sensor.a2"].recently_offline_at = (
            _NOW - timedelta(minutes=3)
        )
        # b1 went offline 3 min ago (outside coord_b 1-min window)
        coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
        coordinators[1]._device_states["binary_sensor.b1"].recently_offline_at = (
            _NOW - timedelta(minutes=3)
        )

        area_map = {
            "binary_sensor.a2": "Kitchen",
            "binary_sensor.b1": "Garage",
        }

        def _area_side_effect(hass, entity_id):
            return area_map.get(entity_id)

        with (
            patch(
                "custom_components.entity_availability.combined_sensor.resolve_area_name",
                side_effect=_area_side_effect,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            sensor = self._recently_offline_sensor(
                mock_hass, combined_entry, coordinators
            )
            value = sensor.native_value
        # Kitchen (a2) in window; Garage (b1) outside window
        assert value == "Kitchen"

    # ------------------------------------------------------------------
    # CombinedAffectedAreasRecentlyRecoveredSensor
    # ------------------------------------------------------------------

    def test_recently_recovered_one_offline_area_absent(
        self, mock_hass, combined_entry, coordinators
    ):
        """Entity still offline in coord B → area absent."""
        from datetime import timedelta

        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # b1 is online, but a2 in same area is offline
        coordinators[0]._device_states["binary_sensor.a2"].last_recovery = (
            _NOW - timedelta(minutes=1)
        )

        with (
            patch(
                "custom_components.entity_availability.combined_sensor.resolve_area_name",
                return_value="Kitchen",
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            sensor = self._recently_recovered_sensor(
                mock_hass, combined_entry, coordinators
            )
            # a2 is offline → Kitchen not fully recovered
            value = sensor.native_value
        assert value == "None"

    def test_recently_recovered_all_online_with_recent_recovery(
        self, mock_hass, combined_entry, coordinators
    ):
        """All online across both coords + recent recovery → area present."""
        from datetime import timedelta

        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # Make a2 online too
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False
        coordinators[0]._device_states["binary_sensor.a2"].last_recovery = (
            _NOW - timedelta(minutes=1)
        )

        with (
            patch(
                "custom_components.entity_availability.combined_sensor.resolve_area_name",
                return_value="Kitchen",
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            sensor = self._recently_recovered_sensor(
                mock_hass, combined_entry, coordinators
            )
            value = sensor.native_value
        assert value == "Kitchen"

    def test_areas_unassigned_entities_in_attrs(
        self, mock_hass, combined_entry, coordinators
    ):
        """Offline entity with no area shows up in unassigned_entities attr."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        with patch(
            "custom_components.entity_availability.combined_sensor.resolve_area_name",
            return_value=None,
        ):
            sensor = self._areas_sensor(mock_hass, combined_entry, coordinators)
            sensor.native_value  # populate cache
            attrs = sensor.extra_state_attributes
        assert "binary_sensor.a2" in attrs["unassigned_entities"]
        assert attrs["count"] == 1  # (No Area) sentinel appears in areas list

    def test_recently_offline_none_when_no_match(
        self, mock_hass, combined_entry, coordinators
    ):
        """No entities with recently_offline_at → 'None' and empty attrs."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        with (
            patch(
                "custom_components.entity_availability.combined_sensor.resolve_area_name",
                return_value="Kitchen",
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            sensor = self._recently_offline_sensor(
                mock_hass, combined_entry, coordinators
            )
            value = sensor.native_value
            attrs = sensor.extra_state_attributes
        assert value == "None"
        assert attrs["count"] == 0

    def test_recently_offline_extra_attrs(
        self, mock_hass, combined_entry, coordinators
    ):
        """extra_state_attributes returns areas and count for recently offline."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].recently_offline_at = (
            _NOW - timedelta(minutes=1)
        )
        with (
            patch(
                "custom_components.entity_availability.combined_sensor.resolve_area_name",
                return_value="Kitchen",
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            sensor = self._recently_offline_sensor(
                mock_hass, combined_entry, coordinators
            )
            attrs = sensor.extra_state_attributes
        assert attrs["count"] == 1
        assert "Kitchen" in attrs["areas"]

    def test_recently_recovered_no_area_uses_sentinel(
        self, mock_hass, combined_entry, coordinators
    ):
        """Entities with no area grouped under (No Area) sentinel; all online + recent recovery → sentinel qualifies."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False
        coordinators[0]._device_states["binary_sensor.a2"].last_recovery = (
            _NOW - timedelta(minutes=1)
        )
        # All non-suppressed entities in (No Area) bucket must be online
        # a1 is already online, a2 now online with recovery, b1 online
        # → (No Area) all online + recent recovery → qualifies
        with (
            patch(
                "custom_components.entity_availability.combined_sensor.resolve_area_name",
                return_value=None,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            sensor = self._recently_recovered_sensor(
                mock_hass, combined_entry, coordinators
            )
            value = sensor.native_value
        assert value == "(No Area)"

    def test_recently_recovered_suppressed_entity_skipped(
        self, mock_hass, combined_entry, coordinators
    ):
        """Suppressed entities are not included in area_pairs for recently recovered."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # Suppress a2 (offline) — should not block area recovery for other entities
        coordinators[0]._device_states["binary_sensor.a2"].is_suppressed = True
        # a1 is online with recent recovery
        coordinators[0]._device_states["binary_sensor.a1"].last_recovery = (
            _NOW - timedelta(minutes=1)
        )

        area_map = {
            "binary_sensor.a1": "Kitchen",
            "binary_sensor.a2": "Kitchen",  # suppressed → not included
            "binary_sensor.b1": None,
        }

        def _area_side_effect(hass, entity_id):
            return area_map.get(entity_id)

        with (
            patch(
                "custom_components.entity_availability.combined_sensor.resolve_area_name",
                side_effect=_area_side_effect,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            sensor = self._recently_recovered_sensor(
                mock_hass, combined_entry, coordinators
            )
            value = sensor.native_value
        assert value == "Kitchen"

    def test_recently_recovered_extra_attrs(
        self, mock_hass, combined_entry, coordinators
    ):
        """extra_state_attributes returns areas and count for recently recovered."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._device_states["binary_sensor.a2"].is_offline = False
        coordinators[0]._device_states["binary_sensor.a2"].last_recovery = (
            _NOW - timedelta(minutes=1)
        )
        with (
            patch(
                "custom_components.entity_availability.combined_sensor.resolve_area_name",
                return_value="Kitchen",
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            sensor = self._recently_recovered_sensor(
                mock_hass, combined_entry, coordinators
            )
            attrs = sensor.extra_state_attributes
        assert attrs["count"] == 1
        assert "Kitchen" in attrs["areas"]


# ---------------------------------------------------------------------------
# Non-essential level in combined sensors
# ---------------------------------------------------------------------------


class TestCombinedNonEssential:
    """Combined sensors exclude child non-essential entities from KPIs."""

    def _make_offline_count(self, hass, combined_entry, coordinators):
        return CombinedOfflineCountSensor(
            hass,
            combined_entry,
            "Test Combined",
            "test_combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_combined_excludes_child_non_essential_from_offline_count(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """CombinedOfflineCountSensor doesn't count non-essential offline entities."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        # Mark the pre-existing offline entity (a2) as non-essential too
        coordinator_a.device_states["binary_sensor.a2"].is_non_essential = True
        coordinator_a.device_states["binary_sensor.a1"].is_offline = True
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True
        sensor = self._make_offline_count(mock_hass, combined_entry, coordinators)
        assert sensor.native_value == 0

    def test_combined_offline_count_attrs_excludes_non_essential(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """CombinedOfflineCountSensor attrs don't include non-essential entity."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a2"].is_non_essential = True
        coordinator_a.device_states["binary_sensor.a1"].is_offline = True
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True
        sensor = self._make_offline_count(mock_hass, combined_entry, coordinators)
        assert "binary_sensor.a1" not in sensor.extra_state_attributes["entities"]
        assert "binary_sensor.a2" not in sensor.extra_state_attributes["entities"]

    def test_combined_group_sensor_non_essential_in_attrs(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """CombinedGroupSensor extra_state_attributes includes non_essential counts."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True
        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Test Combined",
            "test_combined",
            [c.entry.entry_id for c in coordinators],
        )
        attrs = sensor.extra_state_attributes
        assert attrs["non_essential"] >= 1
        assert "binary_sensor.a1" in attrs["non_essential_entities"]

    def test_per_group_breakdown_non_essential_count(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """Per-group breakdown in CombinedGroupSensor tracks non_essential count (list removed to reduce payload)."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True
        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Test Combined",
            "test_combined",
            [c.entry.entry_id for c in coordinators],
        )
        attrs = sensor.extra_state_attributes
        groups = attrs["groups"]
        entry_a_id = coordinator_a.entry.entry_id
        assert "non_essential_entities" not in groups[entry_a_id]
        assert groups[entry_a_id]["non_essential"] >= 1

    def test_per_group_breakdown_ne_online_offline_stale_low_battery(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """Per-group dict includes NE online/offline/stale/low_battery counts."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        # a1: NE, online, stale, low-battery
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True
        coordinator_a.device_states["binary_sensor.a1"].is_stale = True
        coordinator_a.device_states["binary_sensor.a1"].is_low_battery = True
        # a2: NE, offline (pre-existing offline=True in fixture)
        coordinator_a.device_states["binary_sensor.a2"].is_non_essential = True

        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Test Combined",
            "test_combined",
            [c.entry.entry_id for c in coordinators],
        )
        attrs = sensor.extra_state_attributes
        g = attrs["groups"][coordinator_a.entry.entry_id]

        assert g["non_essential_online"] == 1  # a1 online (not offline)
        assert g["non_essential_offline"] == 1  # a2 offline
        assert g["non_essential_stale"] == 1  # a1 stale
        assert g["non_essential_low_battery"] == 1  # a1 low-battery (not offline)
        # fixture entry has no battery/staleness threshold → both disabled
        assert g["battery_enabled"] == (
            coordinator_a.entry.data.get(CONF_BATTERY_THRESHOLD, 0) > 0
        )
        assert g["staleness_enabled"] == (
            coordinator_a.entry.data.get(CONF_STALENESS_THRESHOLD, 0) > 0
        )

    def test_per_group_ne_low_battery_counts_offline_entities(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """NE low_battery count includes offline entities — matches sensor.py behaviour."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        # a2: NE, offline AND low-battery — must still be counted
        coordinator_a.device_states["binary_sensor.a2"].is_non_essential = True
        coordinator_a.device_states["binary_sensor.a2"].is_low_battery = True

        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Test Combined",
            "test_combined",
            [c.entry.entry_id for c in coordinators],
        )
        g = sensor.extra_state_attributes["groups"][coordinator_a.entry.entry_id]
        assert g["non_essential_low_battery"] == 1

    def test_per_group_total_excludes_non_essential(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """Per-group total must exclude NE entities — Total column must match Online+Offline scope."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        # a1: NE — should not count toward total
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True

        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Test Combined",
            "test_combined",
            [c.entry.entry_id for c in coordinators],
        )
        g = sensor.extra_state_attributes["groups"][coordinator_a.entry.entry_id]
        # group A has a1 (NE) + a2 (essential, offline) → total = 1
        assert g["total"] == 1
        assert g["non_essential"] == 1

    def test_per_group_suppressed_ne_included_in_ne_count(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """non_essential counts ALL NE (matches sensor.py); non_essential_suppressed tracks the suppressed subset."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        # a1: NE, online, unsuppressed
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True
        # a2: NE, suppressed
        coordinator_a.device_states["binary_sensor.a2"].is_non_essential = True
        coordinator_a.device_states["binary_sensor.a2"].is_suppressed = True

        sensor = CombinedGroupSensor(
            mock_hass,
            combined_entry,
            "Test Combined",
            "test_combined",
            [c.entry.entry_id for c in coordinators],
        )
        g = sensor.extra_state_attributes["groups"][coordinator_a.entry.entry_id]
        # Both NE entities count → non_essential=2, non_essential_suppressed=1
        assert g["non_essential"] == 2
        assert g["non_essential_suppressed"] == 1
        # Only unsuppressed NE appears in online/offline counts
        assert g["non_essential_online"] == 1
        assert g["non_essential_offline"] == 0
        # total = essential_count (g_total) + non_essential = all monitored
        assert g["total"] + g["non_essential"] == len(coordinator_a.monitored_entities)


# ---------------------------------------------------------------------------
# Signal rollup tests for CombinedGroupSensor
# ---------------------------------------------------------------------------


class TestCombinedSignalRollup:
    """Tests for signal_enabled flag and poor_signal_count deduplication in combined summary."""

    def _sensor(self, hass, entry, coordinators):
        return CombinedGroupSensor(
            hass,
            entry,
            "Combined",
            "combined",
            [c.entry.entry_id for c in coordinators],
        )

    def test_signal_enabled_true_when_any_source_group_has_signal(
        self, mock_hass, combined_entry, coordinators
    ):
        """signal_enabled=True in combined summary when at least one source group has signal enabled."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        # Enable signal on coordinator_a only
        coordinators[0]._signal_enabled = True
        coordinators[1]._signal_enabled = False

        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert attrs["signal_enabled"] is True

    def test_signal_enabled_false_when_no_source_group_has_signal(
        self, mock_hass, combined_entry, coordinators
    ):
        """signal_enabled=False when all source groups have signal disabled."""
        mock_hass.data[DOMAIN] = {
            "entry_a": coordinators[0],
            "entry_b": coordinators[1],
        }
        coordinators[0]._signal_enabled = False
        coordinators[1]._signal_enabled = False

        sensor = self._sensor(mock_hass, combined_entry, coordinators)
        attrs = sensor.extra_state_attributes
        assert attrs["signal_enabled"] is False
        assert attrs["poor_signal"] == 0

    def test_poor_signal_count_deduplicated_for_shared_entity(self, mock_hass):
        """poor_signal_count is 1 when the same poor-signal entity appears in two source groups."""
        entry_a = _make_group_entry("entry_a", "Group A", ["binary_sensor.shared"])
        entry_b = _make_group_entry("entry_b", "Group B", ["binary_sensor.shared"])
        combined = _make_combined_entry("combined_sig", "Sig", ["entry_a", "entry_b"])

        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._signal_enabled = True
            coord_a._device_states = {
                "binary_sensor.shared": DeviceState(
                    entity_id="binary_sensor.shared", signal_quality="poor"
                ),
            }
            coord_b = EntityAvailabilityCoordinator(mock_hass, entry_b)
            coord_b._signal_enabled = True
            coord_b._device_states = {
                "binary_sensor.shared": DeviceState(
                    entity_id="binary_sensor.shared", signal_quality="poor"
                ),
            }

        mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_b": coord_b}
        sensor = CombinedGroupSensor(
            mock_hass, combined, "Sig", "sig", ["entry_a", "entry_b"]
        )
        attrs = sensor.extra_state_attributes
        assert attrs["signal_enabled"] is True
        assert attrs["poor_signal"] == 1, "shared entity must count once, not twice"

    def test_poor_signal_mixed_enabled_groups(self, mock_hass):
        """Combined signal_enabled=True; count reflects only entities with poor signal from enabled group."""
        entry_a = _make_group_entry("entry_a", "Group A", ["binary_sensor.a1"])
        entry_b = _make_group_entry("entry_b", "Group B", ["binary_sensor.b1"])
        combined = _make_combined_entry("combined_mix", "Mix", ["entry_a", "entry_b"])

        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._signal_enabled = True
            coord_a._device_states = {
                "binary_sensor.a1": DeviceState(
                    entity_id="binary_sensor.a1", signal_quality="poor"
                ),
            }
            coord_b = EntityAvailabilityCoordinator(mock_hass, entry_b)
            coord_b._signal_enabled = False
            coord_b._device_states = {
                "binary_sensor.b1": DeviceState(
                    entity_id="binary_sensor.b1", signal_quality="poor"
                ),
            }

        mock_hass.data[DOMAIN] = {"entry_a": coord_a, "entry_b": coord_b}
        sensor = CombinedGroupSensor(
            mock_hass, combined, "Mix", "mix", ["entry_a", "entry_b"]
        )
        attrs = sensor.extra_state_attributes
        assert attrs["signal_enabled"] is True
        # Both a1 and b1 have signal_quality="poor" in merged_states; count is 2
        # (the feature flag on coord_b doesn't filter merged_states — only signal_enabled
        # at the combined level gates the whole count to 0 vs non-zero)
        assert attrs["poor_signal"] == 2


# ---------------------------------------------------------------------------
# Per-group list attrs: stale_entities, poor_signal_entities, NE variants
# ---------------------------------------------------------------------------


class TestCombinedPerGroupListAttrs:
    """Per-group list attrs added for card suppress scoping."""

    def _sensor(self, hass, entry, coordinators):
        return CombinedGroupSensor(
            hass, entry, "C", "c", [c.entry.entry_id for c in coordinators]
        )

    def test_per_group_stale_entities_list(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """stale_entities per-group list contains stale essential unsuppressed entities."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a1"].is_stale = True

        attrs = self._sensor(
            mock_hass, combined_entry, coordinators
        ).extra_state_attributes
        g = attrs["groups"][coordinator_a.entry.entry_id]
        assert "binary_sensor.a1" in g["stale_entities"]
        assert "binary_sensor.a2" not in g["stale_entities"]

    def test_per_group_stale_entities_excludes_ne(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """stale_entities per-group list excludes non-essential entities."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a1"].is_stale = True
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True

        attrs = self._sensor(
            mock_hass, combined_entry, coordinators
        ).extra_state_attributes
        g = attrs["groups"][coordinator_a.entry.entry_id]
        assert "binary_sensor.a1" not in g["stale_entities"]

    def test_per_group_stale_entities_ne_list(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """stale_entities_non_essential contains stale unsuppressed NE entities."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a1"].is_stale = True
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True

        attrs = self._sensor(
            mock_hass, combined_entry, coordinators
        ).extra_state_attributes
        g = attrs["groups"][coordinator_a.entry.entry_id]
        assert "binary_sensor.a1" in g["stale_entities_non_essential"]

    def test_per_group_offline_entities_ne_list(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """offline_entities_non_essential contains offline unsuppressed NE entities."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a2"].is_non_essential = True
        # a2 is already offline in fixture

        attrs = self._sensor(
            mock_hass, combined_entry, coordinators
        ).extra_state_attributes
        g = attrs["groups"][coordinator_a.entry.entry_id]
        assert "binary_sensor.a2" in g["offline_entities_non_essential"]
        assert "binary_sensor.a2" not in g["offline_entities"]

    def test_per_group_offline_entities_ne_excludes_suppressed(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """offline_entities_non_essential excludes suppressed NE entities."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a2"].is_non_essential = True
        coordinator_a.device_states["binary_sensor.a2"].is_suppressed = True

        attrs = self._sensor(
            mock_hass, combined_entry, coordinators
        ).extra_state_attributes
        g = attrs["groups"][coordinator_a.entry.entry_id]
        assert "binary_sensor.a2" not in g["offline_entities_non_essential"]

    def test_per_group_total_reconciles_with_suppressed_ne(
        self, mock_hass, combined_entry, coordinator_a, coordinator_b, coordinators
    ):
        """g_total + g_non_essential == len(monitored_entities) even with suppressed NE."""
        mock_hass.data[DOMAIN] = {c.entry.entry_id: c for c in coordinators}
        coordinator_a.device_states["binary_sensor.a1"].is_non_essential = True
        coordinator_a.device_states["binary_sensor.a1"].is_suppressed = True

        attrs = self._sensor(
            mock_hass, combined_entry, coordinators
        ).extra_state_attributes
        g = attrs["groups"][coordinator_a.entry.entry_id]
        monitored = len(coordinator_a.monitored_entities)
        assert g["total"] + g["non_essential"] == monitored
        # Suppressed NE tracked separately
        assert g["non_essential_suppressed"] == 1
        assert g["non_essential"] == 1


class TestCombinedRecentlyCollapse:
    """Combined recently_* sensors must device-collapse across groups.

    Regression guard for the duplicate-display-name bug: a device (or the same
    shared entity) present in two source groups previously rendered twice.
    """

    def _collapse_entry(self, entry_id: str, name: str, entities: list[str]):
        return MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title=name,
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: name,
                CONF_ENTITIES: entities,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_COLLAPSE_DEVICES: True,
                CONF_USE_DEVICE_NAMES: True,
            },
            entry_id=entry_id,
        )

    def _coord(self, hass, entry, states):
        with patch.object(
            EntityAvailabilityCoordinator,
            "_async_save_storage",
            new_callable=AsyncMock,
        ):
            coord = EntityAvailabilityCoordinator(hass, entry)
        coord._device_states = states
        coord._entities = list(states)
        return coord

    def test_same_device_across_groups_one_row(self, mock_hass):
        """Two entities on the same device, one per group, collapse to one row."""
        entry_a = self._collapse_entry("c_entry_a", "Group A", ["binary_sensor.ca"])
        entry_b = self._collapse_entry("c_entry_b", "Group B", ["binary_sensor.cb"])
        off = _NOW - timedelta(minutes=1)
        coord_a = self._coord(
            mock_hass,
            entry_a,
            {
                "binary_sensor.ca": DeviceState(
                    entity_id="binary_sensor.ca",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        coord_b = self._coord(
            mock_hass,
            entry_b,
            {
                "binary_sensor.cb": DeviceState(
                    entity_id="binary_sensor.cb",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        mock_hass.data[DOMAIN] = {"c_entry_a": coord_a, "c_entry_b": coord_b}
        combined = _make_combined_entry(
            "c_combined", "Combined", ["c_entry_a", "c_entry_b"]
        )

        # Both entities resolve to the SAME device -> identical collapse_key.
        ent_reg = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "shared_dev"
        ent_reg.async_get.return_value = ent_entry
        dev_reg = MagicMock()
        device = MagicMock()
        device.name_by_user = None
        device.name = "Shared Device"
        dev_reg.async_get.return_value = device

        sensor = _make_recently_offline_sensor(mock_hass, combined, [coord_a, coord_b])
        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
            attrs = sensor.extra_state_attributes

        assert value == "Shared Device"
        assert attrs["count"] == 1

    def test_recovered_same_device_across_groups_one_row(self, mock_hass):
        """Recovered variant: same device in two groups collapses to one row."""
        entry_a = self._collapse_entry("r_entry_a", "Group A", ["binary_sensor.ra"])
        entry_b = self._collapse_entry("r_entry_b", "Group B", ["binary_sensor.rb"])
        rec = _NOW - timedelta(minutes=1)
        coord_a = self._coord(
            mock_hass,
            entry_a,
            {
                "binary_sensor.ra": DeviceState(
                    entity_id="binary_sensor.ra",
                    is_offline=False,
                    last_recovery=rec,
                )
            },
        )
        coord_b = self._coord(
            mock_hass,
            entry_b,
            {
                "binary_sensor.rb": DeviceState(
                    entity_id="binary_sensor.rb",
                    is_offline=False,
                    last_recovery=rec,
                )
            },
        )
        mock_hass.data[DOMAIN] = {"r_entry_a": coord_a, "r_entry_b": coord_b}
        combined = _make_combined_entry(
            "r_combined", "Combined", ["r_entry_a", "r_entry_b"]
        )

        ent_reg = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "shared_dev2"
        ent_reg.async_get.return_value = ent_entry
        dev_reg = MagicMock()
        device = MagicMock()
        device.name_by_user = None
        device.name = "Shared Device 2"
        dev_reg.async_get.return_value = device

        sensor = _make_recently_recovered_sensor(
            mock_hass, combined, [coord_a, coord_b]
        )
        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
            attrs = sensor.extra_state_attributes

        assert value == "Shared Device 2"
        assert attrs["count"] == 1

    def test_differing_recovery_window_per_group(self, mock_hass):
        """Per-coord window: device inside group A's window but outside group B's.

        The same device is offline 8 min ago in both groups. Group A window=10 (in),
        group B window=5 (out). It must appear exactly once, judged by group A.
        """
        entry_a = self._collapse_entry("w_entry_a", "Group A", ["binary_sensor.wa"])
        entry_a = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={**entry_a.data, CONF_RECOVERY_WINDOW: 10},
            entry_id="w_entry_a",
        )
        entry_b = self._collapse_entry("w_entry_b", "Group B", ["binary_sensor.wb"])
        entry_b = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group B",
            data={**entry_b.data, CONF_RECOVERY_WINDOW: 5},
            entry_id="w_entry_b",
        )
        off = _NOW - timedelta(minutes=8)
        coord_a = self._coord(
            mock_hass,
            entry_a,
            {
                "binary_sensor.wa": DeviceState(
                    entity_id="binary_sensor.wa",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        coord_b = self._coord(
            mock_hass,
            entry_b,
            {
                "binary_sensor.wb": DeviceState(
                    entity_id="binary_sensor.wb",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        mock_hass.data[DOMAIN] = {"w_entry_a": coord_a, "w_entry_b": coord_b}
        combined = _make_combined_entry(
            "w_combined", "Combined", ["w_entry_a", "w_entry_b"]
        )

        ent_reg = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "win_dev"
        ent_reg.async_get.return_value = ent_entry
        dev_reg = MagicMock()
        device = MagicMock()
        device.name_by_user = None
        device.name = "Window Device"
        dev_reg.async_get.return_value = device

        sensor = _make_recently_offline_sensor(mock_hass, combined, [coord_a, coord_b])
        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes

        # Group A (window 10) includes it; group B (window 5) excludes it.
        # Collapsed across groups -> exactly one row.
        assert attrs["count"] == 1

    def test_shared_entity_mixed_collapse_config_two_rows(self, mock_hass):
        """Same entity in two DIFFERENT-config groups -> two rows (matches severity).

        Group A: udn-on/collapse-on. Group B: udn-off/collapse-off. The differing
        use_device_names gives the entity two row_keys in the merged map
        (``shared`` and ``shared::m_entry_b``) with distinct representatives, so the
        recovery list yields two rows — the SAME grain the offline/severity path
        yields for this input. (The old behavior special-cased recovery to fold by
        raw entity_id to one row; that was the exact grain disagreement this change
        removes.) Because udn differs, the two rows resolve to different display
        strings (device name vs entity friendly_name), so they do NOT fold to
        ``{N}``; recovery renders both names for one physical entity. That is a
        property of the eid::coord "different config = separate interpretation"
        design shared with the offline list, not a recovery-specific behavior.
        """
        entry_a = self._collapse_entry("m_entry_a", "Group A", ["binary_sensor.shared"])
        entry_b = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group B",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: "Group B",
                CONF_ENTITIES: ["binary_sensor.shared"],
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_COLLAPSE_DEVICES: False,
                CONF_USE_DEVICE_NAMES: False,
            },
            entry_id="m_entry_b",
        )
        off = _NOW - timedelta(minutes=1)
        coord_a = self._coord(
            mock_hass,
            entry_a,
            {
                "binary_sensor.shared": DeviceState(
                    entity_id="binary_sensor.shared",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        coord_b = self._coord(
            mock_hass,
            entry_b,
            {
                "binary_sensor.shared": DeviceState(
                    entity_id="binary_sensor.shared",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        mock_hass.data[DOMAIN] = {"m_entry_a": coord_a, "m_entry_b": coord_b}
        combined = _make_combined_entry(
            "m_combined", "Combined", ["m_entry_a", "m_entry_b"]
        )

        ent_reg = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "mixed_dev"
        ent_reg.async_get.return_value = ent_entry
        dev_reg = MagicMock()
        device = MagicMock()
        device.name_by_user = None
        device.name = "Mixed Device"
        dev_reg.async_get.return_value = device

        sensor = _make_recently_offline_sensor(mock_hass, combined, [coord_a, coord_b])
        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes

        assert attrs["count"] == 1  # A30: counted by entity_id, like offline_count
        assert attrs["entities"] == ["binary_sensor.shared", "binary_sensor.shared"]

    def test_shared_entity_both_collapse_off_one_row(self, mock_hass):
        """Same entity in two collapse-OFF groups -> one row (no dup).

        No group collapses, so every token is the entity_id and the shared entity
        dedups via the token check itself (coord_b's entity_id token already in
        `seen`). Guards that the both-off combined case never regresses to two rows.
        """
        off_data = {
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            CONF_COLLAPSE_DEVICES: False,
            CONF_USE_DEVICE_NAMES: False,
        }
        entry_a = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group A",
            data={
                **off_data,
                CONF_GROUP_NAME: "Group A",
                CONF_ENTITIES: ["binary_sensor.shared"],
            },
            entry_id="o_entry_a",
        )
        entry_b = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Group B",
            data={
                **off_data,
                CONF_GROUP_NAME: "Group B",
                CONF_ENTITIES: ["binary_sensor.shared"],
            },
            entry_id="o_entry_b",
        )
        off = _NOW - timedelta(minutes=1)
        coord_a = self._coord(
            mock_hass,
            entry_a,
            {
                "binary_sensor.shared": DeviceState(
                    entity_id="binary_sensor.shared",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        coord_b = self._coord(
            mock_hass,
            entry_b,
            {
                "binary_sensor.shared": DeviceState(
                    entity_id="binary_sensor.shared",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        mock_hass.data[DOMAIN] = {"o_entry_a": coord_a, "o_entry_b": coord_b}
        combined = _make_combined_entry(
            "o_combined", "Combined", ["o_entry_a", "o_entry_b"]
        )

        sensor = _make_recently_offline_sensor(mock_hass, combined, [coord_a, coord_b])
        with patch(
            "custom_components.entity_availability.combined_sensor.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes

        assert attrs["count"] == 1
        assert attrs["entities"] == ["binary_sensor.shared"]

    def test_distinct_devices_across_groups_two_rows(self, mock_hass):
        """Collapse ON, but two DISTINCT physical devices (different device_id) in
        two groups -> the device_id token differentiates -> two rows."""
        entry_a = self._collapse_entry("d_entry_a", "Group A", ["binary_sensor.da"])
        entry_b = self._collapse_entry("d_entry_b", "Group B", ["binary_sensor.db"])
        off = _NOW - timedelta(minutes=1)
        coord_a = self._coord(
            mock_hass,
            entry_a,
            {
                "binary_sensor.da": DeviceState(
                    entity_id="binary_sensor.da",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        coord_b = self._coord(
            mock_hass,
            entry_b,
            {
                "binary_sensor.db": DeviceState(
                    entity_id="binary_sensor.db",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        mock_hass.data[DOMAIN] = {"d_entry_a": coord_a, "d_entry_b": coord_b}
        combined = _make_combined_entry(
            "d_combined", "Combined", ["d_entry_a", "d_entry_b"]
        )

        # Each entity resolves to a DIFFERENT device_id -> distinct tokens.
        def _entry_for(eid):
            e = MagicMock()
            e.device_id = "dev_a" if eid == "binary_sensor.da" else "dev_b"
            return e

        ent_reg = MagicMock()
        ent_reg.async_get.side_effect = _entry_for
        dev_reg = MagicMock()
        dev_reg.async_get.return_value = None  # name falls back to entity slug

        sensor = _make_recently_offline_sensor(mock_hass, combined, [coord_a, coord_b])
        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes

        assert attrs["count"] == 2

    def test_device_less_entities_fall_back_to_entity_id(self, mock_hass):
        """Collapse ON, but both entities have NO device_id -> token falls back to
        entity_id -> two distinct entities stay two rows (no spurious merge)."""
        entry_a = self._collapse_entry("nl_entry_a", "Group A", ["binary_sensor.nla"])
        entry_b = self._collapse_entry("nl_entry_b", "Group B", ["binary_sensor.nlb"])
        off = _NOW - timedelta(minutes=1)
        coord_a = self._coord(
            mock_hass,
            entry_a,
            {
                "binary_sensor.nla": DeviceState(
                    entity_id="binary_sensor.nla",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        coord_b = self._coord(
            mock_hass,
            entry_b,
            {
                "binary_sensor.nlb": DeviceState(
                    entity_id="binary_sensor.nlb",
                    is_offline=True,
                    recently_offline_at=off,
                )
            },
        )
        mock_hass.data[DOMAIN] = {"nl_entry_a": coord_a, "nl_entry_b": coord_b}
        combined = _make_combined_entry(
            "nl_combined", "Combined", ["nl_entry_a", "nl_entry_b"]
        )

        # No registry entry for either -> device_id None -> token = entity_id.
        ent_reg = MagicMock()
        ent_reg.async_get.return_value = None
        dev_reg = MagicMock()
        dev_reg.async_get.return_value = None

        sensor = _make_recently_offline_sensor(mock_hass, combined, [coord_a, coord_b])
        with (
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            attrs = sensor.extra_state_attributes

        assert attrs["count"] == 2

    def test_collapse_off_same_device_two_entities_stay_two_rows(self, mock_hass):
        """Two entities on ONE device in a collapse-OFF group stay two recovery rows
        (collapse_active is False, so recovery mirrors the group's own setting — same
        gate severity uses). Both resolve to the same device name (use_device_names is
        ON), so the identical display strings fold to "<name> {2}" at render — the
        name is shown once with a {2} marker, never doubled as "Name, Name", and the
        count stays 2.
        """
        # collapse_devices defaults False -> collapse_active is False for this entry.
        entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Smart Devices",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: "Smart Devices",
                CONF_ENTITIES: [
                    "binary_sensor.balcony_motion",
                    "sensor.balcony_luminance",
                ],
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_USE_DEVICE_NAMES: True,
            },
            entry_id="sd_entry",
        )
        rec = _NOW - timedelta(minutes=1)
        coord = self._coord(
            mock_hass,
            entry,
            {
                "binary_sensor.balcony_motion": DeviceState(
                    entity_id="binary_sensor.balcony_motion",
                    is_offline=False,
                    last_recovery=rec,
                ),
                "sensor.balcony_luminance": DeviceState(
                    entity_id="sensor.balcony_luminance",
                    is_offline=False,
                    last_recovery=rec,
                ),
            },
        )
        assert coord.collapse_active is False
        mock_hass.data[DOMAIN] = {"sd_entry": coord}
        combined = _make_combined_entry("sd_combined", "Combined", ["sd_entry"])

        # Both entities resolve to the SAME physical device.
        ent_reg = MagicMock()
        ent_entry = MagicMock()
        ent_entry.device_id = "balcony_dev"
        ent_reg.async_get.return_value = ent_entry
        dev_reg = MagicMock()
        device = MagicMock()
        device.name_by_user = None
        device.name = "Balcony Luminance Motion Sensor"
        dev_reg.async_get.return_value = device

        sensor = _make_recently_recovered_sensor(mock_hass, combined, [coord])
        with (
            patch(
                "custom_components.entity_availability.combined_sensor.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.er.async_get",
                return_value=ent_reg,
            ),
            patch(
                "custom_components.entity_availability.helpers.dr.async_get",
                return_value=dev_reg,
            ),
            patch(
                "custom_components.entity_availability.combined_sensor.datetime"
            ) as mock_dt,
        ):
            mock_dt.now.return_value = _NOW
            value = sensor.native_value
            attrs = sensor.extra_state_attributes

        # Two rows (collapse OFF), rendered once with a {2} marker — not doubled.
        assert attrs["count"] == 2
        assert value == "Balcony Luminance Motion Sensor {2}"


class TestApplyNeOverride:
    """Unit tests for _apply_ne_override helper."""

    def test_all_essential_overrides_ne_flag(self):
        from custom_components.entity_availability.combined_sensor import (
            _apply_ne_override,
        )
        from custom_components.entity_availability.const import (
            NE_OVERRIDE_ALL_ESSENTIAL,
        )
        from custom_components.entity_availability.models import DeviceState

        d = DeviceState(entity_id="sensor.x", is_non_essential=True)
        result = _apply_ne_override(d, NE_OVERRIDE_ALL_ESSENTIAL)
        assert result.is_non_essential is False
        assert result is not d

    def test_all_non_essential_overrides_essential_flag(self):
        from custom_components.entity_availability.combined_sensor import (
            _apply_ne_override,
        )
        from custom_components.entity_availability.const import (
            NE_OVERRIDE_ALL_NON_ESSENTIAL,
        )
        from custom_components.entity_availability.models import DeviceState

        d = DeviceState(entity_id="sensor.x", is_non_essential=False)
        result = _apply_ne_override(d, NE_OVERRIDE_ALL_NON_ESSENTIAL)
        assert result.is_non_essential is True
        assert result is not d

    def test_keep_returns_same_object(self):
        from custom_components.entity_availability.combined_sensor import (
            _apply_ne_override,
        )
        from custom_components.entity_availability.const import NE_OVERRIDE_KEEP
        from custom_components.entity_availability.models import DeviceState

        d = DeviceState(entity_id="sensor.x", is_non_essential=True)
        assert _apply_ne_override(d, NE_OVERRIDE_KEEP) is d

    def test_all_essential_no_op_when_already_essential(self):
        from custom_components.entity_availability.combined_sensor import (
            _apply_ne_override,
        )
        from custom_components.entity_availability.const import (
            NE_OVERRIDE_ALL_ESSENTIAL,
        )
        from custom_components.entity_availability.models import DeviceState

        d = DeviceState(entity_id="sensor.x", is_non_essential=False)
        assert _apply_ne_override(d, NE_OVERRIDE_ALL_ESSENTIAL) is d

    def test_all_non_essential_no_op_when_already_ne(self):
        from custom_components.entity_availability.combined_sensor import (
            _apply_ne_override,
        )
        from custom_components.entity_availability.const import (
            NE_OVERRIDE_ALL_NON_ESSENTIAL,
        )
        from custom_components.entity_availability.models import DeviceState

        d = DeviceState(entity_id="sensor.x", is_non_essential=True)
        assert _apply_ne_override(d, NE_OVERRIDE_ALL_NON_ESSENTIAL) is d

    def test_device_map_merges_when_effective_ne_same_across_groups(
        self, mock_hass, group_entry_a, group_entry_b, combined_entry
    ):
        """Shared entity with same effective NE value merges to one row (no spurious split)."""
        from unittest.mock import AsyncMock, patch

        from custom_components.entity_availability.combined_sensor import (
            CombinedGroupSensor,
        )
        from custom_components.entity_availability.const import (
            NE_OVERRIDE_ALL_ESSENTIAL,
            NE_OVERRIDE_KEEP,
        )
        from custom_components.entity_availability.coordinator import (
            EntityAvailabilityCoordinator,
        )
        from custom_components.entity_availability.models import DeviceState

        # entity shared_e appears in both group A (is_ne=True, ALL_ESSENTIAL → False)
        # and group B (is_ne=False, KEEP → False). Effective NE = False both ways.
        # Without the fix (mode in fingerprint), these would be two rows.
        entry_a = _make_group_entry("ea", "A", ["sensor.shared_e"])
        entry_b = _make_group_entry("eb", "B", ["sensor.shared_e"])
        combined = _make_combined_entry("ec", "C", ["ea", "eb"])

        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "sensor.shared_e": DeviceState(
                    entity_id="sensor.shared_e", is_non_essential=True
                )
            }
            coord_b = EntityAvailabilityCoordinator(mock_hass, entry_b)
            coord_b._device_states = {
                "sensor.shared_e": DeviceState(
                    entity_id="sensor.shared_e", is_non_essential=False
                )
            }

        ne_overrides = {"ea": NE_OVERRIDE_ALL_ESSENTIAL, "eb": NE_OVERRIDE_KEEP}
        sensor = CombinedGroupSensor(
            mock_hass,
            combined,
            "C",
            "c",
            ["ea", "eb"],
            ne_overrides,
        )
        sensor._coordinators = [coord_a, coord_b]

        merged, _, _ = sensor._device_map_cached([coord_a, coord_b])
        assert len(merged) == 1, (
            f"Expected 1 merged row, got {len(merged)}: {list(merged)}"
        )

    def test_relay_gate_honors_all_essential_override(self, mock_hass):
        """Single-fire gate must see the member's NE override, not the raw flag.

        REGRESSION (NE-override × relay, live-only before fix): the count/entities
        path builds its map via _device_map_of which applies _apply_ne_override, so
        an ALL_ESSENTIAL override promotes a natively-NE entity INTO the count. The
        firing-owner gate previously read coord.device_states RAW (is_non_essential
        True) → elected NO owner → owner_entry_ids empty → a real transition the
        count acknowledges relayed ZERO combined events. The gate must apply the
        same override so it elects the firing owner and count stays aligned.
        """
        from custom_components.entity_availability.const import (
            NE_OVERRIDE_ALL_ESSENTIAL,
        )
        from custom_components.entity_availability.coordinator import (
            EntityAvailabilityCoordinator,
        )
        from custom_components.entity_availability.models import DeviceState

        entry_a = _make_group_entry("ea", "A", ["sensor.ne_x"])
        combined = _make_combined_entry("ec", "C", ["ea"])
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            # Natively NE and offline — the exact divergence condition.
            coord_a._device_states = {
                "sensor.ne_x": DeviceState(
                    entity_id="sensor.ne_x", is_non_essential=True, is_offline=True
                )
            }
        mock_hass.data[DOMAIN] = {"ea": coord_a}
        sensor = CombinedGroupSensor(
            mock_hass, combined, "C", "c", ["ea"], {"ea": NE_OVERRIDE_ALL_ESSENTIAL}
        )

        count, entities, _, owner_entry_ids, _ = sensor._relay_fleet_snapshot(
            "sensor.ne_x", "offline"
        )
        # Override promotes ne_x to essential: count sees it AND the gate elects ea.
        assert count == 1, f"override-promoted entity must be counted, got {count}"
        assert entities == ["sensor.ne_x"]
        assert owner_entry_ids == ["ea"], (
            f"gate must elect the firing owner under ALL_ESSENTIAL, "
            f"got {owner_entry_ids} (empty = event dropped)"
        )

    def test_relay_gate_honors_all_non_essential_override(self, mock_hass):
        """Mirror: ALL_NON_ESSENTIAL demotes an essential entity OUT of the count;
        the gate must also drop its owner so no spurious count==0 event relays.
        """
        from custom_components.entity_availability.const import (
            NE_OVERRIDE_ALL_NON_ESSENTIAL,
        )
        from custom_components.entity_availability.coordinator import (
            EntityAvailabilityCoordinator,
        )
        from custom_components.entity_availability.models import DeviceState

        entry_a = _make_group_entry("ea", "A", ["sensor.ess_x"])
        combined = _make_combined_entry("ec", "C", ["ea"])
        with patch.object(
            EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
        ):
            coord_a = EntityAvailabilityCoordinator(mock_hass, entry_a)
            coord_a._device_states = {
                "sensor.ess_x": DeviceState(
                    entity_id="sensor.ess_x", is_non_essential=False, is_offline=True
                )
            }
        mock_hass.data[DOMAIN] = {"ea": coord_a}
        sensor = CombinedGroupSensor(
            mock_hass, combined, "C", "c", ["ea"], {"ea": NE_OVERRIDE_ALL_NON_ESSENTIAL}
        )

        count, entities, _, owner_entry_ids, _ = sensor._relay_fleet_snapshot(
            "sensor.ess_x", "offline"
        )
        # Override demotes ess_x to NE: count drops it AND the gate drops ea —
        # so the relay fires nothing (owner_entry_ids empty), no spurious event.
        assert count == 0, f"override-demoted entity must not be counted, got {count}"
        assert entities == []
        assert owner_entry_ids == [], (
            f"gate must NOT elect an owner for an override-demoted NE entity, "
            f"got {owner_entry_ids} (non-empty = spurious count==0 relay)"
        )


# --- A12: relay gate per shared-entity edge --------------------------------


async def _relay_pair(mock_hass, combined_entry, coordinators):
    h = TestCombinedGroupSensor()
    sensor = h._setup_relay_sensor(mock_hass, combined_entry, coordinators)
    await sensor.async_added_to_hass()
    # b1 shared by both members; nothing else offline.
    coordinators[0]._device_states["binary_sensor.b1"] = DeviceState(
        entity_id="binary_sensor.b1"
    )
    coordinators[0]._device_states["binary_sensor.a2"].is_offline = False
    off = async_capture_events(mock_hass, "entity_availability_offline")
    rec = async_capture_events(mock_hass, "entity_availability_recovered")

    def fire(event, entry_id):
        h._fire_group_event(mock_hass, event, entry_id, "binary_sensor.b1")

    def relayed(events):
        return [e for e in events if e.data["entry_id"] == combined_entry.entry_id]

    return sensor, fire, off, rec, relayed


async def test_relay_when_only_higher_id_owner_transitions(
    mock_hass, combined_entry, coordinators
) -> None:
    """A12: the lower-id member does not count the entity (suppressed there), so
    the combined row is the higher-id member's; its offline and recovery relay.
    MUTATION: restore the min-entry_id-only gate -> red (0, 0)."""
    _, fire, off, rec, relayed = await _relay_pair(
        mock_hass, combined_entry, coordinators
    )
    coordinators[0]._device_states["binary_sensor.b1"].is_suppressed = True
    b = coordinators[1]._device_states["binary_sensor.b1"]
    b.is_offline = True
    fire("entity_availability_offline", "entry_b")
    await mock_hass.async_block_till_done()
    b.is_offline = False
    fire("entity_availability_recovered", "entry_b")
    await mock_hass.async_block_till_done()
    assert (len(relayed(off)), len(relayed(rec))) == (1, 1)
    assert relayed(off)[0].data["offline_count"] == 1


async def test_relay_follows_merged_row_not_first_firing_owner(
    mock_hass, combined_entry, coordinators
) -> None:
    """R5: same config in both members merges to entry_a's state. entry_b firing
    first (shorter cooldown) does not move the combined count, so it is not
    relayed; entry_a's later offline is, with offline_count 1 (was: 0, then the
    real one dropped). MUTATION: drop the merged_bad checks -> red."""
    _, fire, off, rec, relayed = await _relay_pair(
        mock_hass, combined_entry, coordinators
    )
    a = coordinators[0]._device_states["binary_sensor.b1"]
    b = coordinators[1]._device_states["binary_sensor.b1"]
    b.is_offline = True
    fire("entity_availability_offline", "entry_b")
    await mock_hass.async_block_till_done()
    assert relayed(off) == []
    a.is_offline = True
    fire("entity_availability_offline", "entry_a")
    await mock_hass.async_block_till_done()
    assert [e.data["offline_count"] for e in relayed(off)] == [1]
    b.is_offline = False
    fire("entity_availability_recovered", "entry_b")
    await mock_hass.async_block_till_done()
    assert relayed(rec) == []  # merged row (entry_a) still offline
    a.is_offline = False
    fire("entity_availability_recovered", "entry_a")
    await mock_hass.async_block_till_done()
    assert [e.data["offline_count"] for e in relayed(rec)] == [0]
    # A duplicate recovery for an already-closed edge is not relayed again.
    fire("entity_availability_recovered", "entry_b")
    await mock_hass.async_block_till_done()
    assert len(relayed(rec)) == 1


async def test_relay_self_heals_edge_after_missed_recovery(
    mock_hass, combined_entry, coordinators
) -> None:
    """A recovery the combined group never saw leaves the edge open; the next real
    outage still relays because no other owner is bad."""
    sensor, fire, off, _rec, relayed = await _relay_pair(
        mock_hass, combined_entry, coordinators
    )
    sensor._relay_open.add(("binary_sensor.b1", "offline"))
    coordinators[0]._device_states["binary_sensor.b1"].is_offline = True
    fire("entity_availability_offline", "entry_a")
    await mock_hass.async_block_till_done()
    assert len(relayed(off)) == 1
    await sensor.async_will_remove_from_hass()
    assert not sensor._relay_open and not sensor._relay_seen


async def test_relay_drops_sibling_while_edge_open(
    mock_hass, combined_entry, coordinators
) -> None:
    """Edge open and another owner still bad: a sibling's rising is a duplicate."""
    _, fire, off, _rec, relayed = await _relay_pair(
        mock_hass, combined_entry, coordinators
    )
    coordinators[0]._device_states["binary_sensor.b1"].is_offline = True
    fire("entity_availability_offline", "entry_a")
    coordinators[1]._device_states["binary_sensor.b1"].is_offline = True
    fire("entity_availability_offline", "entry_b")
    await mock_hass.async_block_till_done()
    assert len(relayed(off)) == 1


async def test_relay_drops_event_from_ineligible_owner(
    mock_hass, combined_entry, coordinators
) -> None:
    """A member where the entity is suppressed (or non-essential) never relays:
    the combined counts exclude it, so its event would carry a stale count."""
    _, fire, off, _rec, relayed = await _relay_pair(
        mock_hass, combined_entry, coordinators
    )
    b = coordinators[1]._device_states["binary_sensor.b1"]
    b.is_offline = True
    b.is_suppressed = True
    fire("entity_availability_offline", "entry_b")
    await mock_hass.async_block_till_done()
    assert relayed(off) == []


async def test_relay_no_orphan_recovered_for_dropped_going_bad(
    mock_hass, combined_entry, coordinators
) -> None:
    """Review: a going-bad event dropped because the merged row is not bad must not let
    that owner's later recovery through as a `recovered` with no preceding `offline`.

    MUTATION: drop the `_relay_seen.add(key)` before the early return -> red.
    """
    _, fire, off, rec, relayed = await _relay_pair(
        mock_hass, combined_entry, coordinators
    )
    b = coordinators[1]._device_states["binary_sensor.b1"]
    b.is_offline = True  # merged row is entry_a's (online) state
    fire("entity_availability_offline", "entry_b")
    await mock_hass.async_block_till_done()
    b.is_offline = False
    fire("entity_availability_recovered", "entry_b")
    await mock_hass.async_block_till_done()
    assert relayed(off) == [] and relayed(rec) == []
