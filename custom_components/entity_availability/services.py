"""Services for Entity Availability."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv

from .const import (
    CONF_COMBINED_GROUPS,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    SERVICE_RESET_STATISTICS,
)
from .coordinator import EntityAvailabilityCoordinator

_LOGGER = logging.getLogger(__name__)

SERVICE_SUPPRESS = "suppress"
SERVICE_SUPPRESS_INDEFINITELY = "suppress_indefinitely"
SERVICE_UNSUPPRESS = "unsuppress"

ATTR_ENTITY_ID = "entity_id"
ATTR_GROUP = "group"
ATTR_DURATION = "duration"

SUPPRESS_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_GROUP): cv.string,
        vol.Optional(ATTR_DURATION, default=60): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=10080)
        ),
    }
)

UNSUPPRESS_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_GROUP): cv.string,
    }
)

SUPPRESS_INDEFINITELY_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_GROUP): cv.string,
    }
)

RESET_STATISTICS_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_GROUP): cv.string,
    }
)


async def async_setup_services(hass: HomeAssistant) -> None:
    """Set up services for Entity Availability."""

    if hass.services.has_service(DOMAIN, SERVICE_SUPPRESS):
        return

    def _slug(name: str) -> str:
        return re.sub(r"\s+", "_", name.lower())

    def _combined_members(group: str) -> list[str]:
        """Member entry ids when `group` is a combined entry's id, name or slug."""
        entry = hass.config_entries.async_get_entry(group)
        candidates = (
            [entry]
            if entry is not None
            else [
                e
                for e in hass.config_entries.async_entries(DOMAIN)
                if _slug(e.data.get(CONF_GROUP_NAME, "")) == _slug(group)
            ]
        )
        for e in candidates:
            if (
                e.domain == DOMAIN
                and e.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_COMBINED
            ):
                return list(e.data.get(CONF_COMBINED_GROUPS, []))
        return []

    def _direct_match(coordinator: EntityAvailabilityCoordinator, group: str) -> bool:
        return coordinator.entry.entry_id == group or _slug(
            coordinator.group_name
        ) == _slug(group)

    def _matches_group(coordinator: EntityAvailabilityCoordinator, group: str) -> bool:
        """Entry id / name / slug match; a combined group's members only when no
        regular group matches `group` (a regular group of that name wins)."""
        if _direct_match(coordinator, group):
            return True
        if coordinator.entry.entry_id not in _combined_members(group):
            return False
        return not any(
            _direct_match(c, group)
            for c in hass.data.get(DOMAIN, {}).values()
            if isinstance(c, EntityAvailabilityCoordinator)
        )

    def _find_coordinators(group: str) -> list[EntityAvailabilityCoordinator]:
        """Coordinators a `group` target resolves to.

        A regular group matched by entry id, name or slug wins (two sharing a
        slug: the first one). Otherwise a combined group's entry id (what the UI
        picker passes), name or slug resolves to every loaded member group.
        """
        coords = [
            c
            for c in hass.data.get(DOMAIN, {}).values()
            if isinstance(c, EntityAvailabilityCoordinator)
        ]
        direct = next((c for c in coords if _direct_match(c, group)), None)
        if direct is not None:
            return [direct]
        members = _combined_members(group)
        return [c for c in coords if c.entry.entry_id in members]

    async def handle_suppress(call: ServiceCall) -> None:
        """Handle suppress service call."""
        entity_id = call.data.get(ATTR_ENTITY_ID)
        group = call.data.get(ATTR_GROUP)
        duration_minutes = call.data[ATTR_DURATION]
        until = datetime.now(timezone.utc) + timedelta(minutes=duration_minutes)

        if not entity_id and not group:
            _LOGGER.warning("Either entity_id or group must be provided")
            return

        if group and not entity_id:
            # Suppress all entities in the named group
            coordinators = _find_coordinators(group)
            for coordinator in coordinators:
                for eid in coordinator.monitored_entities:
                    coordinator.suppress_entity(eid, until)
                coordinator.async_set_updated_data(coordinator.data)
                _LOGGER.info(
                    "Suppressed all entities in group '%s' until %s",
                    coordinator.group_name,
                    until.isoformat(),
                )
            if not coordinators:
                _LOGGER.warning("Group '%s' not found", group)
            return

        found = False
        for coordinator in hass.data.get(DOMAIN, {}).values():
            if not isinstance(coordinator, EntityAvailabilityCoordinator):
                continue
            if group and not _matches_group(coordinator, group):
                continue
            if entity_id in coordinator.monitored_entities:
                coordinator.suppress_entity(entity_id, until)
                coordinator.async_set_updated_data(coordinator.data)
                _LOGGER.info("Suppressed %s until %s", entity_id, until.isoformat())
                found = True

        if not found:
            if group:
                _LOGGER.warning("Entity %s not found in group %s", entity_id, group)
            else:
                _LOGGER.warning("Entity %s not found in any monitored group", entity_id)

    async def handle_suppress_indefinitely(call: ServiceCall) -> None:
        """Handle suppress_indefinitely service call."""
        entity_id = call.data.get(ATTR_ENTITY_ID)
        group = call.data.get(ATTR_GROUP)

        if not entity_id and not group:
            _LOGGER.warning("Either entity_id or group must be provided")
            return

        if group and not entity_id:
            coordinators = _find_coordinators(group)
            for coordinator in coordinators:
                for eid in coordinator.monitored_entities:
                    coordinator.suppress_entity(eid, until=None)
                coordinator.async_set_updated_data(coordinator.data)
                _LOGGER.info(
                    "Suppressed all entities in group '%s' indefinitely",
                    coordinator.group_name,
                )
            if not coordinators:
                _LOGGER.warning("Group '%s' not found", group)
            return

        found = False
        for coordinator in hass.data.get(DOMAIN, {}).values():
            if not isinstance(coordinator, EntityAvailabilityCoordinator):
                continue
            if group and not _matches_group(coordinator, group):
                continue
            if entity_id in coordinator.monitored_entities:
                coordinator.suppress_entity(entity_id, until=None)
                coordinator.async_set_updated_data(coordinator.data)
                _LOGGER.info("Suppressed %s indefinitely", entity_id)
                found = True

        if not found:
            if group:
                _LOGGER.warning("Entity %s not found in group %s", entity_id, group)
            else:
                _LOGGER.warning("Entity %s not found in any monitored group", entity_id)

    async def handle_unsuppress(call: ServiceCall) -> None:
        """Handle unsuppress service call."""
        entity_id = call.data.get(ATTR_ENTITY_ID)
        group = call.data.get(ATTR_GROUP)

        if not entity_id and not group:
            _LOGGER.warning("Either entity_id or group must be provided")
            return

        if group and not entity_id:
            # Unsuppress all entities in the named group
            coordinators = _find_coordinators(group)
            for coordinator in coordinators:
                for eid in coordinator.monitored_entities:
                    coordinator.unsuppress_entity(eid)
                coordinator.async_set_updated_data(coordinator.data)
                _LOGGER.info(
                    "Unsuppressed all entities in group '%s'", coordinator.group_name
                )
            if not coordinators:
                _LOGGER.warning("Group '%s' not found", group)
            return

        found = False
        for coordinator in hass.data.get(DOMAIN, {}).values():
            if not isinstance(coordinator, EntityAvailabilityCoordinator):
                continue
            if group and not _matches_group(coordinator, group):
                continue
            if entity_id in coordinator.monitored_entities:
                coordinator.unsuppress_entity(entity_id)
                coordinator.async_set_updated_data(coordinator.data)
                _LOGGER.info("Unsuppressed %s", entity_id)
                found = True

        if not found:
            if group:
                _LOGGER.warning("Entity %s not found in group %s", entity_id, group)
            else:
                _LOGGER.warning("Entity %s not found in any monitored group", entity_id)

    async def handle_reset_statistics(call: ServiceCall) -> None:
        """Handle reset_statistics service call."""
        entity_id = call.data.get(ATTR_ENTITY_ID)
        group = call.data.get(ATTR_GROUP)

        if not entity_id and not group:
            _LOGGER.warning("Either entity_id or group must be provided")
            return

        if group and not entity_id:
            # Reset every entity in the named group
            coordinators = _find_coordinators(group)
            for coordinator in coordinators:
                coordinator.reset_statistics(None)
                _LOGGER.info(
                    "Reset statistics for all entities in group '%s'",
                    coordinator.group_name,
                )
            if not coordinators:
                _LOGGER.warning("Group '%s' not found", group)
            return

        found = False
        for coordinator in hass.data.get(DOMAIN, {}).values():
            if not isinstance(coordinator, EntityAvailabilityCoordinator):
                continue
            if group and not _matches_group(coordinator, group):
                continue
            if entity_id in coordinator.monitored_entities:
                coordinator.reset_statistics([entity_id])
                _LOGGER.info("Reset statistics for %s", entity_id)
                found = True

        if not found:
            if group:
                _LOGGER.warning("Entity %s not found in group %s", entity_id, group)
            else:
                _LOGGER.warning("Entity %s not found in any monitored group", entity_id)

    hass.services.async_register(
        DOMAIN, SERVICE_SUPPRESS, handle_suppress, schema=SUPPRESS_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SUPPRESS_INDEFINITELY,
        handle_suppress_indefinitely,
        schema=SUPPRESS_INDEFINITELY_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_UNSUPPRESS, handle_unsuppress, schema=UNSUPPRESS_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_RESET_STATISTICS,
        handle_reset_statistics,
        schema=RESET_STATISTICS_SCHEMA,
    )


@callback
def async_unload_services(hass: HomeAssistant) -> None:
    """Remove services when the last config entry is unloaded."""
    hass.services.async_remove(DOMAIN, SERVICE_SUPPRESS)
    hass.services.async_remove(DOMAIN, SERVICE_SUPPRESS_INDEFINITELY)
    hass.services.async_remove(DOMAIN, SERVICE_UNSUPPRESS)
    hass.services.async_remove(DOMAIN, SERVICE_RESET_STATISTICS)
