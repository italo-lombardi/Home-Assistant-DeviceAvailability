"""Tests for Entity Availability integration setup and unload."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability import (
    PLATFORMS,
    _async_purge_orphaned_storage,
    async_remove_entry,
    async_setup,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.entity_availability.const import (
    CONF_COMBINED_GROUPS,
    CONF_COMBINED_GROUPS_OVERRIDES,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    ENTRY_TYPE_GROUP,
)
from custom_components.entity_availability.coordinator import (
    EntityAvailabilityCoordinator,
)


async def test_async_setup_entry(mock_hass: HomeAssistant, mock_config_entry) -> None:
    """Test successful setup of a config entry."""
    hass = mock_hass
    mock_config_entry.add_to_hass(hass)

    with (
        patch.object(
            EntityAvailabilityCoordinator,
            "async_config_entry_first_refresh",
            new_callable=AsyncMock,
        ) as mock_refresh,
        patch(
            "custom_components.entity_availability.async_setup_services",
            new_callable=AsyncMock,
        ) as mock_services,
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new_callable=AsyncMock,
        ) as mock_forward,
    ):
        result = await async_setup_entry(hass, mock_config_entry)

    assert result is True
    assert DOMAIN in hass.data
    assert mock_config_entry.entry_id in hass.data[DOMAIN]
    assert isinstance(
        hass.data[DOMAIN][mock_config_entry.entry_id],
        EntityAvailabilityCoordinator,
    )
    mock_refresh.assert_called_once()
    mock_services.assert_called_once_with(hass)
    mock_forward.assert_called_once_with(mock_config_entry, PLATFORMS)


async def test_async_unload_entry(mock_hass: HomeAssistant, mock_config_entry) -> None:
    """Test successful unload of a config entry."""
    hass = mock_hass
    mock_config_entry.add_to_hass(hass)

    # First set up
    with (
        patch.object(
            EntityAvailabilityCoordinator,
            "async_config_entry_first_refresh",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.entity_availability.async_setup_services",
            new_callable=AsyncMock,
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new_callable=AsyncMock,
        ),
    ):
        await async_setup_entry(hass, mock_config_entry)

    assert mock_config_entry.entry_id in hass.data[DOMAIN]

    # Now unload
    with patch.object(
        hass.config_entries,
        "async_unload_platforms",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_unload:
        result = await async_unload_entry(hass, mock_config_entry)

    assert result is True
    assert mock_config_entry.entry_id not in hass.data[DOMAIN]
    mock_unload.assert_called_once_with(mock_config_entry, PLATFORMS)


async def test_async_unload_entry_failure(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test unload returns False when platform unload fails."""
    hass = mock_hass
    mock_config_entry.add_to_hass(hass)

    with (
        patch.object(
            EntityAvailabilityCoordinator,
            "async_config_entry_first_refresh",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.entity_availability.async_setup_services",
            new_callable=AsyncMock,
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new_callable=AsyncMock,
        ),
    ):
        await async_setup_entry(hass, mock_config_entry)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms",
        new_callable=AsyncMock,
        return_value=False,
    ):
        result = await async_unload_entry(hass, mock_config_entry)

    assert result is False
    # Entry should NOT be removed from data since unload failed
    assert mock_config_entry.entry_id in hass.data[DOMAIN]


async def test_setup_creates_coordinator_with_correct_config(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """Test that setup creates coordinator with correct configuration."""
    hass = mock_hass
    mock_config_entry.add_to_hass(hass)

    with (
        patch.object(
            EntityAvailabilityCoordinator,
            "async_config_entry_first_refresh",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.entity_availability.async_setup_services",
            new_callable=AsyncMock,
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new_callable=AsyncMock,
        ),
    ):
        await async_setup_entry(hass, mock_config_entry)

    coordinator = hass.data[DOMAIN][mock_config_entry.entry_id]
    assert coordinator.monitored_entities == [
        "binary_sensor.device_a",
        "binary_sensor.device_b",
        "binary_sensor.device_c",
    ]
    assert coordinator.group_name == "Test Group"


async def test_platforms_defined() -> None:
    """Test that expected platforms are defined."""
    from homeassistant.const import Platform

    assert Platform.SENSOR in PLATFORMS
    assert Platform.BINARY_SENSOR in PLATFORMS
    assert len(PLATFORMS) == 2


# ---------------------------------------------------------------------------
# Combined entry setup / unload
# ---------------------------------------------------------------------------


def _make_combined_entry(
    entry_id: str, name: str, combined_ids: list[str]
) -> MockConfigEntry:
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


async def test_combined_setup_does_not_store_coordinator(
    mock_hass: HomeAssistant,
) -> None:
    """Combined entry setup does NOT put a coordinator into hass.data[DOMAIN]."""
    hass = mock_hass
    combined = _make_combined_entry("combined_id", "My Combined", [])
    combined.add_to_hass(hass)

    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        new_callable=AsyncMock,
    ):
        result = await async_setup_entry(hass, combined)

    assert result is True
    # No coordinator stored under the combined entry_id
    assert "combined_id" not in hass.data.get(DOMAIN, {})


async def test_combined_unload_entry(mock_hass: HomeAssistant) -> None:
    """Combined entry unloads cleanly without touching hass.data[DOMAIN]."""
    hass = mock_hass
    combined = _make_combined_entry("combined_id3", "My Combined", [])
    combined.add_to_hass(hass)

    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        new_callable=AsyncMock,
    ):
        await async_setup_entry(hass, combined)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_unload:
        result = await async_unload_entry(hass, combined)

    assert result is True
    mock_unload.assert_called_once_with(combined, PLATFORMS)


async def test_card_installed_flag_reset_on_full_unload(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_CARD_INSTALLED_KEY is cleared from hass.data when the last entry unloads."""
    from custom_components.entity_availability import _CARD_INSTALLED_KEY

    hass = mock_hass
    mock_config_entry.add_to_hass(hass)

    with (
        patch.object(
            EntityAvailabilityCoordinator,
            "async_config_entry_first_refresh",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.entity_availability.async_setup_services",
            new_callable=AsyncMock,
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new_callable=AsyncMock,
        ),
    ):
        await async_setup_entry(hass, mock_config_entry)

    # Simulate card installed
    hass.data[DOMAIN][_CARD_INSTALLED_KEY] = True

    with patch.object(
        hass.config_entries,
        "async_unload_platforms",
        new_callable=AsyncMock,
        return_value=True,
    ):
        await async_unload_entry(hass, mock_config_entry)

    assert _CARD_INSTALLED_KEY not in hass.data.get(DOMAIN, {})


# ---------------------------------------------------------------------------
# _async_update_options — triggers reload (line 72)
# ---------------------------------------------------------------------------


async def test_async_update_options_reloads_entry(
    mock_hass: HomeAssistant, mock_config_entry
) -> None:
    """_async_update_options reloads the config entry."""
    from custom_components.entity_availability import _async_update_options

    hass = mock_hass
    mock_config_entry.add_to_hass(hass)

    with patch.object(
        hass.config_entries,
        "async_reload",
        new_callable=AsyncMock,
    ) as mock_reload:
        await _async_update_options(hass, mock_config_entry)
        mock_reload.assert_called_once_with(mock_config_entry.entry_id)


# ---------------------------------------------------------------------------
# _async_install_card — already installed short-circuit (line 79)
# ---------------------------------------------------------------------------


async def test_async_install_card_skips_when_already_installed(
    mock_hass: HomeAssistant,
) -> None:
    """_async_install_card returns early when the card is already installed (same version)."""
    from custom_components.entity_availability import (
        _CARD_INSTALLED_KEY,
        _async_install_card,
    )

    hass = mock_hass
    hass.data.setdefault(DOMAIN, {})[_CARD_INSTALLED_KEY] = "0.3.14"

    with (
        patch(
            "custom_components.entity_availability._get_version", return_value="0.3.14"
        ),
        patch(
            "custom_components.entity_availability._async_register_lovelace_resource",
            new_callable=AsyncMock,
        ) as mock_register,
    ):
        await _async_install_card(hass)
        mock_register.assert_not_called()


async def test_async_install_card_reruns_on_version_change(
    mock_hass: HomeAssistant,
) -> None:
    """_async_install_card re-registers the resource when the version changes (HACS upgrade)."""
    from custom_components.entity_availability import (
        _CARD_INSTALLED_KEY,
        _async_install_card,
    )

    hass = mock_hass
    hass.data.setdefault(DOMAIN, {})[_CARD_INSTALLED_KEY] = "0.3.13"

    with (
        patch(
            "custom_components.entity_availability._get_version", return_value="0.3.14"
        ),
        patch(
            "custom_components.entity_availability._async_register_lovelace_resource",
            new_callable=AsyncMock,
        ) as mock_register,
        patch("custom_components.entity_availability.Path.exists", return_value=True),
    ):
        await _async_install_card(hass)
        mock_register.assert_called_once()
        assert hass.data[DOMAIN][_CARD_INSTALLED_KEY] == "0.3.14"


# ---------------------------------------------------------------------------
# _async_install_card — card JS file not found (lines 83-84)
# ---------------------------------------------------------------------------


async def test_async_install_card_warns_when_js_not_found(
    mock_hass: HomeAssistant, caplog
) -> None:
    """_async_install_card logs a warning and returns when the JS file is missing."""
    import logging

    from custom_components.entity_availability import _async_install_card

    hass = mock_hass
    hass.data.setdefault(DOMAIN, {})

    with (
        patch("pathlib.Path.exists", return_value=False),
        caplog.at_level(logging.WARNING),
    ):
        await _async_install_card(hass)

    assert "Card JS not found" in caplog.text


# ---------------------------------------------------------------------------
# _async_register_lovelace_resource — lines 114-146
# ---------------------------------------------------------------------------


async def test_register_lovelace_resource_loads_and_creates(
    mock_hass: HomeAssistant,
) -> None:
    """Resource is created when the resources collection is empty."""
    from custom_components.entity_availability import _async_register_lovelace_resource

    hass = mock_hass

    mock_resources = MagicMock()
    mock_resources.loaded = False
    mock_resources.async_load = AsyncMock()
    mock_resources.async_items.return_value = []
    mock_resources.async_create_item = AsyncMock()

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    await _async_register_lovelace_resource(hass, "1.2.3")

    mock_resources.async_load.assert_called_once()
    mock_resources.async_create_item.assert_called_once()


async def test_register_lovelace_resource_updates_existing(
    mock_hass: HomeAssistant,
) -> None:
    """Existing resource with outdated URL is updated to current version."""
    from homeassistant.components.lovelace.resources import ResourceStorageCollection

    from custom_components.entity_availability import (
        CARD_URL,
        _async_register_lovelace_resource,
    )

    hass = mock_hass
    version = "2.0.0"
    expected_url = f"{CARD_URL}?automatically-added&{version}"
    old_url = f"{CARD_URL}?automatically-added&1.0.0"

    mock_resources = MagicMock(spec=ResourceStorageCollection)
    mock_resources.loaded = True
    mock_resources.async_load = AsyncMock()
    mock_resources.async_items.return_value = [{"id": "res_1", "url": old_url}]
    mock_resources.async_update_item = AsyncMock()

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    await _async_register_lovelace_resource(hass, version)

    mock_resources.async_update_item.assert_called_once_with(
        "res_1", {"res_type": "module", "url": expected_url}
    )


async def test_register_lovelace_resource_removes_duplicates(
    mock_hass: HomeAssistant,
) -> None:
    """Duplicate Lovelace resources are deleted, keeping only the first."""
    from homeassistant.components.lovelace.resources import ResourceStorageCollection

    from custom_components.entity_availability import (
        CARD_URL,
        _async_register_lovelace_resource,
    )

    hass = mock_hass
    version = "3.0.0"
    url = f"{CARD_URL}?automatically-added&{version}"

    mock_resources = MagicMock(spec=ResourceStorageCollection)
    mock_resources.loaded = True
    mock_resources.async_load = AsyncMock()
    mock_resources.async_items.return_value = [
        {"id": "res_1", "url": url},
        {"id": "res_2", "url": url},
    ]
    mock_resources.async_delete_item = AsyncMock()
    mock_resources.async_update_item = AsyncMock()

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    await _async_register_lovelace_resource(hass, version)

    # The duplicate (res_2) should be deleted
    mock_resources.async_delete_item.assert_called_once_with("res_2")
    # First entry already has the current URL — update not needed
    mock_resources.async_update_item.assert_not_called()


async def test_register_lovelace_resource_no_lovelace_data(
    mock_hass: HomeAssistant, caplog
) -> None:
    """Logs info and returns gracefully when lovelace data is not available."""
    import logging

    from custom_components.entity_availability import _async_register_lovelace_resource

    hass = mock_hass
    # No "lovelace" key in hass.data
    hass.data.pop("lovelace", None)

    with caplog.at_level(logging.INFO):
        await _async_register_lovelace_resource(hass, "1.0.0")

    assert "Could not auto-register Lovelace resource" in caplog.text


async def test_register_lovelace_resource_already_loaded(
    mock_hass: HomeAssistant,
) -> None:
    """Resources already loaded (loaded=True) skips async_load."""
    from custom_components.entity_availability import _async_register_lovelace_resource

    hass = mock_hass
    mock_resources = MagicMock()
    mock_resources.loaded = True
    mock_resources.async_load = AsyncMock()
    mock_resources.async_items.return_value = []
    mock_resources.async_create_item = AsyncMock()

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    await _async_register_lovelace_resource(hass, "1.0.0")

    mock_resources.async_load.assert_not_called()
    mock_resources.async_create_item.assert_called_once()


async def test_register_lovelace_resource_fallback_data_append(
    mock_hass: HomeAssistant,
) -> None:
    """Fallback: uses resources.data.append when async_create_item is absent."""
    from custom_components.entity_availability import _async_register_lovelace_resource

    hass = mock_hass

    appended = []

    class _FakeData:
        """Non-empty truthy object with an append method."""

        def __bool__(self):
            return True

        def append(self, item):
            appended.append(item)

    # Use a plain class (not MagicMock) so async_create_item truly doesn't exist
    class _ResourcesNoCreate:
        loaded = True
        data = _FakeData()

        def async_items(self):
            return []

        async def async_load(self):
            pass

    mock_resources = _ResourcesNoCreate()

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    await _async_register_lovelace_resource(hass, "1.0.0")

    assert len(appended) == 1
    assert appended[0]["type"] == "module"


async def test_async_install_card_clears_sentinel_on_register_failure(
    mock_hass: HomeAssistant,
) -> None:
    """_async_install_card clears _CARD_INSTALLED_KEY when _async_register_lovelace_resource raises."""
    from custom_components.entity_availability import (
        _CARD_INSTALLED_KEY,
        _async_install_card,
    )

    hass = mock_hass
    hass.data.setdefault(DOMAIN, {})

    with (
        patch("pathlib.Path.exists", return_value=True),
        patch.object(
            hass,
            "async_add_executor_job",
            new_callable=AsyncMock,
            return_value="1.0.0",
        ),
        patch(
            "custom_components.entity_availability._async_register_lovelace_resource",
            new_callable=AsyncMock,
            side_effect=RuntimeError("lovelace exploded"),
        ),
        patch(
            "custom_components.entity_availability.hass",
            create=True,
        ),
        patch(
            "homeassistant.components.http.StaticPathConfig",
            autospec=False,
        ),
    ):
        mock_http = MagicMock()
        mock_http.async_register_static_paths = AsyncMock()
        hass.http = mock_http
        await _async_install_card(hass)

    assert _CARD_INSTALLED_KEY not in hass.data.get(DOMAIN, {})


async def test_register_lovelace_resource_non_storage_first_url_update(
    mock_hass: HomeAssistant,
) -> None:
    """Non-ResourceStorageCollection: existing resource URL is updated in-place."""
    from custom_components.entity_availability import (
        CARD_URL,
        _async_register_lovelace_resource,
    )

    hass = mock_hass
    version = "4.0.0"
    old_url = f"{CARD_URL}?automatically-added&1.0.0"
    expected_url = f"{CARD_URL}?automatically-added&{version}"

    # Use a plain MagicMock (NOT spec=ResourceStorageCollection) so isinstance check fails
    mock_resources = MagicMock()
    mock_resources.loaded = True
    mock_resources.async_load = AsyncMock()
    existing = {"id": "res_1", "url": old_url}
    mock_resources.async_items.return_value = [existing]

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    await _async_register_lovelace_resource(hass, version)

    # In-place URL update (line 146)
    assert existing["url"] == expected_url


async def test_register_lovelace_resource_no_create_item_no_data_append(
    mock_hass: HomeAssistant,
) -> None:
    """No async_create_item and no data.append — elif branch not taken, falls through to return.

    Covers: line 133->137 (elif condition False — neither data attribute exists).
    """
    from custom_components.entity_availability import (
        _async_register_lovelace_resource,
    )

    hass = mock_hass
    version = "1.0.0"

    # Mock with no async_create_item and no .data attribute
    mock_resources = MagicMock(spec=[])  # empty spec — no attributes at all
    mock_resources.loaded = True
    mock_resources.async_load = AsyncMock()
    mock_resources.async_items = MagicMock(return_value=[])

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    # Should not raise
    await _async_register_lovelace_resource(hass, version)


async def test_register_lovelace_resource_single_existing_no_duplicate_loop(
    mock_hass: HomeAssistant,
) -> None:
    """Single existing resource — duplicate loop body (line 141) is never entered.

    Covers: line 141->140 (existing[1:] is empty — for-loop skipped entirely).
    """
    from custom_components.entity_availability import (
        CARD_URL,
        ResourceStorageCollection,
        _async_register_lovelace_resource,
    )

    hass = mock_hass
    version = "9.9.9"
    old_url = f"{CARD_URL}?automatically-added&1.0.0"

    mock_resources = MagicMock(spec=ResourceStorageCollection)
    mock_resources.loaded = True
    mock_resources.async_load = AsyncMock()
    mock_resources.async_items.return_value = [{"id": "r1", "url": old_url}]
    mock_resources.async_delete_item = AsyncMock()
    mock_resources.async_update_item = AsyncMock()

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    await _async_register_lovelace_resource(hass, version)

    # No duplicate deletion — delete never called
    mock_resources.async_delete_item.assert_not_called()
    # URL was updated
    mock_resources.async_update_item.assert_called_once()


async def test_register_lovelace_resource_non_storage_duplicates_not_deleted(
    mock_hass: HomeAssistant,
) -> None:
    """Non-storage collection with duplicates — isinstance False, duplicate not deleted.

    Covers: line 141->140 (loop iterates but isinstance is False, no delete called).
    """
    from custom_components.entity_availability import (
        CARD_URL,
        _async_register_lovelace_resource,
    )

    hass = mock_hass
    version = "5.0.0"
    url = f"{CARD_URL}?automatically-added&{version}"

    # Plain MagicMock (not spec=ResourceStorageCollection) → isinstance returns False
    mock_resources = MagicMock()
    mock_resources.loaded = True
    mock_resources.async_load = AsyncMock()
    mock_resources.async_items.return_value = [
        {"id": "res_1", "url": url},
        {"id": "res_2", "url": url},
    ]
    mock_resources.async_delete_item = AsyncMock()

    hass.data["lovelace"] = MagicMock()
    hass.data["lovelace"].resources = mock_resources

    await _async_register_lovelace_resource(hass, version)

    # isinstance check was False — no delete called
    mock_resources.async_delete_item.assert_not_called()


# ---------------------------------------------------------------------------
# _async_purge_orphaned_storage — startup cleanup for pre-fix orphans
# ---------------------------------------------------------------------------


async def test_purge_orphaned_storage_deletes_unknown_file(
    mock_hass: HomeAssistant, tmp_path
) -> None:
    """Orphaned .storage file (no matching config entry) is deleted."""
    storage_dir = tmp_path / ".storage"
    storage_dir.mkdir()
    orphan = storage_dir / "entity_availability_deadbeef"
    orphan.write_text("{}")

    with patch.object(mock_hass.config, "path", return_value=str(storage_dir)):
        await _async_purge_orphaned_storage(mock_hass)

    assert not orphan.exists()


async def test_purge_orphaned_storage_keeps_active_entry_file(
    mock_hass: HomeAssistant, tmp_path, mock_config_entry
) -> None:
    """Storage file whose suffix matches a registered entry is NOT deleted."""
    mock_config_entry.add_to_hass(mock_hass)
    storage_dir = tmp_path / ".storage"
    storage_dir.mkdir()
    active = storage_dir / f"entity_availability_{mock_config_entry.entry_id}"
    active.write_text("{}")

    with patch.object(mock_hass.config, "path", return_value=str(storage_dir)):
        await _async_purge_orphaned_storage(mock_hass)

    assert active.exists()


async def test_purge_orphaned_storage_no_storage_dir(
    mock_hass: HomeAssistant, tmp_path
) -> None:
    """Missing .storage directory is handled gracefully (no error)."""
    missing = tmp_path / ".storage_nonexistent"
    with patch.object(mock_hass.config, "path", return_value=str(missing)):
        await _async_purge_orphaned_storage(mock_hass)


async def test_purge_orphaned_storage_oserror_warns(
    mock_hass: HomeAssistant, tmp_path, caplog
) -> None:
    """OSError during unlink logs a warning and does not raise."""
    import logging

    storage_dir = tmp_path / ".storage"
    storage_dir.mkdir()
    orphan = storage_dir / "entity_availability_deadbeef"
    orphan.write_text("{}")

    def _raise(missing_ok=False):
        raise OSError("permission denied")

    with (
        patch.object(mock_hass.config, "path", return_value=str(storage_dir)),
        patch("pathlib.Path.unlink", side_effect=_raise),
        caplog.at_level(logging.WARNING),
    ):
        await _async_purge_orphaned_storage(mock_hass)

    assert "Could not remove orphaned storage file" in caplog.text


async def test_async_setup_calls_purge(mock_hass: HomeAssistant) -> None:
    """async_setup calls _async_purge_orphaned_storage."""
    with patch(
        "custom_components.entity_availability._async_purge_orphaned_storage",
        new_callable=AsyncMock,
    ) as mock_purge:
        result = await async_setup(mock_hass, {})

    assert result is True
    mock_purge.assert_awaited_once_with(mock_hass)


# ---------------------------------------------------------------------------
# async_remove_entry — storage cleanup on entry deletion
# ---------------------------------------------------------------------------


async def test_async_remove_entry_removes_storage(mock_hass: HomeAssistant) -> None:
    """async_remove_entry calls Store.async_remove with the correct key."""
    from custom_components.entity_availability.const import (
        STORAGE_KEY_PREFIX,
        STORAGE_VERSION,
    )

    hass = mock_hass
    entry = MockConfigEntry(domain="entity_availability", entry_id="test_entry_123")
    entry.add_to_hass(hass)

    mock_remove = AsyncMock()
    with patch(
        "custom_components.entity_availability.Store",
        autospec=True,
    ) as MockStore:
        MockStore.return_value.async_remove = mock_remove
        await async_remove_entry(hass, entry)

    MockStore.assert_called_once_with(
        hass,
        STORAGE_VERSION,
        f"{STORAGE_KEY_PREFIX}_{entry.entry_id}",
    )
    mock_remove.assert_called_once()


def _make_group_entry(entry_id: str, name: str) -> MockConfigEntry:
    return MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title=name,
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP, CONF_GROUP_NAME: name},
        entry_id=entry_id,
        unique_id=f"{DOMAIN}_{name.lower().replace(' ', '_')}",
    )


async def test_remove_group_prunes_it_from_combined(mock_hass: HomeAssistant) -> None:
    """Deleting a member group strips its id (and override) from every combined."""
    hass = mock_hass
    g_del = _make_group_entry("g_del", "Doomed")
    g_del.add_to_hass(hass)
    g_live = _make_group_entry("g_live", "Keeper")
    g_live.add_to_hass(hass)
    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="C",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "C",
            CONF_COMBINED_GROUPS: ["g_del", "g_live"],
            CONF_COMBINED_GROUPS_OVERRIDES: {
                "g_del": "all_essential",
                "g_live": "keep",
            },
        },
        entry_id="c_prune",
        unique_id=f"{DOMAIN}_combined_c_prune",
    )
    combined.add_to_hass(hass)

    with patch("custom_components.entity_availability.Store", autospec=True):
        await async_remove_entry(hass, g_del)

    assert combined.data[CONF_COMBINED_GROUPS] == ["g_live"]
    assert "g_del" not in combined.data[CONF_COMBINED_GROUPS_OVERRIDES]
    assert combined.data[CONF_COMBINED_GROUPS_OVERRIDES] == {"g_live": "keep"}


async def test_remove_combined_prunes_nothing(mock_hass: HomeAssistant) -> None:
    """Deleting a COMBINED entry does not touch other combined groups' lists."""
    hass = mock_hass
    other = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Other",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Other",
            CONF_COMBINED_GROUPS: ["c_gone", "g_live"],
        },
        entry_id="c_other",
        unique_id=f"{DOMAIN}_combined_c_other",
    )
    other.add_to_hass(hass)
    gone = _make_combined_entry("c_gone", "Gone", ["x", "y"])
    gone.add_to_hass(hass)

    with patch("custom_components.entity_availability.Store", autospec=True):
        await async_remove_entry(hass, gone)

    # Removing a combined prunes nothing — 'c_gone' stays in Other's list untouched.
    assert other.data[CONF_COMBINED_GROUPS] == ["c_gone", "g_live"]


async def test_remove_group_skips_combined_not_referencing_it(
    mock_hass: HomeAssistant,
) -> None:
    """Deleting a group leaves combined groups that don't reference it untouched."""
    hass = mock_hass
    g_del = _make_group_entry("g_unref", "Unreferenced")
    g_del.add_to_hass(hass)
    combined = _make_combined_entry("c_unref", "C", ["other_a", "other_b"])
    combined.add_to_hass(hass)

    with (
        patch("custom_components.entity_availability.Store", autospec=True),
        patch.object(hass.config_entries, "async_update_entry") as upd,
    ):
        await async_remove_entry(hass, g_del)

    # Combined does not list g_unref → it is skipped, never rewritten.
    assert combined.data[CONF_COMBINED_GROUPS] == ["other_a", "other_b"]
    upd.assert_not_called()
