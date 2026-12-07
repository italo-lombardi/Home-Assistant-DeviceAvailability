"""The Entity Availability integration."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.resources import ResourceStorageCollection
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import (
    CONF_COMBINED_GROUPS,
    CONF_COMBINED_GROUPS_OVERRIDES,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    DM_CACHE_PREFIX,
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    ENTRY_TYPE_GROUP,
    ENTRY_TYPE_LABEL,
    SIGNAL_MEMBER_CHANGED,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
)
from .coordinator import EntityAvailabilityCoordinator
from .helpers import clear_name_cache, init_name_cache
from .services import async_setup_services, async_unload_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

CARD_FILENAME = "entity-availability-card.js"
CARD_URL = f"/entity_availability/{CARD_FILENAME}"
_CARD_INSTALLED_KEY = "_card_installed"


def _get_version() -> str:
    """Get cache-bust key: version + card JS content hash.

    Including a hash of the card JS ensures the Lovelace resource URL changes
    whenever the JS file is updated, even when the integration version stays the same.
    This forces browsers to fetch the new file instead of serving a cached copy.
    """
    import hashlib

    manifest = Path(__file__).parent / "manifest.json"
    version = "0.0.0"
    with manifest.open() as f:
        version = json.load(f).get("version", "0.0.0")

    card = Path(__file__).parent / "frontend" / CARD_FILENAME
    if card.exists():
        md5 = hashlib.md5(card.read_bytes(), usedforsecurity=False).hexdigest()[:8]
        return f"{version}-{md5}"
    return version


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Entity Availability integration."""
    await _async_purge_orphaned_storage(hass)

    # Shared name-resolution cache + its invalidation. resolve_area_name /
    # resolve_display_name walk the entity→device→area registries on every call,
    # and the same entity_ids are re-resolved many times per tick across every
    # group's sensors — the cost scales with entity count, so it bites large
    # installs hardest. Cache the registry-derived results once per registry-
    # stable window, shared across all EA sensors, and clear wholesale on any
    # registry edit (rare). Registered once at integration setup — NOT per
    # coordinator — so one listener set covers every group.
    init_name_cache(hass)

    @callback
    def _on_registry_update(_event) -> None:
        clear_name_cache(hass)

    for signal in (
        er.EVENT_ENTITY_REGISTRY_UPDATED,
        dr.EVENT_DEVICE_REGISTRY_UPDATED,
        ar.EVENT_AREA_REGISTRY_UPDATED,
    ):
        hass.bus.async_listen(signal, _on_registry_update)

    return True


async def _async_purge_orphaned_storage(hass: HomeAssistant) -> None:
    """Delete .storage files for entry IDs that no longer exist.

    Versions before async_remove_entry was added left storage files behind on
    entry deletion. This one-shot scan on integration load cleans them up.
    """
    storage_dir = Path(hass.config.path(".storage"))
    known_ids = {e.entry_id for e in hass.config_entries.async_entries(DOMAIN)}
    file_prefix = f"{STORAGE_KEY_PREFIX}_"

    def _scan() -> list[Path]:
        if not storage_dir.is_dir():
            return []
        return [
            p
            for p in storage_dir.iterdir()
            if p.name.startswith(file_prefix)
            and p.name[len(file_prefix) :] not in known_ids
        ]

    orphans = await hass.async_add_executor_job(_scan)
    for path in orphans:
        try:
            await hass.async_add_executor_job(path.unlink, True)
            _LOGGER.info("Removed orphaned storage file %s", path.name)
        except OSError as err:
            _LOGGER.warning(
                "Could not remove orphaned storage file %s: %s", path.name, err
            )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Entity Availability from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_COMBINED:
        # Per-combined-entry shared device-map cache. One collapsed map is built
        # per tick and shared across this group's ~15 sensors instead of each
        # rebuilding it. Scoped to THIS entry (dies on unload below) so a reload
        # cannot serve a stale map under a recurring (entry_ids, generations=0)
        # key — config + ne_overrides are frozen for the store's lifetime because
        # any change destroys the store (reload); only device_states mutate
        # in-life and collapse_generation covers that in the key.
        store_key = f"{DM_CACHE_PREFIX}{entry.entry_id}"
        hass.data[DOMAIN][store_key] = {}

        @callback
        def _drop_dm_store() -> None:
            # Must return None: HA's _async_process_on_unload awaits any non-None
            # callback result, and dict.pop returns the popped value.
            hass.data[DOMAIN].pop(store_key, None)

        entry.async_on_unload(_drop_dm_store)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        entry.async_on_unload(entry.add_update_listener(_async_update_options))
        await _async_install_card(hass)
        return True

    coordinator = EntityAvailabilityCoordinator(hass, entry)

    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator
    # Combined entities don't poll: tell them to (re-)subscribe to this coordinator.
    async_dispatcher_send(hass, SIGNAL_MEMBER_CHANGED, entry.entry_id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # NOTE: coordinator.async_shutdown is NOT registered here. The base
    # DataUpdateCoordinator.__init__ already registers it as an on_unload hook
    # (config_entry is passed at construction, line above), so an explicit
    # registration would invoke async_shutdown — and its super() poll-timer
    # cancel plus final save — TWICE on every unload/reload.
    entry.async_on_unload(entry.add_update_listener(_async_update_options))

    await async_setup_services(hass)
    await _async_install_card(hass)

    return True


async def _async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle options update - reload the entry."""
    await hass.config_entries.async_reload(entry.entry_id)


async def _async_install_card(hass: HomeAssistant) -> None:
    """Serve card JS from component dir and register as Lovelace resource."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    version = await hass.async_add_executor_job(_get_version)
    if domain_data.get(_CARD_INSTALLED_KEY) == version:
        return

    # Claim the slot before proceeding so concurrent entry setups skip this
    # block. Two racing callers may both read version before either claims, but
    # static-path registration and Lovelace resource update are both idempotent
    # so a duplicate run is harmless.
    domain_data[_CARD_INSTALLED_KEY] = version

    source = Path(__file__).parent / "frontend" / CARD_FILENAME
    if not await hass.async_add_executor_job(source.exists):
        _LOGGER.warning("Card JS not found at %s", source)
        domain_data.pop(_CARD_INSTALLED_KEY, None)
        return

    try:
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_URL, str(source), True)]
        )
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Static path %s already registered", CARD_URL)

    try:
        await _async_register_lovelace_resource(hass, version)
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Failed to register Lovelace resource for %s", CARD_URL)
        domain_data.pop(_CARD_INSTALLED_KEY, None)


async def _async_register_lovelace_resource(hass: HomeAssistant, version: str) -> None:
    """Register card as Lovelace resource."""
    resource_url = f"{CARD_URL}?automatically-added&{version}"

    try:
        resources = hass.data["lovelace"].resources
    except (KeyError, AttributeError):
        _LOGGER.info(
            "Could not auto-register Lovelace resource. "
            "Add manually: url: %s?%s, type: module",
            CARD_URL,
            version,
        )
        return

    if not resources.loaded:
        await resources.async_load()

    existing = [r for r in resources.async_items() if CARD_FILENAME in r.get("url", "")]

    if not existing:
        if getattr(resources, "async_create_item", None):
            await resources.async_create_item(
                {"res_type": "module", "url": resource_url}
            )
            _LOGGER.info("Registered %s as Lovelace resource", resource_url)
        elif getattr(resources, "data", None) and getattr(
            resources.data, "append", None
        ):
            resources.data.append({"type": "module", "url": resource_url})
        return

    # Remove duplicates — keep only the first, update it to current version
    for r in existing[1:]:
        if isinstance(resources, ResourceStorageCollection):
            await resources.async_delete_item(r["id"])
            _LOGGER.info("Removed duplicate Lovelace resource %s", r["url"])

    first = existing[0]
    if first.get("url") != resource_url:
        if isinstance(resources, ResourceStorageCollection):
            await resources.async_update_item(
                first["id"], {"res_type": "module", "url": resource_url}
            )
            _LOGGER.info("Updated Lovelace resource to %s", resource_url)
        else:
            first["url"] = resource_url


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    is_combined = entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_COMBINED

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if not is_combined and unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        async_dispatcher_send(hass, SIGNAL_MEMBER_CHANGED, entry.entry_id)

    remaining = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.state is ConfigEntryState.LOADED and e.entry_id != entry.entry_id
    ]
    if not any(
        e.data.get(CONF_ENTRY_TYPE, ENTRY_TYPE_GROUP)
        in (ENTRY_TYPE_GROUP, ENTRY_TYPE_LABEL)
        for e in remaining
    ):
        async_unload_services(hass)

    if not remaining:
        hass.data.get(DOMAIN, {}).pop(_CARD_INSTALLED_KEY, None)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove storage file when a config entry is deleted.

    Also prune the deleted group from any combined group that referenced it, so a
    combined's combined_groups list never keeps a dead member id (which otherwise
    lingers forever and spams per-tick "missing_groups" debug).
    """
    await Store(
        hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry.entry_id}"
    ).async_remove()

    # Only a GROUP/LABEL deletion can orphan a combined reference; a combined has
    # no parent to prune from.
    if entry.data.get(CONF_ENTRY_TYPE) not in (ENTRY_TYPE_GROUP, ENTRY_TYPE_LABEL):
        return
    removed_id = entry.entry_id
    for combined in hass.config_entries.async_entries(DOMAIN):
        if combined.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_COMBINED:
            continue
        members: list[str] = combined.data.get(CONF_COMBINED_GROUPS, [])
        if removed_id not in members:
            continue
        overrides: dict[str, str] = combined.data.get(
            CONF_COMBINED_GROUPS_OVERRIDES, {}
        )
        hass.config_entries.async_update_entry(
            combined,
            data={
                **combined.data,
                CONF_COMBINED_GROUPS: [e for e in members if e != removed_id],
                CONF_COMBINED_GROUPS_OVERRIDES: {
                    k: v for k, v in overrides.items() if k != removed_id
                },
            },
        )
        _LOGGER.info(
            "Pruned deleted group %s from combined group %s",
            removed_id,
            combined.data.get(CONF_GROUP_NAME, combined.entry_id),
        )
