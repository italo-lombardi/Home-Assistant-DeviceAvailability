"""Combined group binary sensor for Entity Availability."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .combined_sensor import (
    CombinedSensorBase,
    CombinedSubscriptionMixin,
    _apply_ne_override,
)
from .const import (
    CONF_COMBINED_GROUPS,
    CONF_COMBINED_GROUPS_OVERRIDES,
    CONF_GROUP_NAME,
    DOMAIN,
    NE_OVERRIDE_KEEP,
)
from .write_dedup import WriteDedupMixin


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up combined group binary sensors."""
    group_name = entry.data[CONF_GROUP_NAME]
    group_slug = re.sub(r"[^a-z0-9_]+", "_", group_name.lower()).strip("_")
    if not group_slug:
        group_slug = entry.entry_id[:8].lower()
    combined_entry_ids: list[str] = entry.data.get(CONF_COMBINED_GROUPS, [])
    ne_overrides: dict[str, str] = entry.data.get(CONF_COMBINED_GROUPS_OVERRIDES, {})

    async_add_entities(
        [
            CombinedGroupAnyOfflineBinarySensor(
                hass, entry, group_name, group_slug, combined_entry_ids, ne_overrides
            )
        ]
    )


class CombinedGroupAnyOfflineBinarySensor(
    CombinedSubscriptionMixin, WriteDedupMixin, BinarySensorEntity
):
    """Binary sensor: ON when any entity across included groups is offline."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_icon = "mdi:alert"
    _attr_has_entity_name = True
    _attr_should_poll = False

    def _ea_current_value(self) -> Any:
        return self.is_on

    # Reuse the combined sensors' shared, collapsed device map so these attrs
    # match the combined offline_count sensor (one row per collapsed device).
    _dm_store = CombinedSensorBase._dm_store
    _build_device_map = CombinedSensorBase._build_device_map
    _device_map_cached = CombinedSensorBase._device_map_cached
    _device_map_of = CombinedSensorBase._device_map_of
    _collapsed_match = CombinedSensorBase.__dict__["_collapsed_match"]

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
        self._combined_entry_ids = combined_entry_ids
        self._ne_overrides: dict[str, str] = ne_overrides or {}
        self._dm_full_cache: tuple[dict, dict, dict] | None = None
        self._dm_rk_groups: dict[str, set[str]] = {}
        self._attr_unique_id = f"{entry.entry_id}_combined_any_offline"
        self.entity_id = (
            f"binary_sensor.entity_availability_combined_{group_slug}_any_offline"
        )
        self._attr_translation_key = "combined_any_offline"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"Entity Availability - [Combined] {group_name}",
            manufacturer="Entity Availability",
            entry_type=DeviceEntryType.SERVICE,
        )
        self._init_subscriptions()

    async def async_added_to_hass(self) -> None:
        """Subscribe to all included coordinators."""
        await super().async_added_to_hass()
        self._subscribe_members()

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from coordinators."""
        self._unsubscribe_all()
        self._ea_reset_cache()
        await super().async_will_remove_from_hass()

    @property
    def available(self) -> bool:
        """Return False when all source coordinators have been unloaded."""
        return len(self._active_coordinators()) > 0

    @property
    def is_on(self) -> bool:
        """Return True if any non-suppressed, non-essential entity across all groups is offline."""
        for coord in self._active_coordinators():
            ne_mode = self._ne_overrides.get(coord.entry.entry_id, NE_OVERRIDE_KEEP)
            for device_raw in coord.device_states.values():
                device = _apply_ne_override(device_raw, ne_mode)
                if (
                    not device.is_suppressed
                    and not device.is_non_essential
                    and device.is_offline
                ):
                    return True
        return False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return offline entity details across all groups."""
        # Same collapsed rows + entity_id dedup as the combined offline_count.
        merged, rep_of, _ = self._device_map_cached(self._active_coordinators())
        rows = self._collapsed_match(
            merged,
            rep_of,
            lambda d: d.is_offline and not d.is_suppressed and not d.is_non_essential,
        )
        offline_entities = list(dict.fromkeys(merged[rk].entity_id for rk in rows))
        return {
            "offline_entities": offline_entities,
            "offline_count": len(offline_entities),
        }
