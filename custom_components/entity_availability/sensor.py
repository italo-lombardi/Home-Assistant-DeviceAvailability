"""Sensor platform for Entity Availability."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_AVAILABILITY_WINDOWS,
    CONF_BATTERY_ENTITY_MAP,
    CONF_BATTERY_THRESHOLD,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    CONF_SIGNAL_ENABLED,
    CONF_USE_DEVICE_NAMES,
    DEFAULT_AVAILABILITY_WINDOWS,
    DEFAULT_BATTERY_THRESHOLD,
    DEFAULT_SIGNAL_ENABLED,
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    NO_AREA_SENTINEL,
)
from .coordinator import EntityAvailabilityCoordinator
from .helpers import render_name_list, resolve_area_name, resolve_display_name
from .write_dedup import DedupCoordinatorSensor, transition_sig

_LOGGER = logging.getLogger(__name__)

MAX_STATE_LENGTH = 255


def _resolve_display_name(
    hass: HomeAssistant, entity_id: str, use_device_names: bool = False
) -> str:
    """Return a display name for entity_id."""
    return resolve_display_name(hass, entity_id, use_device_names)


def _availability_pct(components: tuple[float, float] | None) -> float | None:
    """Per-entity availability % from an (online, total) pair, clamped + rounded.

    availability_components only ever returns None or a pair with total > 0 (its
    own total<=0 guard), so no division guard is needed here. Shared by
    AvailabilitySensor (per-window sensor) and GroupSummarySensor (reliability
    attribute) so both round/clamp identically — the 1-decimal rounding keeps
    WriteDedupMixin from being defeated by sub-0.1% float drift.
    """
    if components is None:
        return None
    online, total = components
    return round(min(online / total, 1.0) * 100, 1)


def _format_poor_signal_device(
    hass: HomeAssistant, device, use_device_names: bool = False
) -> str:
    """Format device name with signal level for poor-signal sensor lists."""
    name = _resolve_display_name(hass, device.entity_id, use_device_names)
    unit = device.signal_unit or ""
    return f"{name} ({device.signal_level} {unit})"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Entity Availability sensors."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_COMBINED:
        from .combined_sensor import async_setup_entry as _combined

        await _combined(hass, entry, async_add_entities)
        return

    coordinator: EntityAvailabilityCoordinator = hass.data[DOMAIN][entry.entry_id]
    group_name = entry.data[CONF_GROUP_NAME]
    group_slug = re.sub(r"[^a-z0-9_]+", "_", group_name.lower()).strip("_")
    if not group_slug:
        group_slug = entry.entry_id[:8].lower()
    windows = entry.data.get(CONF_AVAILABILITY_WINDOWS, DEFAULT_AVAILABILITY_WINDOWS)

    _LOGGER.debug(
        "Setting up sensors for group '%s': windows=%s, entities=%d",
        group_name,
        windows,
        len(coordinator.monitored_entities),
    )

    entities: list[Entity] = [
        OfflineCountSensor(coordinator, group_name, group_slug, entry.entry_id),
        OfflineDevicesSensor(coordinator, group_name, group_slug, entry.entry_id),
        GroupSummarySensor(coordinator, group_name, group_slug, entry.entry_id),
        RecentlyOfflineSensor(coordinator, group_name, group_slug, entry.entry_id),
        RecentlyRecoveredSensor(coordinator, group_name, group_slug, entry.entry_id),
        MTBFSensor(coordinator, group_name, group_slug, entry.entry_id),
        MTTRSensor(coordinator, group_name, group_slug, entry.entry_id),
        NonEssentialOfflineEntitiesSensor(
            coordinator, group_name, group_slug, entry.entry_id
        ),
        NonEssentialOfflineCountSensor(
            coordinator, group_name, group_slug, entry.entry_id
        ),
        NonEssentialStaleEntitiesSensor(
            coordinator, group_name, group_slug, entry.entry_id
        ),
        NonEssentialStaleCountSensor(
            coordinator, group_name, group_slug, entry.entry_id
        ),
        StaleEntitiesSensor(coordinator, group_name, group_slug, entry.entry_id),
        StaleCountSensor(coordinator, group_name, group_slug, entry.entry_id),
    ]

    entities.extend(
        [
            AffectedAreasCountSensor(
                coordinator, group_name, group_slug, entry.entry_id
            ),
            AffectedAreasSensor(coordinator, group_name, group_slug, entry.entry_id),
            AffectedAreasRecentlyOfflineSensor(
                coordinator, group_name, group_slug, entry.entry_id
            ),
            AffectedAreasRecentlyRecoveredSensor(
                coordinator, group_name, group_slug, entry.entry_id
            ),
        ]
    )

    battery_threshold = entry.data.get(
        CONF_BATTERY_THRESHOLD, DEFAULT_BATTERY_THRESHOLD
    )
    if battery_threshold > 0:
        _LOGGER.debug(
            "Battery monitoring enabled for group '%s': threshold=%d%%",
            group_name,
            battery_threshold,
        )
        entities.append(
            DegradedDevicesSensor(coordinator, group_name, group_slug, entry.entry_id)
        )
        entities.append(
            LowBatteryCountSensor(coordinator, group_name, group_slug, entry.entry_id)
        )
        entities.append(
            NonEssentialLowBatterySensor(
                coordinator, group_name, group_slug, entry.entry_id
            )
        )
        entities.append(
            NonEssentialLowBatteryCountSensor(
                coordinator, group_name, group_slug, entry.entry_id
            )
        )

    if entry.data.get(CONF_SIGNAL_ENABLED, DEFAULT_SIGNAL_ENABLED):
        _LOGGER.debug("Signal monitoring enabled for group '%s'", group_name)
        entities.append(
            PoorSignalSensor(coordinator, group_name, group_slug, entry.entry_id)
        )
        entities.append(
            PoorSignalCountSensor(coordinator, group_name, group_slug, entry.entry_id)
        )
        entities.append(
            NonEssentialPoorSignalSensor(
                coordinator, group_name, group_slug, entry.entry_id
            )
        )
        entities.append(
            NonEssentialPoorSignalCountSensor(
                coordinator, group_name, group_slug, entry.entry_id
            )
        )

    for window in windows:
        entities.append(
            AvailabilitySensor(
                coordinator, group_name, group_slug, window, entry.entry_id
            )
        )

    async_add_entities(entities)


def _device_info(entry_id: str, group_slug: str, group_name: str) -> DeviceInfo:
    """Return shared device info for all sensors of a group."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name=f"Entity Availability - {group_name}",
        manufacturer="Entity Availability",
        entry_type=DeviceEntryType.SERVICE,
    )


class OfflineCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of offline devices in the group."""

    _attr_icon = "mdi:alert-circle"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_offline_count"
        self.entity_id = f"sensor.entity_availability_{group_slug}_offline_count"
        self._attr_translation_key = "offline_count"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        """Return count of offline devices."""
        return len(
            self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_offline and not d.is_suppressed and not d.is_non_essential
                )
            )
        )

    # ponytail: per-entity attrs are documented API (README); >~85 offline exceeds recorder 16KB, defer
    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return per-device offline status."""
        return {
            d.entity_id: {
                "offline": d.is_offline,
                "since": d.offline_since.isoformat() if d.offline_since else None,
                "last_recovery": d.last_recovery.isoformat()
                if d.last_recovery
                else None,
                "last_downtime_seconds": d.last_downtime_seconds,
            }
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_offline and not d.is_suppressed and not d.is_non_essential
                )
            )
        }


class OfflineDevicesSensor(DedupCoordinatorSensor):
    """Sensor showing comma-separated list of offline entity names."""

    _attr_icon = "mdi:devices"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_offline_entities"
        self.entity_id = f"sensor.entity_availability_{group_slug}_offline_entities"
        self._attr_translation_key = "offline_entities"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> str:
        """Return comma-separated offline device names."""
        offline = [
            _resolve_display_name(
                self.hass,
                d.entity_id,
                self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False),
            )
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_offline and not d.is_suppressed and not d.is_non_essential
                )
            )
        ]
        return render_name_list(offline, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return full list in attributes (no truncation)."""
        offline = [
            d.entity_id
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_offline and not d.is_suppressed and not d.is_non_essential
                )
            )
        ]
        return {"entities": offline, "count": len(offline)}


class DegradedDevicesSensor(DedupCoordinatorSensor):
    """Sensor showing devices with low battery."""

    _attr_icon = "mdi:battery-alert-variant-outline"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_low_battery"
        self.entity_id = f"sensor.entity_availability_{group_slug}_low_battery"
        self._attr_translation_key = "low_battery"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> str:
        """Return comma-separated list of low battery device names."""
        low_bat = [
            self._format_device(d)
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_low_battery
                    and not d.is_suppressed
                    and not d.is_offline
                    and not d.is_non_essential
                )
            )
        ]
        return render_name_list(low_bat, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return per-device battery details."""
        devices: dict[str, Any] = {}
        for d in self.coordinator.representative_states_matching(
            lambda d: (
                d.is_low_battery
                and not d.is_suppressed
                and not d.is_offline
                and not d.is_non_essential
            )
        ):
            devices[d.entity_id] = f"{d.battery_level}%"
        return {"devices": devices, "count": len(devices)}

    def _format_device(self, device) -> str:
        """Format device name with battery level."""
        name = _resolve_display_name(
            self.hass,
            device.entity_id,
            self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False),
        )
        return f"{name} ({device.battery_level}%)"


class NonEssentialOfflineEntitiesSensor(DedupCoordinatorSensor):
    """Sensor showing comma-separated list of non-essential offline entity names."""

    _attr_icon = "mdi:alert-circle-outline"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_offline_entities_non_essential"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_offline_entities_non_essential"
        )
        self._attr_translation_key = "offline_entities_non_essential"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> str:
        """Return comma-separated list of non-essential offline entity names."""
        offline = [
            _resolve_display_name(
                self.hass,
                d.entity_id,
                self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False),
            )
            for d in self.coordinator.representative_states_matching(
                lambda d: d.is_non_essential and d.is_offline and not d.is_suppressed
            )
        ]
        return render_name_list(offline, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return full list of non-essential offline entity IDs (no truncation)."""
        entities = [
            d.entity_id
            for d in self.coordinator.representative_states_matching(
                lambda d: d.is_non_essential and d.is_offline and not d.is_suppressed
            )
        ]
        return {"entities": entities, "count": len(entities)}


class NonEssentialLowBatterySensor(DedupCoordinatorSensor):
    """Sensor showing non-essential devices with low battery."""

    _attr_icon = "mdi:battery-alert-variant-outline"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_low_battery_non_essential"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_low_battery_non_essential"
        )
        self._attr_translation_key = "low_battery_non_essential"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    def _format_device(self, device) -> str:
        """Format device name with battery level."""
        name = _resolve_display_name(
            self.hass,
            device.entity_id,
            self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False),
        )
        return f"{name} ({device.battery_level}%)"

    @property
    def native_value(self) -> str:
        """Return comma-separated list of non-essential low battery device names."""
        low_bat = [
            self._format_device(d)
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_non_essential and d.is_low_battery and not d.is_suppressed
                )
            )
        ]
        return render_name_list(low_bat, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return per-device battery details for non-essential devices."""
        devices: dict[str, Any] = {}
        for d in self.coordinator.representative_states_matching(
            lambda d: d.is_non_essential and d.is_low_battery and not d.is_suppressed
        ):
            devices[d.entity_id] = f"{d.battery_level}%"
        return {"devices": devices, "count": len(devices)}


class NonEssentialLowBatteryCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of non-essential entities with low battery."""

    _attr_icon = "mdi:battery-alert-variant-outline"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_low_battery_count_non_essential"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_low_battery_count_non_essential"
        )
        self._attr_translation_key = "low_battery_count_non_essential"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        return len(
            self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_non_essential and d.is_low_battery and not d.is_suppressed
                )
            )
        )


class NonEssentialOfflineCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of non-essential offline entities."""

    _attr_icon = "mdi:alert-circle-outline"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_offline_count_non_essential"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_offline_count_non_essential"
        )
        self._attr_translation_key = "offline_count_non_essential"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        return len(
            self.coordinator.representative_states_matching(
                lambda d: d.is_non_essential and d.is_offline and not d.is_suppressed
            )
        )


class NonEssentialStaleEntitiesSensor(DedupCoordinatorSensor):
    """Sensor showing non-essential stale entities."""

    _attr_icon = "mdi:clock-alert-outline"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_stale_entities_non_essential"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_stale_entities_non_essential"
        )
        self._attr_translation_key = "stale_entities_non_essential"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> str:
        stale = [
            _resolve_display_name(
                self.hass,
                d.entity_id,
                self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False),
            )
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_non_essential
                    and d.is_stale
                    and not d.is_suppressed
                    and not d.is_offline
                )
            )
        ]
        return render_name_list(stale, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        entities = [
            d.entity_id
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_non_essential
                    and d.is_stale
                    and not d.is_suppressed
                    and not d.is_offline
                )
            )
        ]
        return {"entities": entities, "count": len(entities)}


class NonEssentialStaleCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of non-essential stale entities."""

    _attr_icon = "mdi:clock-alert-outline"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_stale_count_non_essential"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_stale_count_non_essential"
        )
        self._attr_translation_key = "stale_count_non_essential"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        return len(
            self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_non_essential
                    and d.is_stale
                    and not d.is_suppressed
                    and not d.is_offline
                )
            )
        )


class StaleEntitiesSensor(DedupCoordinatorSensor):
    """Sensor showing monitored (essential) stale entities."""

    _attr_icon = "mdi:clock-alert-outline"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_stale_entities"
        self.entity_id = f"sensor.entity_availability_{group_slug}_stale_entities"
        self._attr_translation_key = "stale_entities"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> str:
        stale = [
            _resolve_display_name(
                self.hass,
                d.entity_id,
                self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False),
            )
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    not d.is_non_essential
                    and d.is_stale
                    and not d.is_suppressed
                    and not d.is_offline
                )
            )
        ]
        return render_name_list(stale, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        entities = [
            d.entity_id
            for d in self.coordinator.representative_states_matching(
                lambda d: (
                    not d.is_non_essential
                    and d.is_stale
                    and not d.is_suppressed
                    and not d.is_offline
                )
            )
        ]
        return {"entities": entities, "count": len(entities)}


class StaleCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of monitored (essential) stale entities."""

    _attr_icon = "mdi:clock-alert-outline"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_stale_count"
        self.entity_id = f"sensor.entity_availability_{group_slug}_stale_count"
        self._attr_translation_key = "stale_count"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        return len(
            self.coordinator.representative_states_matching(
                lambda d: (
                    not d.is_non_essential
                    and d.is_stale
                    and not d.is_suppressed
                    and not d.is_offline
                )
            )
        )


class LowBatteryCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of devices with low battery."""

    _attr_icon = "mdi:battery-alert-variant-outline"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_low_battery_count"
        self.entity_id = f"sensor.entity_availability_{group_slug}_low_battery_count"
        self._attr_translation_key = "low_battery_count"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        """Return count of devices with low battery."""
        return len(
            self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_low_battery
                    and not d.is_suppressed
                    and not d.is_offline
                    and not d.is_non_essential
                )
            )
        )


class AvailabilitySensor(DedupCoordinatorSensor):
    """Sensor showing group availability % for a time window."""

    _attr_icon = "mdi:chart-line"
    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT
    # native_value already rounds to 1 decimal; this tells the HA frontend
    # (history graph tooltip, more-info) to display it at the same precision
    # instead of the raw stored float (e.g. 99.23529%).
    _attr_suggested_display_precision = 1
    _attr_has_entity_name = True
    # per_device is one {entity_id: %} entry per member: recording it stored a new
    # attributes row on every member's 0.1 % drift and exceeds the recorder's
    # 16 KB limit at ~300+ members (HA then drops the attributes). Unrecorded, it
    # is also excluded from the write-dedup compare (same pattern as MTBF/MTTR),
    # so it refreshes with the next write of the group value, not on its own.
    _unrecorded_attributes = frozenset({"per_device"})

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        window: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._window = window
        self._attr_unique_id = f"{entry_id}_availability_{window}"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_availability_{window}"
        )
        self._attr_translation_key = f"availability_{window}"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)
        # Per-tick memo keyed on the coordinator's monotonic collapse_generation
        # (same idiom combined sensors use). native_value and
        # extra_state_attributes are read in the same tick → same generation →
        # the second read hits this cache instead of recomputing every entity's
        # availability twice. A new coordinator tick bumps the generation → miss
        # → recompute, so a mid-minute availability change is never suppressed
        # (a minute-keyed memo WOULD suppress it — multiple ticks share a
        # minute). ponytail: 1-slot dict, not lru_cache — one key per tick,
        # two readers; a full cache would be dead flexibility.
        self._avail_cache_gen: int = -1
        self._avail_cache: dict[str, tuple[float, float] | None] = {}

    @staticmethod
    def _truncated_now() -> datetime:
        return datetime.now(timezone.utc).replace(second=0, microsecond=0)

    def _components_map(self, now: datetime) -> dict[str, tuple[float, float] | None]:
        """Per-entity (online_seconds, total_seconds) for the essential set, once per
        tick. Centralizes the ``is_non_essential`` skip so native_value and
        extra_state_attributes never diverge on membership. None = insufficient data.
        """
        gen = self.coordinator.collapse_generation
        if self._avail_cache_gen == gen:
            return self._avail_cache
        storage = self.coordinator.availability_storage
        result: dict[str, tuple[float, float] | None] = {}
        for entity_id in self.coordinator.monitored_entities:
            d = self.coordinator.device_states.get(entity_id)
            if d and d.is_non_essential:
                continue
            result[entity_id] = storage.availability_components(
                entity_id, self._window, now
            )
        self._avail_cache_gen = gen
        self._avail_cache = result
        return result

    @staticmethod
    def _pct(components: tuple[float, float] | None) -> float | None:
        """Per-entity % — delegates to the shared module-level helper."""
        return _availability_pct(components)

    @property
    def native_value(self) -> float | None:
        """Return group availability % — TIME-WEIGHTED across the essential set.

        Sum each member's observed online-seconds and total-seconds over the window,
        then divide ONCE: a member with little history contributes proportionally
        little weight. This replaced an equal-weight mean of per-entity %, where a
        freshly-joined member (seconds of history) swung the group number at the same
        weight as a member with days of history, and the value shifted whenever the
        member count changed. Both static and label groups use this path.
        """
        now = self._truncated_now()
        total_online = 0.0
        total_time = 0.0
        have = False
        for components in self._components_map(now).values():
            if components is None:
                continue
            have = True
            total_online += components[0]
            total_time += components[1]
        if not have or total_time <= 0:
            return None
        return round(min(total_online / total_time, 1.0) * 100, 1)

    def _ea_dedup_attrs(self) -> Any:
        """Fold per_device MEMBERSHIP (not its drifting values) into the compare, so
        a member joining/leaving (label groups) still publishes the live map."""
        stored = super()._ea_dedup_attrs()
        members = tuple(
            sorted((self.extra_state_attributes or {}).get("per_device") or {})
        )
        return {**stored, "_ea_members": members}

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return per-device availability breakdown (1-decimal %, matching the old
        per-entity values). Rounding matches native_value's precision so the
        WriteDedupMixin isn't defeated by sub-0.1% float drift (v5.5 F-EA-1)."""
        now = self._truncated_now()
        return {
            "per_device": {
                eid: self._pct(components)
                for eid, components in self._components_map(now).items()
            }
        }


class MTBFSensor(DedupCoordinatorSensor):
    """Sensor showing group mean MTBF (hours) with per-device breakdown.

    MTBF (mean time between failures) answers "how often do devices break".
    Companion :class:`MTTRSensor` answers "how long is each outage".
    """

    _attr_icon = "mdi:chart-timeline-variant"
    _attr_native_unit_of_measurement = "h"
    _attr_device_class = SensorDeviceClass.DURATION
    # native_value rounds to 1 decimal; match it in the frontend (history
    # tooltip, more-info) instead of showing the raw stored float.
    _attr_suggested_display_precision = 1
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # Advanced reliability metric — off by default to keep a new group's entity
    # list focused on the core offline/battery/availability sensors. Enable it in
    # the entity settings if you want MTBF tracking. Existing entities keep their
    # current enabled state (the registry remembers); this only affects newly
    # registered ones.
    _attr_entity_registry_enabled_default = False
    # No state_class: MTBF changes only on offline/recovery events, not on a
    # fixed cadence — see GroupSummarySensor.
    _attr_has_entity_name = True
    # per_device mtbf_hours grows with elapsed uptime, so the map differs on
    # nearly every tick. Listing it here is load-bearing for two concerns, as on
    # GroupSummarySensor: (1) recording it would store a new large attributes row
    # each write (#108), and (2) WriteDedupMixin._ea_dedup_attrs excludes exactly
    # these keys from the write-dedup comparison — so per_device drift alone no
    # longer re-arms the per-tick redundant write. Any volatile attr this sensor
    # emits MUST be listed here or it re-introduces the write-amp.
    _unrecorded_attributes = frozenset({"per_device"})

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_mtbf"
        self.entity_id = f"sensor.entity_availability_{group_slug}_mtbf"
        self._attr_translation_key = "mtbf"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> float | None:
        """Return group mean MTBF in hours (avg over entities with data)."""
        now = datetime.now(timezone.utc)
        ds = self.coordinator.device_states
        values = [
            stats["mtbf_hours"]
            for entity_id in self.coordinator.monitored_entities
            # no state = entity not yet seen, treat as monitored; state present → skip if non-essential
            if not ds.get(entity_id) or not ds[entity_id].is_non_essential
            if (stats := self.coordinator.reliability_stats(entity_id, now))[
                "mtbf_hours"
            ]
            is not None
        ]
        if not values:
            return None
        return round(sum(values) / len(values), 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return per-device MTBF breakdown and total event count."""
        now = datetime.now(timezone.utc)
        per_device: dict[str, dict[str, Any]] = {}
        total_events = 0
        ds = self.coordinator.device_states
        for entity_id in self.coordinator.monitored_entities:
            if ds.get(entity_id) and ds[entity_id].is_non_essential:
                continue
            stats = self.coordinator.reliability_stats(entity_id, now)
            per_device[entity_id] = {
                "mtbf_hours": stats["mtbf_hours"],
                "offline_events": stats["offline_events"],
            }
            total_events += stats["offline_events"]
        return {
            "total_offline_events": total_events,
            "per_device": per_device,
        }


class MTTRSensor(DedupCoordinatorSensor):
    """Sensor showing group mean MTTR (minutes) — average outage length."""

    _attr_icon = "mdi:timer-alert-outline"
    _attr_native_unit_of_measurement = "min"
    _attr_device_class = SensorDeviceClass.DURATION
    # native_value rounds to 1 decimal; match it in the frontend (history
    # tooltip, more-info) instead of showing the raw stored float.
    _attr_suggested_display_precision = 1
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # Advanced reliability metric — off by default (see MTBFSensor). Enable it in
    # the entity settings to track mean outage length. Only affects newly
    # registered entities; existing ones keep their current enabled state.
    _attr_entity_registry_enabled_default = False
    # No state_class: changes only on recovery events — see GroupSummarySensor.
    _attr_has_entity_name = True
    # per_device carries mttr_minutes, which drifts as outages complete, so the
    # map differs across ticks. Same load-bearing reasons as MTBFSensor's
    # _unrecorded_attributes: (1) recording it stores a large attributes row per
    # write (#108), and (2) WriteDedupMixin._ea_dedup_attrs excludes these keys
    # from the write-dedup compare so the drift alone no longer re-arms a
    # redundant write. Was missing here (recorded + amplifying); added in 0.8.2.
    #
    # NOTE on a known-benign asymmetry vs MTBFSensor: MTBF's native_value itself
    # drifts every tick (uptime grows), so it keeps re-arming the write and its
    # per_device never freezes. MTTR's native_value is FLAT between recoveries
    # (both terms are recovery-booked). With per_device now stripped from the
    # dedup compare, if a single entity completes an outage but the GROUP MEAN
    # rounds to the same 1-decimal value, the write is skipped and this per_device
    # map can freeze a stale entry on the live state. This is invisible today:
    # nothing reads MTTR.per_device live (the sensor is disabled-by-default
    # diagnostic; the reliability card reads GroupSummarySensor.reliability, which
    # HAS the offline_events signature fold-in). If a consumer of MTTR.per_device
    # ever appears, add an _ea_dedup_attrs override folding an offline_events-only
    # signature, exactly like GroupSummarySensor — do not add it now (YAGNI).
    _unrecorded_attributes = frozenset({"per_device"})

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_mttr"
        self.entity_id = f"sensor.entity_availability_{group_slug}_mttr"
        self._attr_translation_key = "mttr"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> float | None:
        """Return group mean MTTR in minutes (avg over entities with data)."""
        now = datetime.now(timezone.utc)
        ds = self.coordinator.device_states
        values = [
            stats["mttr_minutes"]
            for entity_id in self.coordinator.monitored_entities
            if not ds.get(entity_id) or not ds[entity_id].is_non_essential
            if (stats := self.coordinator.reliability_stats(entity_id, now))[
                "mttr_minutes"
            ]
            is not None
        ]
        if not values:
            return None
        return round(sum(values) / len(values), 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return per-device MTTR breakdown and total event count."""
        now = datetime.now(timezone.utc)
        per_device: dict[str, dict[str, Any]] = {}
        total_events = 0
        ds = self.coordinator.device_states
        for entity_id in self.coordinator.monitored_entities:
            if ds.get(entity_id) and ds[entity_id].is_non_essential:
                continue
            stats = self.coordinator.reliability_stats(entity_id, now)
            per_device[entity_id] = {
                "mttr_minutes": stats["mttr_minutes"],
                "offline_events": stats["offline_events"],
            }
            total_events += stats["offline_events"]
        return {
            "total_offline_events": total_events,
            "per_device": per_device,
        }


class GroupSummarySensor(DedupCoordinatorSensor):
    """Sensor showing total entity count with detailed breakdown in attributes."""

    _attr_icon = "mdi:format-list-group"
    # No state_class: entity count only changes on group edit, so long-term
    # statistics would be constant rows sampled every 5 min. Stays a valid state sensor.
    _attr_has_entity_name = True

    # Large dict/list attrs: live state machine access is fine but no value in
    # recording per-entity snapshots historically. This set is now load-bearing
    # for two concerns: (1) keeping recorder rows small, and (2) the write-dedup
    # comparison (WriteDedupMixin._ea_dedup_attrs excludes exactly these keys).
    # Any volatile attr this sensor emits MUST be listed here — otherwise it
    # advances every tick and re-introduces the per-tick redundant-write
    # amplification (last_seen/signal_levels/battery_levels …) even though the
    # recorder would strip it.
    _unrecorded_attributes = frozenset(
        {
            "display_names",
            "battery_levels",
            "low_battery_entities",
            "signal_levels",
            "signal_units",
            "last_seen",
            "ok_signal_entities",
            "entities",
            "offline_entities",
            "offline_since",
            "suppressed_until",
            "stale_entities",
            "stale_entities_non_essential",
            "poor_signal_entities",
            "poor_signal_entities_non_essential",
            "offline_entities_non_essential",
            "non_essential_entities",
            "entities_collapsed",
            "row_members",
            # Per-entity reliability map (offline_events/mtbf_hours/mttr_minutes +
            # per-window availability %). mtbf/mttr/availability drift every tick,
            # so recording it stores a large row per write; and it must be excluded
            # from the raw write-dedup compare. A compact offline_events-only
            # signature is folded back in via _ea_dedup_attrs so a real outage
            # still triggers a write without per-tick amplification. Added 0.8.2.
            "reliability",
            "reliability_non_essential",
        }
    )

    def _ea_dedup_attrs(self) -> Any:
        """Fold an offline-events signature into the write-dedup compare.

        ``reliability`` is unrecorded (above), so WriteDedupMixin._ea_dedup_attrs
        strips it from the comparison. But native_value is just the entity count
        (flat for hours), so without help the sensor would skip async_write_ha_state
        and freeze a stale reliability map on the live state the card reads — the
        same live-staleness class CombinedGroupSensor._ea_dedup_attrs solves. We
        fold a compact, NON-volatile signature back in: per-entity ``offline_events``
        only (event-driven, monotonic). mtbf_hours/availability % are deliberately
        excluded — they drift every tick and would re-introduce the per-tick write
        amplification (mttr_minutes changes only when an outage is booked, i.e. on a
        recovery, which also moves ``offline_since`` in the transition signature).
        Consequence (accepted): the drifting values on the live state refresh on the
        next real write — any count change, offline event, recovery, suppression or
        entity-list/name/row change — not every tick.
        """
        # Start of a dedup compare = start of an update turn. Drop the attrs memo
        # so this compare and HA's subsequent state read share ONE fresh build
        # (mirrors CombinedGroupSensor._ea_dedup_attrs) and never trust a dict from
        # an earlier turn. The generation key still guards plain external reads.
        self._attrs_cache_key = None
        stored = super()._ea_dedup_attrs()
        # GroupSummarySensor.extra_state_attributes always returns a populated dict,
        # so super() (which passes non-dicts straight through) returns a dict here.
        attrs = self.extra_state_attributes or {}

        def _relsig(key: str) -> tuple:
            m = attrs.get(key) or {}
            return tuple(sorted((eid, r["offline_events"]) for eid, r in m.items()))

        # Fold both the essential and non-essential offline_events signatures in,
        # so a new outage on either tier triggers a write and refreshes the live
        # map the card reads. Drifting mtbf/availability stay out (see above).
        # The entity lists/names/row map change only on a transition or an edit:
        # folded in so a flat-count swap (A goes low-battery as B clears) or a
        # rename still publishes.
        return {
            **stored,
            "_ea_relsig": _relsig("reliability"),
            "_ea_relsig_ne": _relsig("reliability_non_essential"),
            "_ea_statesig": transition_sig(attrs),
            "_ea_rowsig": tuple(
                sorted(
                    (rep, tuple(m))
                    for rep, m in (attrs.get("row_members") or {}).items()
                )
            ),
        }

    def _ea_reset_cache(self) -> None:
        """Also drop the attrs memo so a re-added instance rebuilds from scratch.

        Mirrors CombinedGroupSensor: the base reset clears only the dedup triple,
        leaving the memo populated — on a remove+re-add within one tick (reload) an
        external attrs read before the first coordinator update could otherwise
        serve the stale pre-removal dict.
        """
        super()._ea_reset_cache()
        self._attrs_cache_key = None
        self._attrs_cache = None

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_group_summary"
        self.entity_id = f"sensor.entity_availability_{group_slug}_group_summary"
        self._attr_translation_key = "group_summary"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)
        self._attrs_cache_key: int | None = None
        self._attrs_cache: dict[str, Any] | None = None

    @property
    def native_value(self) -> int:
        """Return total entity count (device-collapsed when active)."""
        return len(self.coordinator.collapsed_entities())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the detailed group breakdown, memoized per collapse generation.

        The build is non-trivial (now includes the per-entity reliability loop:
        reliability_stats + availability_components per monitored entity, routed
        into the essential and non-essential maps in one pass), and HA reads this
        property more than once per turn (the write-dedup compare, then the actual
        state write). Cache on the collapse generation so one tick does at most one
        build; _ea_dedup_attrs drops the key at the start of a dedup turn so the
        compare and the following read always share a fresh build.
        """
        gen = self.coordinator.collapse_generation
        if self._attrs_cache_key == gen and self._attrs_cache is not None:
            return self._attrs_cache
        attrs = self._build_extra_state_attributes()
        self._attrs_cache_key = gen
        self._attrs_cache = attrs
        return attrs

    def _build_extra_state_attributes(self) -> dict[str, Any]:
        """Build the detailed group breakdown.

        When device-collapse is active, every count/list below is computed over
        collapsed device representatives (via the coordinator's collapse-aware
        helpers), so counts == rows the card renders. When inactive, the helpers
        return per-entity values — identical to the previous behavior.
        """
        states = self.coordinator.device_states
        coord = self.coordinator
        # Collapsed membership (one representative per device-key when active).
        # This is the row source the card renders; counts are filters over it.
        collapsed = coord.collapsed_entities()
        total = len(collapsed)

        def _match(pred) -> list[str]:
            return [d.entity_id for d in coord.representative_states_matching(pred)]

        offline_ids = _match(
            lambda d: d.is_offline and not d.is_suppressed and not d.is_non_essential
        )
        offline = len(offline_ids)
        suppressed = len(_match(lambda d: d.is_suppressed and not d.is_non_essential))
        non_essential_entities = _match(lambda d: d.is_non_essential)
        non_essential_suppressed = len(
            _match(lambda d: d.is_non_essential and d.is_suppressed)
        )
        non_essential = len(non_essential_entities)
        offline_entities_non_essential = _match(
            lambda d: d.is_non_essential and d.is_offline and not d.is_suppressed
        )
        non_essential_offline = len(offline_entities_non_essential)
        if coord.collapse_active:
            # With collapse a device can have both a suppressed and an unsuppressed
            # sibling under one key, landing it in two buckets — subtraction would
            # undercount online. Count online representatives explicitly instead.
            non_essential_online = len(
                _match(
                    lambda d: (
                        d.is_non_essential and not d.is_offline and not d.is_suppressed
                    )
                )
            )
            online = len(
                _match(
                    lambda d: (
                        not d.is_offline
                        and not d.is_suppressed
                        and not d.is_non_essential
                    )
                )
            )
        else:
            # Per-entity path unchanged: subtraction treats an entity with no
            # DeviceState yet (not processed) as online, matching prior behavior.
            non_essential_online = (
                non_essential - non_essential_offline - non_essential_suppressed
            )
            online = total - offline - suppressed - non_essential

        battery_map = self.coordinator.entry.data.get(CONF_BATTERY_ENTITY_MAP, {})
        if battery_map:
            battery_powered = sum(1 for v in battery_map.values() if v)
        else:
            battery_powered = len(
                _match(lambda d: d.battery_level is not None and not d.is_suppressed)
            )

        low_battery_entities = _match(
            lambda d: (
                d.is_low_battery
                and not d.is_suppressed
                and not d.is_offline
                and not d.is_non_essential
            )
        )
        low_battery = len(low_battery_entities)
        low_battery_non_essential = len(
            _match(
                lambda d: (
                    d.is_non_essential and d.is_low_battery and not d.is_suppressed
                )
            )
        )

        use_device_names = self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False)
        battery_enabled = self.coordinator.entry.data.get(CONF_BATTERY_THRESHOLD, 0) > 0
        staleness_enabled = self.coordinator._staleness_threshold > 0
        signal_enabled = self.coordinator._signal_enabled
        essential = total - non_essential
        poor_signal_ids = (
            self.coordinator._poor_signal_entity_ids() if signal_enabled else []
        )
        poor_signal_ne_ids = (
            self.coordinator._poor_signal_ne_entity_ids() if signal_enabled else []
        )
        ok_signal_ids = (
            self.coordinator._ok_signal_entity_ids() if signal_enabled else []
        )
        stale_ids = _match(
            lambda d: (
                d.is_stale
                and not d.is_suppressed
                and not d.is_non_essential
                and not d.is_offline
            )
        )
        stale_ne_ids = _match(
            lambda d: (
                d.is_stale
                and not d.is_suppressed
                and d.is_non_essential
                and not d.is_offline
            )
        )
        # Per-entity reliability maps for the companion reliability card. Reuses
        # the ungated coordinator.reliability_stats() + availability_components()/
        # _pct so the numbers are identical to the dedicated sensors (no new
        # computation). `reliability` holds ESSENTIAL entities (same membership as
        # the MTBF/MTTR sensors: exclude non-essential, include suppressed).
        # `reliability_non_essential` holds the NON-ESSENTIAL entities in the same
        # shape, for the card's opt-in NE section — the data already exists
        # (reliability_stats doesn't gate on NE); this is pure exposure.
        rel_now = datetime.now(timezone.utc)
        avail_now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        windows = coord.entry.data.get(
            CONF_AVAILABILITY_WINDOWS, DEFAULT_AVAILABILITY_WINDOWS
        )
        avail_storage = coord.availability_storage

        def _rel_entry(eid: str) -> dict[str, Any]:
            stats = coord.reliability_stats(eid, rel_now)
            return {
                "offline_events": stats["offline_events"],
                "mtbf_hours": stats["mtbf_hours"],
                "mttr_minutes": stats["mttr_minutes"],
                "availability": {
                    w: _availability_pct(
                        avail_storage.availability_components(eid, w, avail_now)
                    )
                    for w in windows
                },
            }

        reliability: dict[str, dict[str, Any]] = {}
        reliability_non_essential: dict[str, dict[str, Any]] = {}
        for eid in coord.monitored_entities:
            d = states.get(eid)
            if d and d.is_non_essential:
                reliability_non_essential[eid] = _rel_entry(eid)
            else:
                reliability[eid] = _rel_entry(eid)
        return {
            "entry_id": self.coordinator.entry.entry_id,
            "total_entities": total,
            "essential": essential,
            "online": online,
            "offline": offline,
            "offline_entities": offline_ids,
            "suppressed": suppressed,
            "non_essential": non_essential,
            "non_essential_online": non_essential_online,
            "non_essential_offline": non_essential_offline,
            "non_essential_suppressed": non_essential_suppressed,
            "non_essential_entities": non_essential_entities,
            "offline_entities_non_essential": offline_entities_non_essential,
            "battery_powered": battery_powered,
            "battery_enabled": battery_enabled,
            "staleness_enabled": staleness_enabled,
            "signal_enabled": signal_enabled,
            "low_battery": low_battery,
            "low_battery_non_essential": low_battery_non_essential,
            "low_battery_entities": low_battery_entities,
            "stale": len(stale_ids),
            "stale_non_essential": len(stale_ne_ids),
            "poor_signal": len(poor_signal_ids),
            "poor_signal_non_essential": len(poor_signal_ne_ids),
            "entities": list(self.coordinator.monitored_entities),
            "entities_collapsed": collapsed,
            "row_members": self.coordinator.collapsed_member_map(),
            "reliability": reliability,
            "reliability_non_essential": reliability_non_essential,
            "display_names": {
                eid: _resolve_display_name(self.hass, eid, use_device_names)
                for eid in self.coordinator.monitored_entities
            },
            "battery_levels": {
                eid: d.battery_level
                for eid, d in states.items()
                if d.battery_level is not None
            },
            "signal_levels": {
                eid: d.signal_level
                for eid, d in states.items()
                if signal_enabled and d.signal_level is not None
            },
            "signal_units": {
                eid: d.signal_unit
                for eid, d in states.items()
                if signal_enabled and d.signal_unit is not None
            },
            "poor_signal_entities": poor_signal_ids,
            "poor_signal_entities_non_essential": poor_signal_ne_ids,
            "ok_signal_entities": ok_signal_ids,
            "suppressed_until": {
                eid: d.suppress_until.isoformat()
                if d.suppress_until is not None
                else None
                for eid, d in states.items()
                if d.is_suppressed
            },
            "stale_entities": stale_ids,
            "stale_entities_non_essential": stale_ne_ids,
            "offline_since": {
                eid: d.offline_since.isoformat()
                for eid, d in states.items()
                if d.offline_since is not None
            },
            "last_seen": {
                # DeviceState only tracks `last_changed` (the coordinator reads
                # `last_updated` directly off the live HA State object for the
                # staleness calculation itself, but never persists it here) —
                # so `use_last_updated` does not apply to this attribute.
                eid: d.last_changed.isoformat()
                for eid, d in states.items()
                if d.last_changed is not None
            },
        }


class RecentlyOfflineSensor(DedupCoordinatorSensor):
    """Sensor showing entities that went offline within the recovery window."""

    _attr_icon = "mdi:lan-disconnect"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_recently_offline"
        self.entity_id = f"sensor.entity_availability_{group_slug}_recently_offline"
        self._attr_translation_key = "recently_offline"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)
        self._cached_devices: list = []

    def _window_seconds(self) -> float:
        return self.coordinator.recovery_window_minutes * 60

    def _refresh_cache(self) -> list:
        """Compute and return offline devices whose offline event is within the recovery window.

        Device-collapsed when active (one representative per device) and sorted by
        display name so the joined state string is deterministic — same collapse and
        ordering contract as the offline/low-battery sensors.
        """
        now = datetime.now(timezone.utc)
        cutoff = self._window_seconds()
        use_device_names = self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False)
        self._cached_devices = sorted(
            self.coordinator.representative_states_matching(
                lambda d: (
                    d.is_offline
                    and not d.is_suppressed
                    and not d.is_non_essential
                    and d.recently_offline_at is not None
                    and (now - d.recently_offline_at).total_seconds() <= cutoff
                )
            ),
            key=lambda d: (
                _resolve_display_name(
                    self.hass, d.entity_id, use_device_names
                ).casefold(),
                d.entity_id,
            ),
        )
        _LOGGER.debug(
            "[%s] RecentlyOfflineSensor cache refreshed: %d device(s) within %ss window",
            self.entity_id,
            len(self._cached_devices),
            cutoff,
        )
        return self._cached_devices

    @property
    def native_value(self) -> str:
        """Return comma-separated friendly names of recently offline entities."""
        devices = self._refresh_cache()
        use_device_names = self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False)
        return render_name_list(
            [
                _resolve_display_name(self.hass, d.entity_id, use_device_names)
                for d in devices
            ],
            MAX_STATE_LENGTH,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return list of entity IDs that recently went offline."""
        devices = self._cached_devices
        return {
            "entities": [d.entity_id for d in devices],
            "count": len(devices),
            "window_minutes": self.coordinator.recovery_window_minutes,
        }


class RecentlyRecoveredSensor(DedupCoordinatorSensor):
    """Sensor showing entities that recovered from offline within the recovery window."""

    _attr_icon = "mdi:lan-connect"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_recently_recovered"
        self.entity_id = f"sensor.entity_availability_{group_slug}_recently_recovered"
        self._attr_translation_key = "recently_recovered"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)
        self._cached_devices: list = []

    def _window_seconds(self) -> float:
        return self.coordinator.recovery_window_minutes * 60

    def _refresh_cache(self) -> list:
        """Compute and return online devices whose recovery event is within the recovery window.

        Device-collapsed when active (one representative per device) and sorted by
        display name so the joined state string is deterministic — same collapse and
        ordering contract as the offline/low-battery sensors.
        """
        now = datetime.now(timezone.utc)
        cutoff = self._window_seconds()
        use_device_names = self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False)
        self._cached_devices = sorted(
            self.coordinator.representative_states_matching(
                lambda d: (
                    not d.is_offline
                    and not d.is_suppressed
                    and not d.is_non_essential
                    and d.last_recovery is not None
                    and (now - d.last_recovery).total_seconds() <= cutoff
                )
            ),
            key=lambda d: (
                _resolve_display_name(
                    self.hass, d.entity_id, use_device_names
                ).casefold(),
                d.entity_id,
            ),
        )
        _LOGGER.debug(
            "[%s] RecentlyRecoveredSensor cache refreshed: %d device(s) within %ss window",
            self.entity_id,
            len(self._cached_devices),
            cutoff,
        )
        return self._cached_devices

    @property
    def native_value(self) -> str:
        """Return comma-separated friendly names of recently recovered entities."""
        devices = self._refresh_cache()
        use_device_names = self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False)
        return render_name_list(
            [
                _resolve_display_name(self.hass, d.entity_id, use_device_names)
                for d in devices
            ],
            MAX_STATE_LENGTH,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return list of entity IDs that recently recovered."""
        devices = self._cached_devices
        return {
            "entities": [d.entity_id for d in devices],
            "count": len(devices),
            "window_minutes": self.coordinator.recovery_window_minutes,
        }


class AffectedAreasCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of unique areas with offline entities.

    NOTE: Affected-areas sensors are intentionally NOT device-collapsed. Two
    entities of the same physical device share an area, so collapsing never
    changes the set of affected areas — collapsing here would be a no-op.
    """

    _attr_icon = "mdi:home-alert"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_affected_areas_count"
        self.entity_id = f"sensor.entity_availability_{group_slug}_affected_areas_count"
        self._attr_translation_key = "affected_areas_count"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        areas = {
            resolve_area_name(self.hass, d.entity_id) or NO_AREA_SENTINEL
            for d in self.coordinator.device_states.values()
            if d.is_offline and not d.is_suppressed and not d.is_non_essential
        }
        return len(areas)


class AffectedAreasSensor(DedupCoordinatorSensor):
    """Sensor showing sorted comma-separated list of areas with offline entities."""

    _attr_icon = "mdi:home-group"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_affected_areas"
        self.entity_id = f"sensor.entity_availability_{group_slug}_affected_areas"
        self._attr_translation_key = "affected_areas"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)
        self._cached_areas: list[str] = []
        self._cached_unassigned: list[str] = []

    def _refresh_cache(self) -> list[str]:
        areas: set[str] = set()
        unassigned: list[str] = []
        for d in self.coordinator.device_states.values():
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
        if len(result) > MAX_STATE_LENGTH - 3:
            result = result[: MAX_STATE_LENGTH - 3] + "..."
        return result

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "areas": self._cached_areas,
            "count": len(self._cached_areas),
            "unassigned_entities": self._cached_unassigned,
        }


class AffectedAreasRecentlyOfflineSensor(DedupCoordinatorSensor):
    """Sensor showing areas where an entity went offline within the recovery window."""

    _attr_icon = "mdi:home-clock"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_affected_areas_recently_offline"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_affected_areas_recently_offline"
        )
        self._attr_translation_key = "affected_areas_recently_offline"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)
        self._cached_areas: list[str] = []

    def _refresh_cache(self) -> list[str]:
        now = datetime.now(timezone.utc)
        cutoff = self.coordinator.recovery_window_minutes * 60
        areas: set[str] = set()
        for d in self.coordinator.device_states.values():
            if (
                d.is_offline
                and not d.is_suppressed
                and not d.is_non_essential
                and d.recently_offline_at is not None
                and (now - d.recently_offline_at).total_seconds() <= cutoff
            ):
                area = resolve_area_name(self.hass, d.entity_id)
                areas.add(area if area else NO_AREA_SENTINEL)
        self._cached_areas = sorted(areas)
        return self._cached_areas

    @property
    def native_value(self) -> str:
        areas = self._refresh_cache()
        if not areas:
            return "None"
        result = ", ".join(areas)
        if len(result) > MAX_STATE_LENGTH - 3:
            result = result[: MAX_STATE_LENGTH - 3] + "..."
        return result

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        areas = self._refresh_cache()
        return {
            "areas": areas,
            "count": len(areas),
            "window_minutes": self.coordinator.recovery_window_minutes,
        }


class AffectedAreasRecentlyRecoveredSensor(DedupCoordinatorSensor):
    """Sensor showing areas where all entities recovered within the recovery window."""

    _attr_icon = "mdi:home-heart"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_affected_areas_recently_recovered"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_affected_areas_recently_recovered"
        )
        self._attr_translation_key = "affected_areas_recently_recovered"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)
        self._cached_areas: list[str] = []

    def _refresh_cache(self) -> list[str]:
        now = datetime.now(timezone.utc)
        cutoff = self.coordinator.recovery_window_minutes * 60

        # Build area → list[DeviceState] for non-suppressed, non-essential devices
        area_devices: dict[str, list] = {}
        for d in self.coordinator.device_states.values():
            if d.is_suppressed or d.is_non_essential:
                continue
            area = resolve_area_name(self.hass, d.entity_id) or NO_AREA_SENTINEL
            area_devices.setdefault(area, []).append(d)

        recovered: list[str] = []
        for area, devices in area_devices.items():
            # All devices in this area must be online
            if any(d.is_offline for d in devices):
                continue
            # At least one must have recovered within the window
            if any(
                d.last_recovery is not None
                and (now - d.last_recovery).total_seconds() <= cutoff
                for d in devices
            ):
                recovered.append(area)

        self._cached_areas = sorted(recovered)
        return self._cached_areas

    @property
    def native_value(self) -> str:
        areas = self._refresh_cache()
        if not areas:
            return "None"
        result = ", ".join(areas)
        if len(result) > MAX_STATE_LENGTH - 3:
            result = result[: MAX_STATE_LENGTH - 3] + "..."
        return result

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        areas = self._refresh_cache()
        return {
            "areas": areas,
            "count": len(areas),
            "window_minutes": self.coordinator.recovery_window_minutes,
        }


class PoorSignalSensor(DedupCoordinatorSensor):
    """Sensor listing essential devices with poor signal strength."""

    _attr_icon = "mdi:signal-off"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_poor_signal"
        self.entity_id = f"sensor.entity_availability_{group_slug}_poor_signal"
        self._attr_translation_key = "poor_signal"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> str:
        use_device_names = self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False)
        states = self.coordinator.device_states
        poor = [
            _format_poor_signal_device(self.hass, states[eid], use_device_names)
            for eid in self.coordinator._poor_signal_entity_ids()
            if eid in states
        ]
        return render_name_list(poor, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        states = self.coordinator.device_states
        devices = {
            eid: {
                "signal_level": states[eid].signal_level,
                "signal_quality": states[eid].signal_quality,
            }
            for eid in self.coordinator._poor_signal_entity_ids()
            if eid in states
        }
        return {"devices": devices, "count": len(devices)}


class PoorSignalCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of essential devices with poor signal strength."""

    _attr_icon = "mdi:signal-off"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_poor_signal_count"
        self.entity_id = f"sensor.entity_availability_{group_slug}_poor_signal_count"
        self._attr_translation_key = "poor_signal_count"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        return len(self.coordinator._poor_signal_entity_ids())


class NonEssentialPoorSignalSensor(DedupCoordinatorSensor):
    """Sensor listing non-essential devices with poor signal strength."""

    _attr_icon = "mdi:signal-off"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_poor_signal_non_essential"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_poor_signal_non_essential"
        )
        self._attr_translation_key = "poor_signal_non_essential"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> str:
        use_device_names = self.coordinator.entry.data.get(CONF_USE_DEVICE_NAMES, False)
        states = self.coordinator.device_states
        poor = [
            _format_poor_signal_device(self.hass, states[eid], use_device_names)
            for eid in self.coordinator._poor_signal_ne_entity_ids()
            if eid in states
        ]
        return render_name_list(poor, MAX_STATE_LENGTH)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        states = self.coordinator.device_states
        devices = {
            eid: {
                "signal_level": states[eid].signal_level,
                "signal_quality": states[eid].signal_quality,
            }
            for eid in self.coordinator._poor_signal_ne_entity_ids()
            if eid in states
        }
        return {"devices": devices, "count": len(devices)}


class NonEssentialPoorSignalCountSensor(DedupCoordinatorSensor):
    """Sensor showing count of non-essential devices with poor signal strength."""

    _attr_icon = "mdi:signal-off"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EntityAvailabilityCoordinator,
        group_name: str,
        group_slug: str,
        entry_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_poor_signal_count_non_essential"
        self.entity_id = (
            f"sensor.entity_availability_{group_slug}_poor_signal_count_non_essential"
        )
        self._attr_translation_key = "poor_signal_count_non_essential"
        self._attr_device_info = _device_info(entry_id, group_slug, group_name)

    @property
    def native_value(self) -> int:
        return len(self.coordinator._poor_signal_ne_entity_ids())
