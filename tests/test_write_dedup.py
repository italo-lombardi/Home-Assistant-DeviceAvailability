"""Tests for write-dedup mixin and integration into sensor platforms."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.binary_sensor import AnyOfflineBinarySensor
from custom_components.entity_availability.combined_binary_sensor import (
    CombinedGroupAnyOfflineBinarySensor,
)
from custom_components.entity_availability.combined_sensor import (
    CombinedGroupSensor,
    CombinedLowBatteryCountSensor,
    CombinedLowBatterySensor,
    CombinedOfflineEntitiesSensor,
    CombinedRecentlyOfflineSensor,
    CombinedRecentlyRecoveredSensor,
)
from custom_components.entity_availability.const import DOMAIN
from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)
from custom_components.entity_availability.models import DeviceState
from custom_components.entity_availability.sensor import (
    AvailabilitySensor,
    DegradedDevicesSensor,
    GroupSummarySensor,
    LowBatteryCountSensor,
    OfflineCountSensor,
    OfflineDevicesSensor,
    RecentlyOfflineSensor,
    RecentlyRecoveredSensor,
)
from custom_components.entity_availability.write_dedup import (
    _UNSET,
    DedupCoordinatorBinarySensor,
    DedupCoordinatorSensor,
    WriteDedupMixin,
)


@pytest.fixture
def mock_coordinator(mock_hass: HomeAssistant, mock_config_entry):
    """Coordinator with one offline device."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        coord._device_states = {
            "binary_sensor.device_a": DeviceState(
                entity_id="binary_sensor.device_a",
                is_offline=False,
            ),
            "binary_sensor.device_b": DeviceState(
                entity_id="binary_sensor.device_b",
                is_offline=True,
                offline_since=datetime.now(timezone.utc) - timedelta(minutes=5),
            ),
        }
        yield coord


def test_mixin_first_call_writes() -> None:
    """First call always returns True because cache is _UNSET."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {"a": 1}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    # cache populated
    assert s._ea_should_write() is False


def test_mixin_value_change_writes() -> None:
    """Different value triggers write; same value does not."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    assert s._ea_should_write() is False
    s.value = 2
    assert s._ea_should_write() is True
    assert s._ea_should_write() is False


def test_mixin_attrs_change_writes() -> None:
    """Same value but changed attrs still triggers write."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {"a": 1}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    assert s._ea_should_write() is False
    s.extra_state_attributes = {"a": 2}
    assert s._ea_should_write() is True


def test_mixin_no_attrs_property() -> None:
    """Subclass without extra_state_attributes uses None and still dedups."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    assert s._ea_should_write() is False


def test_mixin_default_value_raises() -> None:
    """Base mixin's _ea_current_value is abstract."""
    with pytest.raises(NotImplementedError):
        WriteDedupMixin()._ea_current_value()


def test_mixin_unrecorded_attrs_excluded_from_dedup() -> None:
    """Keys in ``_unrecorded_attributes`` never drive the write decision.

    Volatile-but-unrecorded maps (``last_seen`` etc.) advance every tick but
    the recorder strips them before storing, so comparing them would force a
    redundant state row per tick. The dedup compare must use the stored view.
    """

    class _S(WriteDedupMixin):
        _unrecorded_attributes = frozenset({"last_seen"})

        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {"offline": 0, "last_seen": {"a": "t0"}}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True  # first publish
    # Only the unrecorded key churns → no recorded change → dedup wins.
    s.extra_state_attributes = {"offline": 0, "last_seen": {"a": "t1"}}
    assert s._ea_should_write() is False
    s.extra_state_attributes = {"offline": 0, "last_seen": {"a": "t2", "b": "t3"}}
    assert s._ea_should_write() is False
    # A recorded key changing still writes.
    s.extra_state_attributes = {"offline": 1, "last_seen": {"a": "t4"}}
    assert s._ea_should_write() is True


def test_mixin_combined_unrecorded_attrs_preferred() -> None:
    """Component-level unrecorded attrs (HA's combined set) are also stripped.

    HA strips ``_entity_component_unrecorded_attributes | _unrecorded_attributes``
    (the name-mangled ``__combined_unrecorded_attributes``). The dedup view must
    mirror that union, not just the per-instance set, or a component-level
    unrecorded key would drive a write the recorder then strips.
    """

    class _S(WriteDedupMixin):
        # Name-mangled exactly as HA's Entity metaclass writes it.
        _Entity__combined_unrecorded_attributes = frozenset({"comp_only", "last_seen"})
        _unrecorded_attributes = frozenset({"last_seen"})

        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {
                "offline": 0,
                "last_seen": {"a": "t0"},
                "comp_only": 1,
            }

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True  # first publish
    # Only the component-level unrecorded key churns → recorder strips it → dedup.
    s.extra_state_attributes = {"offline": 0, "last_seen": {"a": "t1"}, "comp_only": 2}
    assert s._ea_should_write() is False
    # A recorded key still writes.
    s.extra_state_attributes = {"offline": 1, "last_seen": {"a": "t1"}, "comp_only": 2}
    assert s._ea_should_write() is True


def test_mixin_no_unrecorded_attrs_compares_full() -> None:
    """Without ``_unrecorded_attributes`` the full attrs dict is compared."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {"x": 1}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    # Identical attrs + value: dedups even on the no-``_unrecorded`` path.
    assert s._ea_should_write() is False
    s.extra_state_attributes = {"x": 2}
    assert s._ea_should_write() is True


def test_dedup_coordinator_sensor_skips_unchanged(mock_coordinator) -> None:
    """`OfflineCountSensor._handle_coordinator_update` writes once, then dedups."""
    sensor = OfflineCountSensor(mock_coordinator, "Test Group", "test_group", "eid")
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
        sensor._handle_coordinator_update()
        sensor._handle_coordinator_update()
    assert write.call_count == 1


def test_dedup_coordinator_sensor_writes_on_change(mock_coordinator) -> None:
    """Bringing a new device offline triggers a fresh write."""
    sensor = OfflineCountSensor(mock_coordinator, "Test Group", "test_group", "eid")
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
        # Take device_a offline; native_value goes 1 -> 2
        mock_coordinator.device_states["binary_sensor.device_a"].is_offline = True
        mock_coordinator.device_states[
            "binary_sensor.device_a"
        ].offline_since = datetime.now(timezone.utc)
        sensor._handle_coordinator_update()
    assert write.call_count == 2


def test_dedup_coordinator_binary_sensor_skips_unchanged(mock_coordinator) -> None:
    """Binary sensor variant dedups too."""
    sensor = AnyOfflineBinarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
        sensor._handle_coordinator_update()
    assert write.call_count == 1


def test_dedup_coordinator_binary_sensor_writes_on_change(mock_coordinator) -> None:
    """Flipping every device online flips is_on False -> True path."""
    sensor = AnyOfflineBinarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
        # Bring device_b back online
        mock_coordinator.device_states["binary_sensor.device_b"].is_offline = False
        sensor._handle_coordinator_update()
    assert write.call_count == 2


def test_dedup_subclasses_provide_current_value(mock_coordinator) -> None:
    """Sensor subclass returns native_value, binary subclass returns is_on."""
    s = OfflineCountSensor(mock_coordinator, "Test Group", "test_group", "eid")
    assert isinstance(s, DedupCoordinatorSensor)
    assert s._ea_current_value() == s.native_value

    b = AnyOfflineBinarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    assert isinstance(b, DedupCoordinatorBinarySensor)
    assert b._ea_current_value() == b.is_on


@pytest.mark.asyncio
async def test_combined_sensor_dedup(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Combined sensor's added-to-hass listener dedups using the mixin."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        coord._device_states = {
            "binary_sensor.device_a": DeviceState(
                entity_id="binary_sensor.device_a",
                is_offline=True,
                offline_since=datetime.now(timezone.utc),
            ),
        }

    mock_hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coord

    combined_entry = MockConfigEntry(
        version=1, domain=DOMAIN, title="Combined", data={}, entry_id="combined_eid"
    )
    sensor = CombinedGroupSensor(
        mock_hass,
        combined_entry,
        "Combined",
        "combined",
        [mock_config_entry.entry_id],
    )

    captured: list = []

    def _fake_add_listener(cb):
        captured.append(cb)

        def _unsub():
            return None

        return _unsub

    coord.async_add_listener = MagicMock(side_effect=_fake_add_listener)
    with patch.object(sensor, "async_write_ha_state") as write:
        await sensor.async_added_to_hass()
        assert captured, "listener registered"
        callback_fn = captured[0]
        callback_fn()  # first invocation -> write
        callback_fn()  # unchanged -> skip
        # Mutate value
        coord.device_states["binary_sensor.device_a"].is_offline = False
        callback_fn()  # changed -> write
    assert write.call_count == 2

    await sensor.async_will_remove_from_hass()


@pytest.mark.asyncio
async def test_combined_sensor_last_seen_churn_dedups(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Regression: last_seen churn must NOT defeat CombinedGroupSensor dedup.

    A busy multi-member group advances a member's ``last_changed`` (and so the
    ``last_seen`` attr map) on nearly every tick even when the count and all
    recorded attrs are stable. ``last_seen`` is in ``_unrecorded_attributes``,
    so the recorder strips it — comparing it in dedup produced one redundant
    state row per tick (~68k/day on the worst combined_summary sensor). The
    base ``WriteDedupMixin`` now excludes unrecorded keys from the compare, so
    only a genuine recorded change writes.
    """
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        coord._device_states = {
            "binary_sensor.device_a": DeviceState(
                entity_id="binary_sensor.device_a",
                is_offline=False,
                last_changed=datetime.now(timezone.utc),
            ),
        }
    mock_hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coord

    combined_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Combined",
        data={},
        entry_id="combined_last_seen_eid",
    )
    sensor = CombinedGroupSensor(
        mock_hass, combined_entry, "Combined", "combined", [mock_config_entry.entry_id]
    )
    # last_seen is derived from d.last_changed; confirm it's actually emitted so
    # the test would fail if the attr were dropped rather than dedup-excluded.
    assert "last_seen" in sensor.extra_state_attributes
    assert "last_seen" in CombinedGroupSensor._unrecorded_attributes

    captured: list = []

    def _fake_add_listener(cb):
        captured.append(cb)
        return lambda: None

    coord.async_add_listener = MagicMock(side_effect=_fake_add_listener)
    with patch.object(sensor, "async_write_ha_state") as write:
        await sensor.async_added_to_hass()
        cb = captured[0]
        cb()  # first publish
        # Only last_seen advances (a member re-reports) — no recorded change.
        for i in range(1, 6):
            coord.device_states["binary_sensor.device_a"].last_changed = datetime.now(
                timezone.utc
            ) + timedelta(seconds=i)
            cb()
        assert write.call_count == 1, (
            f"last_seen churn defeated dedup: {write.call_count} writes"
        )
        # A real recorded change (device goes offline) still writes.
        coord.device_states["binary_sensor.device_a"].is_offline = True
        coord.device_states["binary_sensor.device_a"].offline_since = datetime.now(
            timezone.utc
        )
        cb()
        assert write.call_count == 2

    await sensor.async_will_remove_from_hass()


@pytest.mark.asyncio
async def test_combined_binary_sensor_dedup(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Combined binary sensor's added-to-hass listener dedups."""
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
        coord._device_states = {
            "binary_sensor.device_a": DeviceState(
                entity_id="binary_sensor.device_a",
                is_offline=True,
                offline_since=datetime.now(timezone.utc),
            ),
        }

    mock_hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coord

    combined_entry = MockConfigEntry(
        version=1, domain=DOMAIN, title="Combined", data={}, entry_id="combined_eid_b"
    )
    sensor = CombinedGroupAnyOfflineBinarySensor(
        mock_hass,
        combined_entry,
        "Combined",
        "combined",
        [mock_config_entry.entry_id],
    )

    captured: list = []

    def _fake_add_listener(cb):
        captured.append(cb)
        return lambda: None

    coord.async_add_listener = MagicMock(side_effect=_fake_add_listener)
    with patch.object(sensor, "async_write_ha_state") as write:
        await sensor.async_added_to_hass()
        callback_fn = captured[0]
        callback_fn()
        callback_fn()
        coord.device_states["binary_sensor.device_a"].is_offline = False
        callback_fn()
    assert write.call_count == 2

    await sensor.async_will_remove_from_hass()


# ----------------------------------------------------------------------------
# Edge cases: None transitions, attrs {} ↔ None, nested mutables, multi-revert
# ----------------------------------------------------------------------------


def test_mixin_none_to_value_writes() -> None:
    """Value flipping None -> int triggers a write after the first publish."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value: object = None
            self.extra_state_attributes: dict = {}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True  # first publish (None)
    assert s._ea_should_write() is False  # still None, dedup
    s.value = 42
    assert s._ea_should_write() is True  # None -> 42
    s.value = None
    assert s._ea_should_write() is True  # 42 -> None


def test_mixin_attrs_empty_to_none_and_back() -> None:
    """Attrs flipping {} -> None and None -> {} both trigger writes."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict | None = {}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    s.extra_state_attributes = None
    assert s._ea_should_write() is True
    s.extra_state_attributes = {}
    assert s._ea_should_write() is True


def test_mixin_nested_mutable_attrs_dedup() -> None:
    """Identical-content nested lists/dicts dedup even when the wrapper is fresh."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes = {"entities": ["a", "b"], "count": 2}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    # Replace with a new dict carrying the same content — dict == is value-based.
    s.extra_state_attributes = {"entities": ["a", "b"], "count": 2}
    assert s._ea_should_write() is False
    s.extra_state_attributes = {"entities": ["a", "b", "c"], "count": 3}
    assert s._ea_should_write() is True


def test_mixin_multi_step_revert_writes_each_change() -> None:
    """Reverting to the original value still counts as a change vs the cached pair."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True  # initial
    s.value = 2
    assert s._ea_should_write() is True
    s.value = 1  # revert
    assert s._ea_should_write() is True
    assert s._ea_should_write() is False  # stable


def test_mixin_reset_cache_forces_next_write() -> None:
    """`_ea_reset_cache` makes the next `_ea_should_write` write through."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {}

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    assert s._ea_should_write() is False
    s._ea_reset_cache()
    assert s._ea_last_value is _UNSET
    assert s._ea_last_attrs is _UNSET
    assert s._ea_last_available is _UNSET
    assert s._ea_should_write() is True  # cache cleared -> write


def test_mixin_available_flip_writes() -> None:
    """`available` flipping True -> False triggers a write even with same value."""

    class _S(WriteDedupMixin):
        def __init__(self) -> None:
            self.value = 1
            self.extra_state_attributes: dict = {}
            self.available = True

        def _ea_current_value(self):
            return self.value

    s = _S()
    assert s._ea_should_write() is True
    assert s._ea_should_write() is False
    s.available = False
    assert s._ea_should_write() is True
    assert s._ea_should_write() is False
    s.available = True
    assert s._ea_should_write() is True


# ----------------------------------------------------------------------------
# Per-subclass dedup smoke tests
# ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sensor_cls",
    [
        OfflineCountSensor,
        OfflineDevicesSensor,
        DegradedDevicesSensor,
        LowBatteryCountSensor,
        GroupSummarySensor,
        RecentlyOfflineSensor,
        RecentlyRecoveredSensor,
    ],
)
def test_each_dedup_sensor_subclass_skips_unchanged(
    mock_coordinator, mock_hass, sensor_cls
) -> None:
    """Every concrete `DedupCoordinatorSensor` subclass dedups identical ticks."""
    sensor = sensor_cls(mock_coordinator, "Test Group", "test_group", "eid")
    sensor.hass = mock_hass
    assert isinstance(sensor, DedupCoordinatorSensor)
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
        sensor._handle_coordinator_update()
        sensor._handle_coordinator_update()
    assert write.call_count == 1


def test_availability_sensor_dedup_skips_unchanged(mock_coordinator, mock_hass) -> None:
    """`AvailabilitySensor` (constructor signature differs) also dedups."""
    sensor = AvailabilitySensor(
        mock_coordinator, "Test Group", "test_group", "today", "eid"
    )
    sensor.hass = mock_hass
    assert isinstance(sensor, DedupCoordinatorSensor)
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
        sensor._handle_coordinator_update()
    assert write.call_count == 1


def test_availability_sensor_dedup_catches_sub_percent_drift(
    mock_coordinator, mock_hass
) -> None:
    """v5.5 F-EA-1: sub-0.1% rolling-window drift must not defeat dedup.

    Pre-fix, ``extra_state_attributes['per_device']`` returned unrounded
    floats that drifted on every coordinator tick, defeating
    ``WriteDedupMixin`` and producing one recorder row per tick
    (~2880/day per ``_today`` sensor). Post-fix the per_device values are
    rounded to 1 decimal (matching ``native_value``); sub-0.1% drift
    collapses below the rounding step so dedup wins on virtually every tick.
    """
    sensor = AvailabilitySensor(
        mock_coordinator, "Test Group", "test_group", "today", "eid"
    )
    sensor.hass = mock_hass
    storage = mock_coordinator.availability_storage
    tick = {"n": 0}

    def _drifting(_eid, _window, _now):
        return (99.5 + (tick["n"] * 30 / 86400), 100.0)

    with (
        patch.object(storage, "availability_components", side_effect=_drifting),
        patch.object(sensor, "async_write_ha_state") as write,
    ):
        for i in range(1000):
            tick["n"] = i
            sensor._handle_coordinator_update()

    assert write.call_count < 10, (
        f"sub-0.1% drift defeated dedup: {write.call_count}/1000 writes"
    )


def test_availability_sensor_dedup_writes_on_decimal_boundary(
    mock_coordinator, mock_hass
) -> None:
    """Drift crossing a 0.1% boundary writes once per crossing.

    Confirms the 1-decimal rounding actually flips at the boundary —
    a stronger guarantee than the steady-state test in test_sensor.py.

    Uses unambiguous mid-step values (99.03, 99.13, ...) to dodge
    banker's-rounding + float-repr quirks at exact half-step points like
    99.05 (stored as 99.0499... → rounds to 99.0, not 99.1).
    """
    sensor = AvailabilitySensor(
        mock_coordinator, "Test Group", "test_group", "today", "eid"
    )
    sensor.hass = mock_hass
    storage = mock_coordinator.availability_storage
    tick = {"n": 0}

    def _drifting(_eid, _window, _now):
        # Step 0.1 per tick, offset 0.03 so each value sits cleanly inside a
        # rounding bucket: 99.03 → 99.0, 99.13 → 99.1, 99.23 → 99.2, ...
        return (99.03 + (tick["n"] * 0.1), 100.0)

    states_seen: set[float] = set()
    with (
        patch.object(storage, "availability_components", side_effect=_drifting),
        patch.object(sensor, "async_write_ha_state") as write,
    ):
        for i in range(3):  # 99.03, 99.13, 99.23 → 99.0, 99.1, 99.2
            tick["n"] = i
            # Model a real coordinator tick: generation bumps before the sensor
            # reads (coordinator.py bumps _collapse_generation per tick). The
            # AvailabilitySensor memo is keyed on collapse_generation, so this is
            # what makes each tick recompute instead of serving the prior value.
            mock_coordinator._collapse_generation += 1
            states_seen.add(sensor.native_value)
            sensor._handle_coordinator_update()

    # 3 distinct rounded values → 3 writes (one per crossing including init).
    assert write.call_count == 3, (
        f"expected 3 writes across 3 distinct 0.1% buckets, got {write.call_count}"
    )
    assert {99.0, 99.1, 99.2} == states_seen


def test_group_summary_reliability_drift_does_not_defeat_dedup(
    mock_coordinator, mock_hass
) -> None:
    """0.8.2: the per-entity reliability map drifts (mtbf/availability grow with
    uptime), but is unrecorded AND its only dedup signature term is the
    event-driven offline_events count. A pure uptime tick must NOT write.
    """
    sensor = GroupSummarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    sensor.hass = mock_hass
    storage = mock_coordinator.availability_storage
    tick = {"n": 0}

    def _drifting(_eid, _window, _now):
        # availability % climbs every tick — pure drift, no new offline event.
        return (99.0 + tick["n"] * 0.37, 100.0 + tick["n"])

    with (
        patch.object(storage, "availability_components", side_effect=_drifting),
        patch.object(sensor, "async_write_ha_state") as write,
    ):
        for i in range(500):
            tick["n"] = i
            mock_coordinator._collapse_generation += 1
            sensor._handle_coordinator_update()

    assert write.call_count < 5, (
        f"reliability drift defeated dedup: {write.call_count}/500 writes"
    )


def test_group_summary_ne_drift_does_not_defeat_dedup(
    mock_coordinator, mock_hass
) -> None:
    """Same drift guard with a NON-essential entity present: the NE map's
    drifting mtbf/availability must stay out of _ea_relsig_ne too.
    """
    mock_coordinator._device_states["binary_sensor.device_a"].is_non_essential = True
    sensor = GroupSummarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    sensor.hass = mock_hass
    storage = mock_coordinator.availability_storage
    tick = {"n": 0}

    def _drifting(_eid, _window, _now):
        return (99.0 + tick["n"] * 0.37, 100.0 + tick["n"])

    with (
        patch.object(storage, "availability_components", side_effect=_drifting),
        patch.object(sensor, "async_write_ha_state") as write,
    ):
        for i in range(500):
            tick["n"] = i
            mock_coordinator._collapse_generation += 1
            sensor._handle_coordinator_update()

    assert write.call_count < 5, (
        f"NE drift defeated dedup: {write.call_count}/500 writes"
    )


def test_group_summary_offline_event_triggers_write(
    mock_coordinator, mock_hass
) -> None:
    """A NEW offline event must flip the offline_events signature → a write, so
    the live reliability map the card reads refreshes within one event.
    """
    sensor = GroupSummarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    sensor.hass = mock_hass
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()  # first publish
        sensor._handle_coordinator_update()  # unchanged → skip
        assert write.call_count == 1
        # A real offline event increments the raw counter the signature reads.
        mock_coordinator._device_states[
            "binary_sensor.device_a"
        ].offline_event_count += 1
        sensor._handle_coordinator_update()
    assert write.call_count == 2


def test_group_summary_ne_offline_event_triggers_write(
    mock_coordinator, mock_hass
) -> None:
    """A new offline event on a NON-ESSENTIAL entity flips the _ea_relsig_ne
    signature → a write, so the live reliability_non_essential map refreshes too.
    """
    mock_coordinator._device_states["binary_sensor.device_a"].is_non_essential = True
    sensor = GroupSummarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    sensor.hass = mock_hass
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()  # first publish
        sensor._handle_coordinator_update()  # unchanged → skip
        assert write.call_count == 1
        # Outage on the NE entity bumps its counter — must still force a write.
        mock_coordinator._device_states[
            "binary_sensor.device_a"
        ].offline_event_count += 1
        sensor._handle_coordinator_update()
    assert write.call_count == 2


def test_dedup_sensor_first_write_after_construction(mock_coordinator) -> None:
    """A freshly constructed concrete sensor writes on its first refresh."""
    sensor = OfflineCountSensor(mock_coordinator, "Test Group", "test_group", "eid")
    # Cache must start unset.
    assert sensor._ea_last_value is _UNSET
    assert sensor._ea_last_attrs is _UNSET
    assert sensor._ea_last_available is _UNSET
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
    assert write.call_count == 1


def test_dedup_binary_sensor_first_write_after_construction(mock_coordinator) -> None:
    """A freshly constructed binary sensor writes on its first refresh."""
    sensor = AnyOfflineBinarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    assert sensor._ea_last_value is _UNSET
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
    assert write.call_count == 1


@pytest.mark.asyncio
async def test_dedup_sensor_remove_resets_cache(mock_coordinator) -> None:
    """`async_will_remove_from_hass` clears the cache for the per-group sensor."""
    sensor = OfflineCountSensor(mock_coordinator, "Test Group", "test_group", "eid")
    sensor._ea_last_value = 5
    sensor._ea_last_attrs = {"a": 1}
    sensor._ea_last_available = False
    with patch.object(
        CoordinatorEntity, "async_will_remove_from_hass", new_callable=AsyncMock
    ):
        await sensor.async_will_remove_from_hass()
    assert sensor._ea_last_value is _UNSET
    assert sensor._ea_last_attrs is _UNSET
    assert sensor._ea_last_available is _UNSET


def test_group_summary_reset_cache_drops_attrs_memo(mock_coordinator) -> None:
    """GroupSummarySensor._ea_reset_cache also drops the attrs memo so a re-added
    instance never serves the stale pre-removal dict (mirrors CombinedGroupSensor).
    """
    sensor = GroupSummarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    sensor._attrs_cache_key = 7
    sensor._attrs_cache = {"stale": True}
    sensor._ea_reset_cache()
    assert sensor._attrs_cache_key is None
    assert sensor._attrs_cache is None
    assert sensor._ea_last_value is _UNSET


@pytest.mark.asyncio
async def test_dedup_binary_sensor_remove_resets_cache(mock_coordinator) -> None:
    """`async_will_remove_from_hass` clears the cache for the binary sensor."""
    sensor = AnyOfflineBinarySensor(mock_coordinator, "Test Group", "test_group", "eid")
    sensor._ea_last_value = True
    sensor._ea_last_attrs = {"x": 1}
    sensor._ea_last_available = True
    with patch.object(
        CoordinatorEntity, "async_will_remove_from_hass", new_callable=AsyncMock
    ):
        await sensor.async_will_remove_from_hass()
    assert sensor._ea_last_value is _UNSET
    assert sensor._ea_last_attrs is _UNSET
    assert sensor._ea_last_available is _UNSET


def test_dedup_sensor_available_flip_writes(mock_coordinator) -> None:
    """Coordinator failure flipping `available` triggers a write even when value sticks."""
    sensor = OfflineCountSensor(mock_coordinator, "Test Group", "test_group", "eid")
    with patch.object(sensor, "async_write_ha_state") as write:
        sensor._handle_coordinator_update()
        # Same value/attrs -> dedup.
        sensor._handle_coordinator_update()
        # Coordinator's update fails: `available` flips True -> False but
        # device_states (and so native_value/extra_state_attributes) stays the same.
        mock_coordinator.last_update_success = False
        sensor._handle_coordinator_update()
    assert write.call_count == 2


# ----------------------------------------------------------------------------
# Combined sensor coverage: every concrete subclass exercises the listener path
# ----------------------------------------------------------------------------


def _build_combined_coord(mock_hass, mock_config_entry):
    with patch.object(
        EntityAvailabilityCoordinator, "_async_save_storage", new_callable=AsyncMock
    ):
        coord = EntityAvailabilityCoordinator(mock_hass, mock_config_entry)
    coord._device_states = {
        "binary_sensor.device_a": DeviceState(
            entity_id="binary_sensor.device_a",
            is_offline=True,
            offline_since=datetime.now(timezone.utc),
            recently_offline_at=datetime.now(timezone.utc),
        ),
    }
    mock_hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coord
    return coord


@pytest.mark.parametrize(
    "sensor_cls",
    [
        CombinedGroupSensor,
        CombinedOfflineEntitiesSensor,
        CombinedLowBatterySensor,
        CombinedLowBatteryCountSensor,
        CombinedRecentlyOfflineSensor,
        CombinedRecentlyRecoveredSensor,
    ],
)
@pytest.mark.asyncio
async def test_each_combined_sensor_subclass_dedups(
    mock_hass: HomeAssistant, mock_config_entry, sensor_cls
) -> None:
    """Every combined sensor subclass dedups identical ticks via the mixin."""
    coord = _build_combined_coord(mock_hass, mock_config_entry)
    combined_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Combined",
        data={},
        entry_id=f"combined_{sensor_cls.__name__}",
    )
    sensor = sensor_cls(
        mock_hass,
        combined_entry,
        "Combined",
        "combined",
        [mock_config_entry.entry_id],
    )

    captured: list = []

    def _fake_add_listener(cb):
        captured.append(cb)
        return lambda: None

    coord.async_add_listener = MagicMock(side_effect=_fake_add_listener)
    with patch.object(sensor, "async_write_ha_state") as write:
        await sensor.async_added_to_hass()
        callback_fn = captured[0]
        callback_fn()  # first
        callback_fn()  # unchanged
        callback_fn()  # unchanged
    assert write.call_count == 1

    await sensor.async_will_remove_from_hass()
    # Cache reset on remove → next listener invocation publishes again.
    assert sensor._ea_last_value is _UNSET
    assert sensor._ea_last_attrs is _UNSET
    assert sensor._ea_last_available is _UNSET


@pytest.mark.asyncio
async def test_combined_sensor_listener_uses_self_after_revert(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Listener captures `self`, so reverting state then back still publishes each step."""
    coord = _build_combined_coord(mock_hass, mock_config_entry)
    combined_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Combined",
        data={},
        entry_id="combined_revert_eid",
    )
    sensor = CombinedGroupSensor(
        mock_hass,
        combined_entry,
        "Combined",
        "combined",
        [mock_config_entry.entry_id],
    )

    captured: list = []

    def _fake_add_listener(cb):
        captured.append(cb)
        return lambda: None

    coord.async_add_listener = MagicMock(side_effect=_fake_add_listener)
    with patch.object(sensor, "async_write_ha_state") as write:
        await sensor.async_added_to_hass()
        cb = captured[0]
        cb()  # initial: 1 write
        coord.device_states["binary_sensor.device_a"].is_offline = False
        cb()  # change: 2nd write
        coord.device_states["binary_sensor.device_a"].is_offline = True
        cb()  # revert: 3rd write
        cb()  # stable: skipped
    assert write.call_count == 3

    await sensor.async_will_remove_from_hass()


@pytest.mark.asyncio
async def test_combined_binary_sensor_remove_resets_cache(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Combined binary sensor's removal also clears the dedup cache."""
    coord = _build_combined_coord(mock_hass, mock_config_entry)
    combined_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Combined",
        data={},
        entry_id="combined_b_remove_eid",
    )
    sensor = CombinedGroupAnyOfflineBinarySensor(
        mock_hass,
        combined_entry,
        "Combined",
        "combined",
        [mock_config_entry.entry_id],
    )

    captured: list = []

    def _fake_add_listener(cb):
        captured.append(cb)
        return lambda: None

    coord.async_add_listener = MagicMock(side_effect=_fake_add_listener)
    await sensor.async_added_to_hass()
    # Not added via the platform in this unit test, so stub the actual HA write
    # (name resolution needs a platform); we only assert the dedup cache here.
    with patch.object(sensor, "async_write_ha_state"):
        captured[0]()
    assert sensor._ea_last_value is not _UNSET
    await sensor.async_will_remove_from_hass()
    assert sensor._ea_last_value is _UNSET
    assert sensor._ea_last_attrs is _UNSET
    assert sensor._ea_last_available is _UNSET
