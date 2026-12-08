"""Tests for the Entity Availability config flow."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.entity_availability.const import (
    CONF_AVAILABILITY_WINDOWS,
    CONF_BAD_STATES,
    CONF_BATTERY_ENTITY_MAP,
    CONF_BATTERY_THRESHOLD,
    CONF_COLLAPSE_DEVICES,
    CONF_COMBINED_GROUPS,
    CONF_COMBINED_GROUPS_OVERRIDES,
    CONF_COOLDOWN,
    CONF_ENTITIES,
    CONF_ENTRY_TYPE,
    CONF_GROUP_NAME,
    CONF_LABELS,
    CONF_NON_ESSENTIAL_ENTITIES,
    CONF_NON_ESSENTIAL_LABEL,
    CONF_STALENESS_THRESHOLD,
    CONF_USE_DEVICE_NAMES,
    DEFAULT_AVAILABILITY_WINDOWS,
    DEFAULT_BAD_STATES,
    DEFAULT_COOLDOWN,
    DEFAULT_STALENESS_THRESHOLD,
    DEFAULT_USE_DEVICE_NAMES,
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    ENTRY_TYPE_GROUP,
    ENTRY_TYPE_LABEL,
    NE_OVERRIDE_ALL_ESSENTIAL,
    NE_OVERRIDE_ALL_NON_ESSENTIAL,
    NE_OVERRIDE_EXCLUDED,
    NE_OVERRIDE_KEEP,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _init_flow(hass: HomeAssistant) -> dict:
    """Start a new config flow and return the initial result."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _step_group(
    hass: HomeAssistant,
    flow_id: str,
    name: str,
    entities: list,
    non_essential: list | None = None,
) -> dict:
    """Submit the type-selector and the group step in one go."""
    # First pick "group" entry type
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"entry_type": ENTRY_TYPE_GROUP}
    )
    assert result["step_id"] == "group"
    # Then fill in name + entities (+ optional non_essential)
    data: dict = {CONF_GROUP_NAME: name, CONF_ENTITIES: entities}
    if non_essential is not None:
        from custom_components.entity_availability.const import (
            CONF_NON_ESSENTIAL_ENTITIES,
        )

        data[CONF_NON_ESSENTIAL_ENTITIES] = non_essential
    return await hass.config_entries.flow.async_configure(flow_id, data)


# ---------------------------------------------------------------------------
# user step
# ---------------------------------------------------------------------------


async def test_step_user_shows_form(hass: HomeAssistant) -> None:
    """Test that the first step shows the type-selector form."""
    result = await _init_flow(hass)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_step_user_group_goes_to_group(hass: HomeAssistant) -> None:
    """Choosing 'group' advances to the group step."""
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_GROUP}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "group"


async def test_step_user_combined_aborts_without_enough_groups(
    hass: HomeAssistant,
) -> None:
    """Choosing 'combined_group' aborts when < 2 source groups exist."""
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "not_enough_groups"


# ---------------------------------------------------------------------------
# group step
# ---------------------------------------------------------------------------


async def test_step_group_empty_name(hass: HomeAssistant) -> None:
    """Validation error on blank group name."""
    result = await _init_flow(hass)
    # Get to group step
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_GROUP}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_GROUP_NAME: "   ", CONF_ENTITIES: ["binary_sensor.test"]},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_GROUP_NAME: "empty_group_name"}


async def test_step_group_no_entities(hass: HomeAssistant) -> None:
    """Validation error when no entities selected."""
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_GROUP}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_GROUP_NAME: "Test Group", CONF_ENTITIES: []},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITIES: "no_entities"}


async def test_step_group_valid_goes_to_monitoring(hass: HomeAssistant) -> None:
    """Valid group input advances to monitoring step."""
    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "My Devices", ["binary_sensor.test"]
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "monitoring"


# ---------------------------------------------------------------------------
# monitoring / advanced / battery_mapping steps
# ---------------------------------------------------------------------------


async def test_step_monitoring_goes_to_advanced(hass: HomeAssistant) -> None:
    """Monitoring step advances to advanced step."""
    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "My Devices", ["binary_sensor.test"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "advanced"


async def test_advanced_collapse_requires_device_names(hass: HomeAssistant) -> None:
    """collapse_devices without use_device_names is rejected with an error."""
    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "My Devices", ["binary_sensor.test"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    assert result["step_id"] == "advanced"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: ["today", "7d"],
            CONF_USE_DEVICE_NAMES: False,
            CONF_COLLAPSE_DEVICES: True,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "advanced"
    assert result["errors"] == {CONF_COLLAPSE_DEVICES: "collapse_requires_device_names"}


async def test_full_config_flow_with_battery(hass: HomeAssistant) -> None:
    """Test complete flow with battery threshold > 0 shows battery mapping step."""
    result = await _init_flow(hass)

    # Step 1: type-selector + group
    result = await _step_group(
        hass,
        result["flow_id"],
        "Office Devices",
        ["sensor.desk_lamp", "binary_sensor.motion"],
    )
    assert result["step_id"] == "monitoring"

    # Step 2: Monitoring
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: ["unavailable"],
            CONF_COOLDOWN: 120,
            CONF_STALENESS_THRESHOLD: 30,
        },
    )
    assert result["step_id"] == "advanced"

    # Step 3: Advanced (battery > 0)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BATTERY_THRESHOLD: 10, CONF_AVAILABILITY_WINDOWS: ["today", "7d"]},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"

    # Step 4: Battery mapping
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"sensor.desk_lamp": "sensor.desk_lamp_battery"},
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "Office Devices"
    assert result["data"][CONF_BATTERY_THRESHOLD] == 10
    assert result["data"][CONF_BATTERY_ENTITY_MAP] == {
        "sensor.desk_lamp": "sensor.desk_lamp_battery",
        "binary_sensor.motion": "",
    }


async def test_full_config_flow_no_battery(hass: HomeAssistant) -> None:
    """Test complete flow with battery threshold = 0 skips battery mapping."""
    result = await _init_flow(hass)

    result = await _step_group(
        hass, result["flow_id"], "Office Devices", ["sensor.desk_lamp"]
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: ["unavailable"],
            CONF_COOLDOWN: 60,
            CONF_STALENESS_THRESHOLD: 0,
        },
    )

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_BATTERY_THRESHOLD: 0, CONF_AVAILABILITY_WINDOWS: ["today", "7d"]},
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_BATTERY_ENTITY_MAP] == {}


async def test_duplicate_prevention(hass: HomeAssistant) -> None:
    """Test that duplicate unique_id is prevented."""
    result = await _init_flow(hass)
    result = await _step_group(hass, result["flow_id"], "My Group", ["sensor.test"])

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    # battery_threshold = 0 → skip battery mapping
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY

    # Second flow with same name should be aborted at group step
    result2 = await _init_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        result2["flow_id"], {"entry_type": ENTRY_TYPE_GROUP}
    )
    result2 = await hass.config_entries.flow.async_configure(
        result2["flow_id"],
        {CONF_GROUP_NAME: "My Group", CONF_ENTITIES: ["sensor.other"]},
    )
    assert result2["type"] == FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_options_flow(hass: HomeAssistant, mock_config_entry) -> None:
    """Test options flow with battery threshold = 0 skips battery mapping."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
            CONF_BAD_STATES: ["unavailable"],
            CONF_COOLDOWN: 90,
            CONF_STALENESS_THRESHOLD: 15,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: ["today", "3d"],
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {}
    assert mock_config_entry.data[CONF_COOLDOWN] == 90
    assert mock_config_entry.data[CONF_BATTERY_ENTITY_MAP] == {}


async def test_options_collapse_requires_device_names(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options flow rejects collapse_devices without use_device_names."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: ["binary_sensor.device_a"],
            CONF_BAD_STATES: ["unavailable"],
            CONF_COOLDOWN: 90,
            CONF_STALENESS_THRESHOLD: 15,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: ["today"],
            CONF_USE_DEVICE_NAMES: False,
            CONF_COLLAPSE_DEVICES: True,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] == {CONF_COLLAPSE_DEVICES: "collapse_requires_device_names"}


async def test_options_flow_with_battery_mapping(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Test options flow with battery threshold > 0 shows battery mapping."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
            CONF_BAD_STATES: ["unavailable"],
            CONF_COOLDOWN: 60,
            CONF_STALENESS_THRESHOLD: 0,
            CONF_BATTERY_THRESHOLD: 25,
            CONF_AVAILABILITY_WINDOWS: ["today"],
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"binary_sensor.device_a": "sensor.device_a_battery"},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.data[CONF_BATTERY_ENTITY_MAP] == {
        "binary_sensor.device_a": "sensor.device_a_battery",
        "binary_sensor.device_b": "",
    }


async def test_battery_auto_detection(hass: HomeAssistant) -> None:
    """Test that battery entity auto-detection works in config flow."""
    # Set up a battery entity state so convention-based detection finds it
    hass.states.async_set("sensor.desk_lamp_battery", "85")

    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "Detection Test", ["light.desk_lamp"]
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BATTERY_THRESHOLD: 20,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
        },
    )
    # Should show battery_mapping with pre-detected value
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


# ---------------------------------------------------------------------------
# Combined group config flow
# ---------------------------------------------------------------------------


async def _create_group_entry(
    hass: HomeAssistant, name: str, entities: list[str]
) -> MockConfigEntry:
    """Helper: create and register a real group config entry."""
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title=name,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: name,
            CONF_ENTITIES: entities,
        },
        entry_id=f"entry_{name.lower().replace(' ', '_')}",
        unique_id=f"{DOMAIN}_{name.lower().replace(' ', '_')}",
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    return entry


async def test_step_combined_shows_form(hass: HomeAssistant) -> None:
    """When >=2 group entries exist, combined step shows a form."""
    await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "combined"


async def test_step_combined_empty_name_error(hass: HomeAssistant) -> None:
    """Blank combined group name raises validation error."""
    await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "combined_name": "   ",
            "Group A": "keep",
            "Group B": "keep",
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"combined_name": "empty_group_name"}


async def test_step_combined_not_enough_groups_selected_error(
    hass: HomeAssistant,
) -> None:
    """Selecting < 2 groups raises validation error."""
    await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"combined_name": "My Combined", "Group A": "keep"},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "not_enough_groups_selected"}


async def test_step_combined_creates_entry(hass: HomeAssistant) -> None:
    """Valid combined group input creates a config entry."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "combined_name": "My Combined",
                "Group A": "keep",
                "Group B": "keep",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "My Combined"
    assert result["data"][CONF_ENTRY_TYPE] == ENTRY_TYPE_COMBINED
    assert result["data"][CONF_COMBINED_GROUPS] == [entry_a.entry_id, entry_b.entry_id]
    overrides = result["data"]["combined_groups_overrides"]
    assert all(v == "keep" for v in overrides.values())


async def test_step_combined_overrides_stored(hass: HomeAssistant) -> None:
    """Non-default override values are stored in combined_groups_overrides."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "combined_name": "Override Test",
                "Group A": NE_OVERRIDE_ALL_NON_ESSENTIAL,
                "Group B": "keep",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    overrides = result["data"][CONF_COMBINED_GROUPS_OVERRIDES]
    assert overrides[entry_a.entry_id] == NE_OVERRIDE_ALL_NON_ESSENTIAL
    assert overrides[entry_b.entry_id] == "keep"


async def test_step_combined_duplicate_name_aborted(hass: HomeAssistant) -> None:
    """Creating a combined group with the same name is aborted."""
    await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    await _create_group_entry(hass, "Group B", ["binary_sensor.b"])
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "combined_name": "My Combined",
                "Group A": "keep",
                "Group B": "keep",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY

    # Second combined entry with the same name
    result2 = await _init_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        result2["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    result2 = await hass.config_entries.flow.async_configure(
        result2["flow_id"],
        {
            "combined_name": "My Combined",
            "Group A": "keep",
            "Group B": "keep",
        },
    )
    assert result2["type"] == FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_step_combined_excludes_non_loaded_entries(hass: HomeAssistant) -> None:
    """Group entries not in LOADED state are excluded from the combined selector."""
    await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    await _create_group_entry(hass, "Group B", ["binary_sensor.b"])
    # Add a third entry in SETUP_ERROR state — must not appear as a valid option
    entry_bad = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Bad Group",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: "Bad Group",
            CONF_ENTITIES: ["binary_sensor.bad"],
        },
        entry_id="entry_bad",
        unique_id=f"{DOMAIN}_bad_group",
    )
    entry_bad.add_to_hass(hass)
    entry_bad.mock_state(hass, ConfigEntryState.SETUP_ERROR)

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "combined"
    # The form schema must have group_* fields only for LOADED entries
    schema_keys = [str(k) for k in result["data_schema"].schema]
    # Group A and Group B (LOADED) should be present; Bad Group (SETUP_ERROR) should not
    assert "Group A" in schema_keys
    assert "Group B" in schema_keys
    assert not any("Bad" in k for k in schema_keys)


async def test_step_combined_deduplicates_same_title(hass: HomeAssistant) -> None:
    """When two groups share a title, second gets a (2) suffix so both appear."""
    entry_a = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Duplicate",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: "Duplicate",
            CONF_ENTITIES: ["binary_sensor.a"],
        },
        entry_id="entry_dup_1",
        unique_id=f"{DOMAIN}_dup_1",
    )
    entry_b = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Duplicate",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: "Duplicate",
            CONF_ENTITIES: ["binary_sensor.b"],
        },
        entry_id="entry_dup_2",
        unique_id=f"{DOMAIN}_dup_2",
    )
    entry_a.add_to_hass(hass)
    entry_a.mock_state(hass, ConfigEntryState.LOADED)
    entry_b.add_to_hass(hass)
    entry_b.mock_state(hass, ConfigEntryState.LOADED)

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "combined"
    schema_keys = [str(k) for k in result["data_schema"].schema]
    assert "Duplicate" in schema_keys
    assert "Duplicate (2)" in schema_keys

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "combined_name": "Both Dupes",
            "Duplicate": "keep",
            "Duplicate (2)": "keep",
        },
    )
    assert result2["type"] == FlowResultType.CREATE_ENTRY
    combined_groups = result2["data"][CONF_COMBINED_GROUPS]
    assert entry_a.entry_id in combined_groups
    assert entry_b.entry_id in combined_groups


async def test_combined_options_flow_deduplicates_same_title(
    hass: HomeAssistant,
) -> None:
    """Options flow deduplicates same-titled source groups with (2) suffix."""
    from custom_components.entity_availability.const import (
        CONF_COMBINED_GROUPS_OVERRIDES,
    )

    entry_a = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Duplicate",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: "Duplicate",
            CONF_ENTITIES: ["binary_sensor.a"],
        },
        entry_id="entry_dup_opt_1",
        unique_id=f"{DOMAIN}_dup_opt_1",
    )
    entry_b = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Duplicate",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: "Duplicate",
            CONF_ENTITIES: ["binary_sensor.b"],
        },
        entry_id="entry_dup_opt_2",
        unique_id=f"{DOMAIN}_dup_opt_2",
    )
    for e in (entry_a, entry_b):
        e.add_to_hass(hass)
        e.mock_state(hass, ConfigEntryState.LOADED)

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Combined Dupes",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Combined Dupes",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
            CONF_COMBINED_GROUPS_OVERRIDES: {},
        },
        entry_id="combined_dup_opt",
        unique_id=f"{DOMAIN}_combined_dup_opt",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    assert result["type"] == FlowResultType.FORM
    schema_keys = [str(k) for k in result["data_schema"].schema]
    assert "Duplicate" in schema_keys
    assert "Duplicate (2)" in schema_keys


async def test_combined_options_flow_shows_form(hass: HomeAssistant) -> None:
    """Options flow for a combined entry shows the init form."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="My Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "My Combined",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
        },
        entry_id="combined_entry_id",
        unique_id=f"{DOMAIN}_combined_my_combined",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "combined_init"


async def test_combined_options_flow_aborts_when_not_enough_groups(
    hass: HomeAssistant,
) -> None:
    """Options flow for a combined entry aborts when fewer than 2 source groups are loaded."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="My Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "My Combined",
            CONF_COMBINED_GROUPS: [entry_a.entry_id],
        },
        entry_id="combined_1g_entry_id",
        unique_id=f"{DOMAIN}_combined_my_combined_1g",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "not_enough_groups"


async def test_combined_options_flow_updates_entry(hass: HomeAssistant) -> None:
    """Options flow for combined entry saves new name and groups."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])
    entry_c = await _create_group_entry(hass, "Group C", ["binary_sensor.c"])

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="My Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "My Combined",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
        },
        entry_id="combined_entry_id2",
        unique_id=f"{DOMAIN}_combined_my_combined_v2",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "combined_name": "Renamed Combined",
            "Group A": "keep",
            "Group B": "excluded",
            "Group C": "keep",
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert combined.data[CONF_GROUP_NAME] == "Renamed Combined"
    assert combined.data[CONF_COMBINED_GROUPS] == [entry_a.entry_id, entry_c.entry_id]
    assert combined.data[CONF_COMBINED_GROUPS_OVERRIDES] == {
        entry_a.entry_id: "keep",
        entry_c.entry_id: "keep",
    }


async def test_combined_options_flow_same_name_save_allowed(
    hass: HomeAssistant,
) -> None:
    """Options flow save with unchanged name is allowed (uid == self.config_entry uid)."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Same Name",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Same Name",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
        },
        entry_id="combined_same_name_eid",
        unique_id=f"{DOMAIN}_combined_same_name",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "combined_name": "Same Name",
            "Group A": NE_OVERRIDE_KEEP,
            "Group B": NE_OVERRIDE_KEEP,
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert combined.data[CONF_GROUP_NAME] == "Same Name"


async def test_combined_options_flow_non_keep_override_prepopulates(
    hass: HomeAssistant,
) -> None:
    """Options flow schema defaults reflect stored non-keep overrides."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Override Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Override Combined",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
            CONF_COMBINED_GROUPS_OVERRIDES: {
                entry_a.entry_id: NE_OVERRIDE_ALL_ESSENTIAL
            },
        },
        entry_id="combined_m1_test",
        unique_id=f"{DOMAIN}_combined_m1_test",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    assert result["type"] == FlowResultType.FORM
    schema_defaults = {str(k): k.default() for k in result["data_schema"].schema}
    assert schema_defaults.get("Group A") == NE_OVERRIDE_ALL_ESSENTIAL
    assert schema_defaults.get("Group B") == NE_OVERRIDE_KEEP


async def test_combined_options_flow_preserves_unloaded_groups(
    hass: HomeAssistant,
) -> None:
    """Options flow save preserves groups not currently LOADED (e.g. transient error).

    Covers both branches: unloaded eid WITH stored override and WITHOUT.
    """
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])
    unloaded_eid = "unloaded_group_eid"
    unloaded_no_override_eid = "unloaded_no_override_eid"

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Preserve Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Preserve Combined",
            CONF_COMBINED_GROUPS: [
                entry_a.entry_id,
                entry_b.entry_id,
                unloaded_eid,
                unloaded_no_override_eid,
            ],
            CONF_COMBINED_GROUPS_OVERRIDES: {
                entry_a.entry_id: NE_OVERRIDE_KEEP,
                entry_b.entry_id: NE_OVERRIDE_KEEP,
                unloaded_eid: NE_OVERRIDE_ALL_ESSENTIAL,
                # unloaded_no_override_eid intentionally absent
            },
        },
        entry_id="combined_preserve_test",
        unique_id=f"{DOMAIN}_combined_preserve_test",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    # unloaded eids are NOT in the schema (not LOADED group entries)
    schema_keys = [str(k) for k in result["data_schema"].schema]
    assert "Group A" in schema_keys
    assert "Group B" in schema_keys

    # The two unloaded eids are transient (real entries, just not LOADED): the
    # prune keeps an unloaded id ONLY if async_get_entry still finds it. Simulate
    # "still exists but unloaded" by making async_get_entry truthy for them.
    _real_get = hass.config_entries.async_get_entry

    def _get_entry(eid):
        if eid in (unloaded_eid, unloaded_no_override_eid):
            return object()  # exists (transient-unloaded) → preserve
        return _real_get(eid)

    with patch.object(hass.config_entries, "async_get_entry", side_effect=_get_entry):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "combined_name": "Preserve Combined",
                "Group A": NE_OVERRIDE_KEEP,
                "Group B": NE_OVERRIDE_KEEP,
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    # Loaded groups still present
    assert entry_a.entry_id in combined.data[CONF_COMBINED_GROUPS]
    assert entry_b.entry_id in combined.data[CONF_COMBINED_GROUPS]
    # Both unloaded groups preserved
    assert unloaded_eid in combined.data[CONF_COMBINED_GROUPS]
    assert unloaded_no_override_eid in combined.data[CONF_COMBINED_GROUPS]
    # Unloaded group with stored override carries it forward
    assert (
        combined.data[CONF_COMBINED_GROUPS_OVERRIDES][unloaded_eid]
        == NE_OVERRIDE_ALL_ESSENTIAL
    )
    # Unloaded group without stored override is not in overrides
    assert unloaded_no_override_eid not in combined.data[CONF_COMBINED_GROUPS_OVERRIDES]


async def test_combined_options_flow_drops_deleted_member_on_save(
    hass: HomeAssistant,
) -> None:
    """Editing a combined does NOT re-persist a DELETED member id. The old flow
    preserved every not-loaded id, re-writing dead ids forever (the stale-ref
    bug); now a not-loaded id is kept ONLY if its config entry still exists.

    `dead_eid` has no config entry (async_get_entry → None), so the save drops it
    and its override. Mutation: remove the async_get_entry guard in the preserve
    loop → dead_eid survives → this test reds.
    """
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])
    dead_eid = "deleted_member_eid"  # no config entry — genuinely gone

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Edit Drops Dead",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Edit Drops Dead",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id, dead_eid],
            CONF_COMBINED_GROUPS_OVERRIDES: {
                entry_a.entry_id: NE_OVERRIDE_KEEP,
                dead_eid: NE_OVERRIDE_ALL_ESSENTIAL,
            },
        },
        entry_id="combined_edit_drops",
        unique_id=f"{DOMAIN}_combined_edit_drops",
    )
    combined.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "combined_name": "Edit Drops Dead",
            "Group A": NE_OVERRIDE_KEEP,
            "Group B": NE_OVERRIDE_KEEP,
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry_a.entry_id in combined.data[CONF_COMBINED_GROUPS]
    assert entry_b.entry_id in combined.data[CONF_COMBINED_GROUPS]
    # The deleted member and its override are NOT carried forward.
    assert dead_eid not in combined.data[CONF_COMBINED_GROUPS]
    assert dead_eid not in combined.data[CONF_COMBINED_GROUPS_OVERRIDES]


async def test_combined_options_flow_unloaded_groups_count_toward_minimum(
    hass: HomeAssistant,
) -> None:
    """Unloaded groups count toward the <2 minimum in options flow.

    User excludes all loaded groups; 2 unloaded groups satisfy minimum so save succeeds.
    """
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])
    unloaded_eid_1 = "unloaded_eid_1"
    unloaded_eid_2 = "unloaded_eid_2"

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Min Test Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Min Test Combined",
            CONF_COMBINED_GROUPS: [
                entry_a.entry_id,
                entry_b.entry_id,
                unloaded_eid_1,
                unloaded_eid_2,
            ],
            CONF_COMBINED_GROUPS_OVERRIDES: {
                entry_a.entry_id: NE_OVERRIDE_KEEP,
                entry_b.entry_id: NE_OVERRIDE_KEEP,
                unloaded_eid_1: NE_OVERRIDE_KEEP,
                unloaded_eid_2: NE_OVERRIDE_KEEP,
            },
        },
        entry_id="combined_min_test",
        unique_id=f"{DOMAIN}_combined_min_test",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    # User excludes both loaded groups — 2 unloaded groups still satisfy minimum.
    # The unloaded ids are transient (exist but not LOADED): make async_get_entry
    # find them so the prune preserves them (a deleted id would be dropped).
    _real_get = hass.config_entries.async_get_entry

    def _get_entry(eid):
        if eid in (unloaded_eid_1, unloaded_eid_2):
            return object()
        return _real_get(eid)

    with patch.object(hass.config_entries, "async_get_entry", side_effect=_get_entry):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "combined_name": "Min Test Combined",
                "Group A": NE_OVERRIDE_EXCLUDED,
                "Group B": NE_OVERRIDE_EXCLUDED,
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    # Loaded groups excluded, unloaded groups preserved
    assert entry_a.entry_id not in combined.data[CONF_COMBINED_GROUPS]
    assert entry_b.entry_id not in combined.data[CONF_COMBINED_GROUPS]
    assert unloaded_eid_1 in combined.data[CONF_COMBINED_GROUPS]
    assert unloaded_eid_2 in combined.data[CONF_COMBINED_GROUPS]


async def test_combined_options_flow_rename_collision_blocked(
    hass: HomeAssistant,
) -> None:
    """Options flow rename is blocked when new name collides with existing combined entry."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    combined_x = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Combined X",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Combined X",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
        },
        entry_id="combined_x_eid",
        unique_id=f"{DOMAIN}_combined_combined_x",
    )
    combined_y = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Combined Y",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Combined Y",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
        },
        entry_id="combined_y_eid",
        unique_id=f"{DOMAIN}_combined_combined_y",
    )
    combined_x.add_to_hass(hass)
    combined_y.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        # Only need to set up combined_x (the entry under test); combined_y just
        # needs to be registered in hass for async_entry_for_domain_unique_id to find it.
        await hass.config_entries.async_setup(combined_x.entry_id)
        await hass.async_block_till_done()

    # Try to rename combined_x to "Combined Y" (combined_y's name)
    result = await hass.config_entries.options.async_init(combined_x.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "combined_name": "Combined Y",
            "Group A": NE_OVERRIDE_KEEP,
            "Group B": NE_OVERRIDE_KEEP,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"].get("combined_name") == "already_configured"
    # combined_x must not have been renamed
    assert combined_x.title == "Combined X"
    assert combined_x.unique_id == f"{DOMAIN}_combined_combined_x"


async def test_combined_options_flow_empty_name_error(hass: HomeAssistant) -> None:
    """Combined options flow returns error when group name is empty."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="My Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "My Combined",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
        },
        entry_id="combined_err1",
        unique_id=f"{DOMAIN}_combined_err1",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "combined_name": "   ",
            "Group A": "keep",
            "Group B": "keep",
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["combined_name"] == "empty_group_name"
    schema_defaults = {str(k): k.default() for k in result["data_schema"].schema}
    assert schema_defaults.get("Group A") == "keep"
    assert schema_defaults.get("Group B") == "keep"


async def test_combined_options_flow_not_enough_groups_error(
    hass: HomeAssistant,
) -> None:
    """Combined options flow returns error when fewer than 2 groups selected."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="My Combined",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "My Combined",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
        },
        entry_id="combined_err2",
        unique_id=f"{DOMAIN}_combined_err2",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "combined_name": "Valid Name",
            "Group A": "keep",
            "Group B": "excluded",
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == "not_enough_groups_selected"
    # Re-shown form must preserve the submitted values as defaults
    schema_defaults = {str(k): k.default() for k in result["data_schema"].schema}
    assert schema_defaults.get("combined_name") == "Valid Name"
    assert schema_defaults.get("Group A") == "keep"
    assert schema_defaults.get("Group B") == "excluded"


async def test_battery_auto_detection_via_device_registry(
    hass: HomeAssistant,
) -> None:
    """Battery detection finds battery sensor via device registry in config flow.

    Also covers the 'continue' branch that skips the monitored entity itself
    when iterating device registry entries.
    """
    from unittest.mock import MagicMock, patch

    from homeassistant.components.sensor import SensorDeviceClass

    # self-entry: same entity_id as monitored — must be skipped (line 314 continue)
    mock_self_entry = MagicMock()
    mock_self_entry.entity_id = "lock.front_door"
    mock_self_entry.original_device_class = None
    mock_self_entry.device_class = None

    mock_bat_entry = MagicMock()
    mock_bat_entry.entity_id = "sensor.lock_battery"
    mock_bat_entry.original_device_class = SensorDeviceClass.BATTERY
    mock_bat_entry.device_class = SensorDeviceClass.BATTERY

    mock_monitored_entry = MagicMock()
    mock_monitored_entry.device_id = "device_abc"

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = mock_monitored_entry

    hass.states.async_set("sensor.lock_battery", "72")

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_self_entry, mock_bat_entry],
        ),
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "Lock Group", ["lock.front_door"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


async def test_battery_auto_detection_via_device_registry_options_flow(
    hass: HomeAssistant,
    mock_config_entry,
) -> None:
    """Battery detection via device registry in options flow covers lines 479-491.

    Submits options with battery_threshold > 0 so _detect_battery_entity is called.
    Two passes:
    1. self-entry returned first — hits the continue branch (line 480)
    2. a non-battery entry returned — falls through to naming convention (line 491)
    """
    from unittest.mock import MagicMock, patch

    from homeassistant.components.sensor import SensorDeviceClass

    # self-entry: same entity_id as monitored — must be skipped (continue, line 480)
    mock_self_entry = MagicMock()
    mock_self_entry.entity_id = "binary_sensor.device_a"
    mock_self_entry.original_device_class = None
    mock_self_entry.device_class = None

    # Non-battery sibling entry — not skipped but no battery class → falls through
    mock_other_entry = MagicMock()
    mock_other_entry.entity_id = "sensor.device_a_signal"
    mock_other_entry.original_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    mock_other_entry.device_class = None

    mock_monitored_entry = MagicMock()
    mock_monitored_entry.device_id = "device_xyz"

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = mock_monitored_entry

    mock_config_entry.add_to_hass(hass)
    # Set battery state so naming-convention fallback (line 491) is hit
    hass.states.async_set("sensor.device_a_battery", "80")
    # Set battery state so naming-convention fallback (line 491) is also hit
    hass.states.async_set("sensor.device_a_battery", "80")

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_self_entry, mock_other_entry],
        ),
    ):
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "init"

        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: [
                    "binary_sensor.device_a",
                    "binary_sensor.device_b",
                    "binary_sensor.device_c",
                ],
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    # With battery_threshold > 0, should proceed to battery_mapping step
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


async def test_battery_auto_detection_registry_success_options_flow(
    hass: HomeAssistant,
    mock_config_entry,
) -> None:
    """Options flow _detect_battery_entity returns registry entity (line 485)."""
    from unittest.mock import MagicMock, patch

    from homeassistant.components.sensor import SensorDeviceClass

    mock_bat_entry = MagicMock()
    mock_bat_entry.entity_id = "sensor.device_a_battery"
    mock_bat_entry.original_device_class = SensorDeviceClass.BATTERY
    mock_bat_entry.device_class = SensorDeviceClass.BATTERY

    mock_monitored_entry = MagicMock()
    mock_monitored_entry.device_id = "device_xyz"

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = mock_monitored_entry

    mock_config_entry.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_bat_entry],
        ),
    ):
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: [
                    "binary_sensor.device_a",
                    "binary_sensor.device_b",
                    "binary_sensor.device_c",
                ],
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


# ---------------------------------------------------------------------------
# use_device_names config flow
# ---------------------------------------------------------------------------


async def test_advanced_step_includes_use_device_names_field(
    hass: HomeAssistant,
) -> None:
    """Advanced step schema exposes the use_device_names field."""
    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "UDN Group", ["binary_sensor.test"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "advanced"
    schema_keys = {
        k.schema if hasattr(k, "schema") else k for k in result["data_schema"].schema
    }
    assert CONF_USE_DEVICE_NAMES in schema_keys


async def test_advanced_step_stores_use_device_names_true(
    hass: HomeAssistant,
) -> None:
    """Submitting advanced step with use_device_names=True persists the value."""
    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "UDN True Group", ["binary_sensor.test"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_USE_DEVICE_NAMES: True,
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_USE_DEVICE_NAMES] is True


async def test_advanced_step_defaults_use_device_names_false(
    hass: HomeAssistant,
) -> None:
    """Omitting use_device_names from advanced step defaults it to False."""
    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "UDN Default Group", ["binary_sensor.test"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                # CONF_USE_DEVICE_NAMES intentionally omitted
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"].get(CONF_USE_DEVICE_NAMES, DEFAULT_USE_DEVICE_NAMES) is False


async def test_options_flow_includes_use_device_names(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options flow init step schema includes use_device_names field."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"
    schema_keys = {
        k.schema if hasattr(k, "schema") else k for k in result["data_schema"].schema
    }
    assert CONF_USE_DEVICE_NAMES in schema_keys


async def test_options_flow_updates_use_device_names(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Submitting options flow with use_device_names=True updates config entry data."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            CONF_USE_DEVICE_NAMES: True,
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.data[CONF_USE_DEVICE_NAMES] is True


class TestUseDeviceNamesConfigFlow:
    """Tests for use_device_names option in config flow."""

    async def test_use_device_names_in_options_flow(self, hass):
        """Test use_device_names flag survives options flow round-trip."""
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.entity_availability.const import (
            CONF_AVAILABILITY_WINDOWS,
            CONF_BAD_STATES,
            CONF_BATTERY_ENTITY_MAP,
            CONF_BATTERY_THRESHOLD,
            CONF_COOLDOWN,
            CONF_ENTITIES,
            CONF_ENTRY_TYPE,
            CONF_GROUP_NAME,
            CONF_RECOVERY_WINDOW,
            CONF_STALENESS_THRESHOLD,
            CONF_USE_DEVICE_NAMES,
            DEFAULT_AVAILABILITY_WINDOWS,
            DEFAULT_BAD_STATES,
            DEFAULT_COOLDOWN,
            DEFAULT_RECOVERY_WINDOW,
            DEFAULT_STALENESS_THRESHOLD,
            DOMAIN,
            ENTRY_TYPE_GROUP,
        )

        entry = MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Test",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: "Test",
                CONF_ENTITIES: ["binary_sensor.test"],
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_BATTERY_ENTITY_MAP: {},
                CONF_RECOVERY_WINDOW: DEFAULT_RECOVERY_WINDOW,
                CONF_USE_DEVICE_NAMES: False,
            },
            entry_id="test_options_entry",
        )
        entry.add_to_hass(hass)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] == "form"
        schema_keys = [str(k) for k in result["data_schema"].schema]
        assert any("use_device_names" in k for k in schema_keys)


# ---------------------------------------------------------------------------
# Branch coverage: _detect_battery_entity config flow (lines 320->328, 323->320, 329->334)
# ---------------------------------------------------------------------------


async def test_detect_battery_entity_device_has_no_battery_entity(
    hass: HomeAssistant,
) -> None:
    """Device registry entry exists but has no battery-class entity — falls to guessed name path.

    Covers: 320->328 (loop exhausted with no battery entity),
            323->320 (self-entity skipped via continue).
    Guessed name also absent so _detect_battery_entity returns "".
    """
    from unittest.mock import MagicMock, patch

    mock_self_entry = MagicMock()
    mock_self_entry.entity_id = "binary_sensor.no_bat_device"
    mock_self_entry.original_device_class = None
    mock_self_entry.device_class = None

    mock_sibling = MagicMock()
    mock_sibling.entity_id = "sensor.no_bat_device_temperature"
    mock_sibling.original_device_class = "temperature"
    mock_sibling.device_class = "temperature"

    mock_reg_entry = MagicMock()
    mock_reg_entry.device_id = "dev_no_bat"

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = mock_reg_entry

    # No guessed battery state
    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_self_entry, mock_sibling],
        ),
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "NoBat Group", ["binary_sensor.no_bat_device"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


async def test_detect_battery_entity_guessed_name_found_in_config_flow(
    hass: HomeAssistant,
) -> None:
    """Guessed sensor.<slug>_battery is found in state — returned by _detect_battery_entity.

    Covers: 329->334 branch where guessed entity EXISTS and is returned.
    Uses no registry entry so loop is skipped entirely.
    """
    from unittest.mock import MagicMock, patch

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None  # no registry entry

    hass.states.async_set("sensor.motion_sensor_battery", "42")

    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "Motion Group", ["binary_sensor.motion_sensor"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


# ---------------------------------------------------------------------------
# Branch coverage: options flow _detect_battery_entity (lines 474->476, 502->507)
# ---------------------------------------------------------------------------


async def test_options_flow_detect_battery_entity_no_existing_map(
    hass: HomeAssistant,
    mock_config_entry,
) -> None:
    """Options flow calls _detect_battery_entity when no existing map default.

    Covers: 493->496 (entity absent from existing_map triggers detect call),
            502->507 (guessed battery state found in options flow variant).
    """
    from unittest.mock import MagicMock, patch

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None  # no registry entry

    mock_config_entry.add_to_hass(hass)
    hass.states.async_set("sensor.device_a_battery", "77")

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
    ):
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: ["binary_sensor.device_a"],
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


async def test_detect_battery_entity_no_device_id_no_guessed_state(
    hass: HomeAssistant,
) -> None:
    """No device_id and no guessed battery state — _detect_battery_entity returns ''.

    Covers: 329->334 (guessed entity absent → fall through to return '').
    """
    from unittest.mock import MagicMock, patch

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None  # no registry entry

    # Do NOT set sensor.no_bat_sensor_battery state

    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "No Bat Group", ["sensor.no_bat_sensor"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


async def test_options_flow_detect_battery_no_guessed_state(
    hass: HomeAssistant,
    mock_config_entry,
) -> None:
    """Options flow: no existing map, no guessed battery state — returns ''.

    Covers: 493->496 (entity absent from map → detect called) and 502->507
            (no guessed state → return '').
    """
    from unittest.mock import MagicMock, patch

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None  # no registry entry

    mock_config_entry.add_to_hass(hass)
    # Do NOT set sensor.device_a_battery state

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: ["binary_sensor.device_a"],
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


async def test_detect_battery_entity_guessed_state_absent_returns_empty(
    hass: HomeAssistant,
) -> None:
    """_detect_battery_entity returns '' when no guessed battery state found.

    Covers: 329->334 (guessed entity absent → condition False → return '').
    Entity has device_id but device loop finds no battery class.
    No guessed battery state in hass.states.
    """
    from unittest.mock import MagicMock, patch

    mock_sibling = MagicMock()
    mock_sibling.entity_id = "sensor.door_lock_temperature"
    mock_sibling.original_device_class = "temperature"
    mock_sibling.device_class = "temperature"

    mock_reg_entry = MagicMock()
    mock_reg_entry.device_id = "dev_door"

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = mock_reg_entry

    # No guessed state (sensor.door_lock_battery not set)
    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_sibling],
        ),
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "Door Group", ["lock.door_lock"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


async def test_options_flow_existing_map_default_skips_detect(
    hass: HomeAssistant,
    mock_config_entry,
) -> None:
    """Options flow: entity has existing map default — _detect_battery_entity skipped.

    Covers: 493->494 (entity present in existing_map → skip detect call).
    """
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.entity_availability.const import (
        CONF_RECOVERY_WINDOW,
        DEFAULT_RECOVERY_WINDOW,
    )

    # Create entry with populated CONF_BATTERY_ENTITY_MAP
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: "Test",
            CONF_ENTITIES: ["binary_sensor.device_a"],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 20,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            CONF_BATTERY_ENTITY_MAP: {
                "binary_sensor.device_a": "sensor.device_a_battery"
            },
            CONF_RECOVERY_WINDOW: DEFAULT_RECOVERY_WINDOW,
            CONF_USE_DEVICE_NAMES: False,
        },
        entry_id="test_existing_map",
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: ["binary_sensor.device_a"],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 20,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
        },
    )

    # Should reach the no-new battery_mapping step (the only entity is already
    # mapped → not new) without calling _detect_battery_entity
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping_no_new"


async def test_options_flow_no_guessed_state_returns_empty(
    hass: HomeAssistant,
    mock_config_entry,
) -> None:
    """Options flow: _detect_battery_entity returns '' — guessed state absent.

    Covers: 502->507 (guessed entity absent → condition False → return '').
    """
    from unittest.mock import MagicMock, patch

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None  # no registry entry

    mock_config_entry.add_to_hass(hass)
    # No guessed battery state

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: ["binary_sensor.device_a"],
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery_mapping"


# ---------------------------------------------------------------------------
# Options flow: explicitly cleared battery mappings
# ---------------------------------------------------------------------------


def _schema_marker(data_schema, key: str):
    """Return the schema marker for *key*, failing if it is missing."""
    for marker in data_schema.schema:
        if str(marker) == key:
            return marker
    raise AssertionError(f"{key} missing from schema: {list(data_schema.schema)}")


async def _open_battery_mapping(
    hass: HomeAssistant, entry, entities: list[str], expected_step="battery_mapping"
):
    """Run the options init step for *entry* and return the battery_mapping form."""
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: entities,
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 20,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
        },
    )
    assert result["step_id"] == expected_step
    return result


async def test_options_flow_cleared_battery_map_not_repopulated(
    hass: HomeAssistant,
    mock_config_data,
) -> None:
    """An explicitly cleared battery mapping is not re-suggested nor re-added."""
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data={
            **mock_config_data,
            CONF_ENTITIES: ["binary_sensor.device_a"],
            CONF_BATTERY_THRESHOLD: 20,
            CONF_BATTERY_ENTITY_MAP: {"binary_sensor.device_a": ""},
        },
        entry_id="test_cleared_battery_map",
    )
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.device_a_battery", "77")

    result = await _open_battery_mapping(
        hass, entry, ["binary_sensor.device_a"], expected_step="battery_mapping_no_new"
    )

    marker = _schema_marker(result["data_schema"], "binary_sensor.device_a")
    assert not (marker.description or {}).get("suggested_value")

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.data[CONF_BATTERY_ENTITY_MAP] == {"binary_sensor.device_a": ""}


async def test_options_flow_entity_absent_from_map_is_detected(
    hass: HomeAssistant,
    mock_config_data,
) -> None:
    """Entities absent from the map are auto-detected; cleared ones are not."""
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data={
            **mock_config_data,
            CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
            CONF_BATTERY_THRESHOLD: 20,
            CONF_BATTERY_ENTITY_MAP: {"binary_sensor.device_a": ""},
        },
        entry_id="test_absent_battery_map",
    )
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.device_a_battery", "77")
    hass.states.async_set("sensor.device_b_battery", "88")

    result = await _open_battery_mapping(
        hass, entry, ["binary_sensor.device_a", "binary_sensor.device_b"]
    )

    absent = _schema_marker(result["data_schema"], "binary_sensor.device_b")
    assert absent.description == {"suggested_value": "sensor.device_b_battery"}

    cleared = _schema_marker(result["data_schema"], "binary_sensor.device_a")
    assert not (cleared.description or {}).get("suggested_value")


async def test_options_flow_new_entities_listed_in_description(
    hass: HomeAssistant,
    mock_config_data,
) -> None:
    """New (unmapped) entities are named in the battery_mapping description.

    One saved mapping + one brand-new entity: the new one is listed in
    description_placeholders (by full entity_id, one per markdown line), the
    saved one is not, and the sentence-carrying step_id is used.
    """
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data={
            **mock_config_data,
            CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
            CONF_BATTERY_THRESHOLD: 20,
            CONF_BATTERY_ENTITY_MAP: {
                "binary_sensor.device_a": "sensor.device_a_battery"
            },
        },
        entry_id="test_new_entities_desc",
    )
    entry.add_to_hass(hass)
    hass.states.async_set(
        "binary_sensor.device_b", "on", {"friendly_name": "Hallway Sensor"}
    )
    hass.states.async_set("sensor.device_b_battery", "88")

    result = await _open_battery_mapping(
        hass, entry, ["binary_sensor.device_a", "binary_sensor.device_b"]
    )

    placeholders = result["description_placeholders"]
    # New entity listed by full entity_id on its own markdown line; the saved
    # one is absent. entity_id (not friendly_name) keeps the domain prefix.
    assert "- binary_sensor.device_b" in placeholders["new_entities"]
    assert "binary_sensor.device_a" not in placeholders["new_entities"]


async def test_options_flow_no_new_entities_uses_no_new_step(
    hass: HomeAssistant,
    mock_config_data,
) -> None:
    """All entities already mapped → no-new step variant, no placeholder."""
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data={
            **mock_config_data,
            CONF_ENTITIES: ["binary_sensor.device_a"],
            CONF_BATTERY_THRESHOLD: 20,
            CONF_BATTERY_ENTITY_MAP: {
                "binary_sensor.device_a": "sensor.device_a_battery"
            },
        },
        entry_id="test_no_new_entities_step",
    )
    entry.add_to_hass(hass)

    result = await _open_battery_mapping(
        hass,
        entry,
        ["binary_sensor.device_a"],
        expected_step="battery_mapping_no_new",
    )

    assert not (result.get("description_placeholders") or {}).get("new_entities")


# ---------------------------------------------------------------------------
# Non-essential entities config flow tests
# ---------------------------------------------------------------------------


async def test_group_step_stores_non_essential(hass: HomeAssistant) -> None:
    """non_essential_entities submitted in group step is stored in entry data."""
    from custom_components.entity_availability.const import (
        CONF_NON_ESSENTIAL_ENTITIES,
        CONF_RECOVERY_WINDOW,
        DEFAULT_RECOVERY_WINDOW,
    )

    result = await _init_flow(hass)
    result = await _step_group(
        hass,
        result["flow_id"],
        "Test Group",
        ["binary_sensor.device_b"],
        non_essential=["binary_sensor.device_a"],
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: ["today", "7d"],
                CONF_RECOVERY_WINDOW: DEFAULT_RECOVERY_WINDOW,
                CONF_USE_DEVICE_NAMES: False,
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_NON_ESSENTIAL_ENTITIES] == ["binary_sensor.device_a"]


async def test_group_step_defaults_non_essential_empty(hass: HomeAssistant) -> None:
    """Omitting non_essential_entities in group step stores empty list."""
    from custom_components.entity_availability.const import (
        CONF_NON_ESSENTIAL_ENTITIES,
        CONF_RECOVERY_WINDOW,
        DEFAULT_RECOVERY_WINDOW,
    )

    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "Test Group", ["binary_sensor.device_a"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: ["today", "7d"],
                CONF_RECOVERY_WINDOW: DEFAULT_RECOVERY_WINDOW,
                CONF_USE_DEVICE_NAMES: False,
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"].get(CONF_NON_ESSENTIAL_ENTITIES, []) == []


async def test_options_flow_edits_non_essential(
    hass: HomeAssistant, mock_config_data
) -> None:
    """Options flow round-trip stores non_essential_entities."""
    from custom_components.entity_availability.const import CONF_NON_ESSENTIAL_ENTITIES

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data={
            **mock_config_data,
            CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
        },
        entry_id="test_ne_opts",
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: ["binary_sensor.device_a"],
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: ["today", "7d"],
                CONF_USE_DEVICE_NAMES: False,
                CONF_NON_ESSENTIAL_ENTITIES: ["binary_sensor.device_b"],
            },
        )
    assert entry.data[CONF_NON_ESSENTIAL_ENTITIES] == ["binary_sensor.device_b"]


async def test_group_step_duplicate_entities_error(hass: HomeAssistant) -> None:
    """Group step rejects an entity that appears in both monitored and non-essential."""
    from custom_components.entity_availability.const import CONF_NON_ESSENTIAL_ENTITIES

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_GROUP}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_GROUP_NAME: "Test Group",
            CONF_ENTITIES: ["binary_sensor.device_a"],
            CONF_NON_ESSENTIAL_ENTITIES: ["binary_sensor.device_a"],
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITIES: "duplicate_entities"}


async def test_options_flow_duplicate_entities_error(
    hass: HomeAssistant, mock_config_data
) -> None:
    """Options flow rejects an entity in both monitored and non-essential lists."""
    from custom_components.entity_availability.const import CONF_NON_ESSENTIAL_ENTITIES

    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data={
            **mock_config_data,
            CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
        },
        entry_id="test_ne_dup",
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: ["binary_sensor.device_a"],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: ["today", "7d"],
            CONF_USE_DEVICE_NAMES: False,
            CONF_NON_ESSENTIAL_ENTITIES: ["binary_sensor.device_a"],
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITIES: "duplicate_entities"}


# ---------------------------------------------------------------------------
# Signal strength config flow tests
# ---------------------------------------------------------------------------


async def test_advanced_signal_enabled_goes_to_signal_mapping(
    hass: HomeAssistant,
) -> None:
    """Enabling signal_enabled in advanced step routes to signal_mapping step."""
    from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "Signal Group", ["binary_sensor.a"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: 0,
        },
    )
    assert result["step_id"] == "advanced"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            CONF_SIGNAL_ENABLED: True,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "signal_mapping"


async def test_advanced_signal_disabled_skips_signal_mapping(
    hass: HomeAssistant,
) -> None:
    """Leaving signal_enabled=False skips the signal_mapping step."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "No Signal Group", ["binary_sensor.a"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: 0,
        },
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: False,
            },
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SIGNAL_ENTITY_MAP] == {}


async def test_signal_mapping_stores_sensor_and_network_type(
    hass: HomeAssistant,
) -> None:
    """Signal mapping step stores sensor + network_type for each entity."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "WiFi Group", ["binary_sensor.a", "binary_sensor.b"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: 0,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            CONF_SIGNAL_ENABLED: True,
        },
    )
    assert result["step_id"] == "signal_mapping"

    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "binary_sensor.a": "sensor.a_rssi",
                "binary_sensor.a#network": "wifi",
                # b left empty → not in map
            },
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    signal_map = result["data"][CONF_SIGNAL_ENTITY_MAP]
    assert signal_map["binary_sensor.a"] == {
        "sensor": "sensor.a_rssi",
        "network_type": "wifi",
    }
    assert "binary_sensor.b" not in signal_map


async def test_signal_mapping_empty_network_type_falls_back_to_generic(
    hass: HomeAssistant,
) -> None:
    """Empty string network_type falls back to 'generic' instead of being stored as ''."""
    from custom_components.entity_availability.config_flow import (
        _build_signal_map_from_input,
    )

    result = _build_signal_map_from_input(
        ["binary_sensor.x"],
        {
            "binary_sensor.x": "sensor.x_rssi",
            "binary_sensor.x#network": "",
        },
    )
    assert result["binary_sensor.x"]["network_type"] == "generic"

    """With both battery > 0 and signal_enabled, flow goes battery_mapping → signal_mapping → entry."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    result = await _init_flow(hass)
    result = await _step_group(
        hass, result["flow_id"], "Both Group", ["binary_sensor.a"]
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: 0,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BATTERY_THRESHOLD: 20,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            CONF_SIGNAL_ENABLED: True,
        },
    )
    assert result["step_id"] == "battery_mapping"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "signal_mapping"

    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "binary_sensor.a": "sensor.a_rssi",
                "binary_sensor.a#network": "zigbee_lqi",
            },
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert (
        result["data"][CONF_SIGNAL_ENTITY_MAP]["binary_sensor.a"]["network_type"]
        == "zigbee_lqi"
    )


async def test_options_flow_signal_enabled_goes_to_signal_mapping(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options flow routes to signal_mapping when signal_enabled toggled on."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
    )

    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] == FlowResultType.FORM

    current = mock_config_entry.data
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: list(current.get(CONF_ENTITIES, [])),
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )
    assert result["step_id"] == "signal_mapping"


async def test_options_flow_battery_then_signal_chain(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options flow: battery_mapping with signal_enabled=True chains to signal_mapping and submits."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    current = mock_config_entry.data

    # Submit init step with battery > 0 AND signal enabled
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: list(current.get(CONF_ENTITIES, [])),
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
                CONF_BATTERY_THRESHOLD: 20,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )
    assert result["step_id"] == "battery_mapping"

    # Submit battery mapping → should chain to signal_mapping
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["step_id"] == "signal_mapping"

    # Submit signal mapping → should create entry
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                f"{current.get(CONF_ENTITIES, ['binary_sensor.device_a'])[0]}": "sensor.rssi",
                f"{current.get(CONF_ENTITIES, ['binary_sensor.device_a'])[0]}#network": "wifi",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.data.get(CONF_SIGNAL_ENTITY_MAP) is not None


# ---------------------------------------------------------------------------
# _detect_signal_entity — config flow and options flow coverage
# ---------------------------------------------------------------------------


async def test_detect_signal_entity_via_device_class(hass: HomeAssistant) -> None:
    """_detect_signal_entity finds sibling with SIGNAL_STRENGTH device class."""
    from unittest.mock import MagicMock, patch

    from homeassistant.components.sensor import SensorDeviceClass

    mock_signal_ent = MagicMock()
    mock_signal_ent.entity_id = "sensor.boiler_linkquality"
    mock_signal_ent.original_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    mock_signal_ent.device_class = None

    mock_ent_reg = MagicMock()
    mock_entry = MagicMock()
    mock_entry.device_id = "device_abc"
    mock_ent_reg.async_get.return_value = mock_entry

    def _entries_for_device(reg, device_id):
        return [mock_signal_ent]

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            side_effect=_entries_for_device,
        ),
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "Signal Test", ["binary_sensor.boiler"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
            },
        )
        from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    assert result["step_id"] == "signal_mapping"
    # Schema should have a suggested value for the detected signal entity
    schema_keys = [str(k) for k in result["data_schema"].schema]
    assert any("#network" in k for k in schema_keys)


def test_infer_network_type_linkquality():
    """_infer_network_type maps _linkquality suffix to zigbee_lqi."""
    from custom_components.entity_availability.helpers import (
        infer_network_type as _infer_network_type,
    )

    assert _infer_network_type("sensor.balcony_light_linkquality") == "zigbee_lqi"
    assert _infer_network_type("sensor.device_lqi") == "zigbee_lqi"
    assert _infer_network_type("sensor.device_rssi") == "generic"
    assert _infer_network_type("sensor.device_signal") == "generic"
    assert _infer_network_type("sensor.device_signal_strength") == "generic"


async def test_detect_signal_entity_via_naming_convention_linkquality(
    hass: HomeAssistant,
) -> None:
    """_detect_signal_entity finds *_linkquality sensor by naming convention."""
    from unittest.mock import MagicMock, patch

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None  # no registry entry

    hass.states.async_set("sensor.boiler_high_flood_sensor_linkquality", "120")

    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass,
            result["flow_id"],
            "Zigbee Group",
            ["binary_sensor.boiler_high_flood_sensor"],
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
            },
        )
        from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    assert result["step_id"] == "signal_mapping"


async def test_detect_signal_entity_strips_last_updated_suffix(
    hass: HomeAssistant,
) -> None:
    """_detect_signal_entity strips _last_updated before naming convention fallback."""
    from unittest.mock import MagicMock, patch

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None

    hass.states.async_set("sensor.boiler_high_flood_sensor_linkquality", "120")

    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        from custom_components.entity_availability.config_flow import (
            _detect_signal_entity,
        )

        result = _detect_signal_entity(
            hass, "sensor.boiler_high_flood_sensor_last_updated"
        )
        assert result == "sensor.boiler_high_flood_sensor_linkquality"


async def test_detect_signal_entity_no_match_returns_empty(
    hass: HomeAssistant,
) -> None:
    """_detect_signal_entity returns empty string when nothing found."""
    from unittest.mock import MagicMock, patch

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None

    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "No Signal Group", ["binary_sensor.unknown_device"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
            },
        )
        from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    # No suggestion but step still shows
    assert result["step_id"] == "signal_mapping"


async def test_options_flow_detect_signal_entity_naming_convention(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options flow _detect_signal_entity finds sensor via naming convention."""
    from unittest.mock import MagicMock, patch

    from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Pre-populate a signal sensor matching naming convention
    hass.states.async_set("sensor.device_a_rssi", "-60")

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None

    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        current = mock_config_entry.data
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: list(current.get(CONF_ENTITIES, [])),
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    assert result["step_id"] == "signal_mapping"


async def test_detect_signal_entity_skips_self_in_registry(hass: HomeAssistant) -> None:
    """_detect_signal_entity skips self when iterating device siblings."""
    from unittest.mock import MagicMock, patch

    from homeassistant.components.sensor import SensorDeviceClass

    # First sibling IS the monitored entity (triggers continue), second is signal sensor
    mock_self = MagicMock()
    mock_self.entity_id = "binary_sensor.boiler"
    mock_self.original_device_class = None
    mock_self.device_class = None

    mock_signal = MagicMock()
    mock_signal.entity_id = "sensor.boiler_linkquality"
    mock_signal.original_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    mock_signal.device_class = None

    mock_ent_reg = MagicMock()
    mock_entry = MagicMock()
    mock_entry.device_id = "dev_123"
    mock_ent_reg.async_get.return_value = mock_entry

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_self, mock_signal],
        ),
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "Skip Self Group", ["binary_sensor.boiler"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
            },
        )
        from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    assert result["step_id"] == "signal_mapping"


async def test_options_detect_signal_entity_skips_self_in_registry(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options flow _detect_signal_entity skips self when iterating device siblings."""
    from unittest.mock import MagicMock, patch

    from homeassistant.components.sensor import SensorDeviceClass

    from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    monitored = mock_config_entry.data.get(CONF_ENTITIES, ["binary_sensor.device_a"])
    first_entity = monitored[0]

    mock_self = MagicMock()
    mock_self.entity_id = first_entity
    mock_self.original_device_class = None
    mock_self.device_class = None

    mock_signal = MagicMock()
    mock_signal.entity_id = f"sensor.{first_entity.split('.')[1]}_rssi"
    mock_signal.original_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    mock_signal.device_class = None

    mock_ent_reg = MagicMock()
    mock_entry = MagicMock()
    mock_entry.device_id = "dev_456"
    mock_ent_reg.async_get.return_value = mock_entry

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_self, mock_signal],
        ),
    ):
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        current = mock_config_entry.data
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: list(current.get(CONF_ENTITIES, [])),
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    assert result["step_id"] == "signal_mapping"


async def test_options_flow_signal_map_preserves_untouched_entities(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options flow merges signal map — untouched entities keep their existing binding."""
    from custom_components.entity_availability.const import (
        CONF_SIGNAL_ENABLED,
        CONF_SIGNAL_ENTITY_MAP,
    )

    # Pre-configure: device_a has a signal binding, device_b has one too
    existing_signal_map = {
        "binary_sensor.device_a": {"sensor": "sensor.a_rssi", "network_type": "wifi"},
        "binary_sensor.device_b": {
            "sensor": "sensor.b_rssi",
            "network_type": "zigbee_lqi",
        },
    }
    data = dict(mock_config_entry.data)
    data[CONF_SIGNAL_ENABLED] = True
    data[CONF_SIGNAL_ENTITY_MAP] = existing_signal_map
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data=data,
        entry_id="signal_merge_test_entry",
        unique_id=f"{DOMAIN}_signal_merge_test",
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    # Submit options — only change device_a's network type, leave device_b blank
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )
    assert result["step_id"] == "signal_mapping"

    # Submit signal mapping: update device_a's network type, leave device_b sensor blank
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "binary_sensor.device_a": "sensor.a_rssi",
                "binary_sensor.device_a#network": "bluetooth",
                # device_b sensor left blank
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY

    final_map = entry.data.get(CONF_SIGNAL_ENTITY_MAP, {})
    # device_a updated to bluetooth
    assert final_map["binary_sensor.device_a"]["network_type"] == "bluetooth"
    # device_b sensor submitted as blank → mapping removed (explicit clear)
    assert "binary_sensor.device_b" not in final_map


async def test_options_detect_signal_entity_non_signal_sibling_skipped(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options _detect_signal_entity skips non-signal siblings and falls through to naming convention."""
    from unittest.mock import MagicMock, patch

    from homeassistant.components.sensor import SensorDeviceClass

    from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry", return_value=True
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Sibling with wrong device class (temperature, not signal) — should be skipped
    mock_non_signal = MagicMock()
    mock_non_signal.entity_id = "sensor.device_a_temperature"
    mock_non_signal.original_device_class = SensorDeviceClass.TEMPERATURE
    mock_non_signal.device_class = None

    mock_ent_reg = MagicMock()
    mock_entry = MagicMock()
    mock_entry.device_id = "dev_xyz"
    mock_ent_reg.async_get.return_value = mock_entry

    # No naming convention match either → empty suggestion
    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_non_signal],
        ),
    ):
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        current = mock_config_entry.data
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENTITIES: list(current.get(CONF_ENTITIES, [])),
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )
    assert result["step_id"] == "signal_mapping"


async def test_detect_signal_entity_no_naming_convention_match(
    hass: HomeAssistant,
) -> None:
    """_detect_signal_entity returns empty string when no naming convention sensor found."""
    from unittest.mock import MagicMock, patch

    from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

    mock_ent_reg = MagicMock()
    mock_ent_reg.async_get.return_value = None  # no registry entry

    # No *_linkquality, *_rssi etc. sensors in state
    with patch(
        "custom_components.entity_availability.helpers.er.async_get",
        return_value=mock_ent_reg,
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "No Match Group", ["binary_sensor.unknown_xyz"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    # No suggestion but still shows signal_mapping
    assert result["step_id"] == "signal_mapping"


async def test_detect_signal_entity_only_self_in_registry_falls_through(
    hass: HomeAssistant,
) -> None:
    """_detect_signal_entity falls through to naming convention when only self is in registry."""
    from unittest.mock import MagicMock, patch

    from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

    # Only sibling returned IS the monitored entity itself — loop continues and exits
    mock_self = MagicMock()
    mock_self.entity_id = "binary_sensor.boiler"
    mock_self.original_device_class = None
    mock_self.device_class = None

    mock_ent_reg = MagicMock()
    mock_entry = MagicMock()
    mock_entry.device_id = "dev_solo"
    mock_ent_reg.async_get.return_value = mock_entry

    # Set up naming convention sensor so it returns something
    hass.states.async_set("sensor.boiler_rssi", "-60")

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_self],
        ),
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "Solo Group", ["binary_sensor.boiler"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    assert result["step_id"] == "signal_mapping"


async def test_detect_signal_entity_non_signal_sibling_then_naming(
    hass: HomeAssistant,
) -> None:
    """Config flow _detect_signal_entity: non-signal sibling skipped, falls to naming convention."""
    from unittest.mock import MagicMock, patch

    from homeassistant.components.sensor import SensorDeviceClass

    from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

    mock_temp = MagicMock()
    mock_temp.entity_id = "sensor.boiler_temperature"
    mock_temp.original_device_class = SensorDeviceClass.TEMPERATURE
    mock_temp.device_class = None

    mock_ent_reg = MagicMock()
    mock_entry = MagicMock()
    mock_entry.device_id = "dev_boiler"
    mock_ent_reg.async_get.return_value = mock_entry

    hass.states.async_set("sensor.boiler_rssi", "-55")

    with (
        patch(
            "custom_components.entity_availability.helpers.er.async_get",
            return_value=mock_ent_reg,
        ),
        patch(
            "custom_components.entity_availability.helpers.er.async_entries_for_device",
            return_value=[mock_temp],
        ),
    ):
        result = await _init_flow(hass)
        result = await _step_group(
            hass, result["flow_id"], "Boiler Group", ["binary_sensor.boiler"]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BAD_STATES: DEFAULT_BAD_STATES,
                CONF_COOLDOWN: DEFAULT_COOLDOWN,
                CONF_STALENESS_THRESHOLD: 0,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
                CONF_SIGNAL_ENABLED: True,
            },
        )

    assert result["step_id"] == "signal_mapping"


async def test_step_combined_all_essential_override_stored(
    hass: HomeAssistant,
) -> None:
    """NE_OVERRIDE_ALL_ESSENTIAL round-trips correctly into combined_groups_overrides."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "combined_name": "Essential Override Test",
                "Group A": NE_OVERRIDE_ALL_ESSENTIAL,
                "Group B": "keep",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    overrides = result["data"][CONF_COMBINED_GROUPS_OVERRIDES]
    assert overrides[entry_a.entry_id] == NE_OVERRIDE_ALL_ESSENTIAL
    assert overrides[entry_b.entry_id] == "keep"


async def test_step_combined_excluded_group_absent_from_data(
    hass: HomeAssistant,
) -> None:
    """A group submitted as 'excluded' must be absent from CONF_COMBINED_GROUPS and overrides."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])
    entry_c = await _create_group_entry(hass, "Group C", ["binary_sensor.c"])

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "combined_name": "Exclude Test",
                "Group A": "keep",
                "Group B": NE_OVERRIDE_EXCLUDED,
                "Group C": "keep",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    groups = result["data"][CONF_COMBINED_GROUPS]
    overrides = result["data"][CONF_COMBINED_GROUPS_OVERRIDES]
    assert entry_a.entry_id in groups
    assert entry_c.entry_id in groups
    assert entry_b.entry_id not in groups
    assert entry_b.entry_id not in overrides


async def test_step_combined_triple_duplicate_title(hass: HomeAssistant) -> None:
    """Three groups with the same title get (2) and (3) suffixes; all round-trip."""

    def make_entry(suffix: str, eid: str) -> MockConfigEntry:
        return MockConfigEntry(
            version=1,
            domain=DOMAIN,
            title="Duplicate",
            data={
                CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
                CONF_GROUP_NAME: "Duplicate",
                CONF_ENTITIES: [f"binary_sensor.{suffix}"],
            },
            entry_id=eid,
            unique_id=f"{DOMAIN}_{eid}",
        )

    entry_a = make_entry("a", "dup3_1")
    entry_b = make_entry("b", "dup3_2")
    entry_c = make_entry("c", "dup3_3")
    for e in (entry_a, entry_b, entry_c):
        e.add_to_hass(hass)
        e.mock_state(hass, ConfigEntryState.LOADED)

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    assert result["type"] == FlowResultType.FORM
    schema_keys = [str(k) for k in result["data_schema"].schema]
    assert "Duplicate" in schema_keys
    assert "Duplicate (2)" in schema_keys
    assert "Duplicate (3)" in schema_keys

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "combined_name": "Triple Dupe",
                "Duplicate": "keep",
                "Duplicate (2)": "keep",
                "Duplicate (3)": "keep",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    groups = result["data"][CONF_COMBINED_GROUPS]
    assert entry_a.entry_id in groups
    assert entry_b.entry_id in groups
    assert entry_c.entry_id in groups


async def test_step_combined_group_titled_combined_name(hass: HomeAssistant) -> None:
    """A group literally titled 'combined_name' gets a (2) suffix; maps correctly."""
    entry_a = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="combined_name",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_GROUP,
            CONF_GROUP_NAME: "combined_name",
            CONF_ENTITIES: ["binary_sensor.a"],
        },
        entry_id="entry_cn_collision",
        unique_id=f"{DOMAIN}_cn_collision",
    )
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])  # noqa: F841
    entry_a.add_to_hass(hass)
    entry_a.mock_state(hass, ConfigEntryState.LOADED)

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    assert result["type"] == FlowResultType.FORM
    schema_keys = [str(k) for k in result["data_schema"].schema]
    # "combined_name" appears exactly once — as the name field, not a group field
    assert schema_keys.count("combined_name") == 1
    assert "combined_name (2)" in schema_keys

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "combined_name": "CN Collision Test",
                "combined_name (2)": "keep",
                "Group B": "keep",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry_a.entry_id in result["data"][CONF_COMBINED_GROUPS]


async def test_combined_options_flow_updates_unique_id_on_rename(
    hass: HomeAssistant,
) -> None:
    """Renaming a combined group updates its unique_id so the old name can be reused."""
    entry_a = await _create_group_entry(hass, "Group A", ["binary_sensor.a"])
    entry_b = await _create_group_entry(hass, "Group B", ["binary_sensor.b"])

    combined = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Old Name",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
            CONF_GROUP_NAME: "Old Name",
            CONF_COMBINED_GROUPS: [entry_a.entry_id, entry_b.entry_id],
        },
        entry_id="combined_rename_uid",
        unique_id=f"{DOMAIN}_combined_old_name",
    )
    combined.add_to_hass(hass)

    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(combined.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(combined.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "combined_name": "New Name",
            "Group A": "keep",
            "Group B": "keep",
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert combined.unique_id == f"{DOMAIN}_combined_new_name"

    # Old name must now be available for a new combined group
    result2 = await _init_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        result2["flow_id"], {"entry_type": ENTRY_TYPE_COMBINED}
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {
                "combined_name": "Old Name",
                "Group A": "keep",
                "Group B": "keep",
            },
        )
    assert result2["type"] == FlowResultType.CREATE_ENTRY


# ---------------------------------------------------------------------------
# 24h window: offered in the picker, unticked by default, selectable
# ---------------------------------------------------------------------------


def test_available_windows_includes_24h() -> None:
    """24h is offered in the window picker, in order after today."""
    from custom_components.entity_availability.const import AVAILABLE_WINDOWS

    assert AVAILABLE_WINDOWS == ["today", "24h", "3d", "5d", "7d"]


def test_24h_not_in_default_windows() -> None:
    """24h is unticked by default — existing users keep today+7d, no migration."""
    from custom_components.entity_availability.const import (
        AVAILABLE_WINDOWS,
        DEFAULT_AVAILABILITY_WINDOWS,
    )

    assert DEFAULT_AVAILABILITY_WINDOWS == ["today", "7d"]
    assert "24h" not in DEFAULT_AVAILABILITY_WINDOWS
    assert "24h" in AVAILABLE_WINDOWS


async def test_options_flow_accepts_24h_window(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Options flow round-trips a 24h-only window selection."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: ["binary_sensor.device_a", "binary_sensor.device_b"],
            CONF_BAD_STATES: ["unavailable"],
            CONF_COOLDOWN: 90,
            CONF_STALENESS_THRESHOLD: 15,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: ["24h"],
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.data[CONF_AVAILABILITY_WINDOWS] == ["24h"]


# ---------------------------------------------------------------------------
# Label-group config + options flow
# ---------------------------------------------------------------------------


def _make_label(hass: HomeAssistant, name: str) -> str:
    """Create an HA label and return its id."""
    from homeassistant.helpers import label_registry as lr

    return lr.async_get(hass).async_create(name).label_id


def _label_entity(hass: HomeAssistant, obj_id: str, labels: set[str]) -> str:
    """Register a binary_sensor carrying *labels*; return its entity_id."""
    from homeassistant.helpers import entity_registry as er

    reg = MockConfigEntry(domain=DOMAIN, entry_id=f"reg_{obj_id}", title="R")
    reg.add_to_hass(hass)
    ent_reg = er.async_get(hass)
    entry = ent_reg.async_get_or_create(
        "binary_sensor", "t", obj_id, suggested_object_id=obj_id
    )
    ent_reg.async_update_entity(entry.entity_id, labels=labels)
    return entry.entity_id


async def test_step_user_label_goes_to_label_group(hass: HomeAssistant) -> None:
    """Choosing 'label_group' advances to the label_group step."""
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_LABEL}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "label_group"


async def test_step_label_group_shows_form(hass: HomeAssistant) -> None:
    """The label_group step renders a form with LabelSelector fields."""
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_LABEL}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "label_group"
    _schema_marker(result["data_schema"], CONF_LABELS)
    _schema_marker(result["data_schema"], CONF_NON_ESSENTIAL_LABEL)


async def test_step_label_group_empty_name(hass: HomeAssistant) -> None:
    """Blank group name → empty_group_name error."""
    lbl = _make_label(hass, "Crit")
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_LABEL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_GROUP_NAME: "   ", CONF_LABELS: [lbl]},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_GROUP_NAME: "empty_group_name"}


async def test_step_label_group_no_labels(hass: HomeAssistant) -> None:
    """No labels selected → no_labels error."""
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_LABEL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_GROUP_NAME: "Label Group", CONF_LABELS: []},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_LABELS: "no_labels"}


async def test_step_label_group_valid_resolves_and_advances(
    hass: HomeAssistant,
) -> None:
    """Valid label input resolves membership, sets a non-essential subset, advances."""
    main = _make_label(hass, "Main")
    ne = _make_label(hass, "NonEssential")
    # member carrying only the main label
    e_main = _label_entity(hass, "main_only", {main})
    # member carrying BOTH labels → ends up in the non-essential subset
    e_both = _label_entity(hass, "both", {main, ne})

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_LABEL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_GROUP_NAME: "My Labels",
            CONF_LABELS: [main],
            CONF_NON_ESSENTIAL_LABEL: [ne],
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "monitoring"

    # monitoring → advanced
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    assert result["step_id"] == "advanced"

    # advanced (battery 0 → skip battery mapping) → create entry
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    data = result["result"].data
    assert data[CONF_ENTRY_TYPE] == ENTRY_TYPE_LABEL
    assert data[CONF_LABELS] == [main]
    assert data[CONF_NON_ESSENTIAL_LABEL] == [ne]
    assert set(data[CONF_ENTITIES]) == {e_main, e_both}


async def test_step_label_group_duplicate_name_aborted(hass: HomeAssistant) -> None:
    """A second label group with the same name aborts (shared unique_id/slug), same
    as the static group step — so two same-named label groups can't both be created."""
    lbl = _make_label(hass, "Dup")
    _label_entity(hass, "dup_a", {lbl})

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entry_type": ENTRY_TYPE_LABEL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_GROUP_NAME: "Dup Labels", CONF_LABELS: [lbl]},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
        },
    )
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_BATTERY_THRESHOLD: 0,
                CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY

    # Second label group, same name → aborted at the label step.
    result2 = await _init_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        result2["flow_id"], {"entry_type": ENTRY_TYPE_LABEL}
    )
    result2 = await hass.config_entries.flow.async_configure(
        result2["flow_id"],
        {CONF_GROUP_NAME: "Dup Labels", CONF_LABELS: [lbl]},
    )
    assert result2["type"] == FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


def _label_options_entry(hass: HomeAssistant, labels, ne_labels=None):
    """Build + register a LABEL options-flow config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Label Group",
        data={
            CONF_GROUP_NAME: "Label Group",
            CONF_ENTRY_TYPE: ENTRY_TYPE_LABEL,
            CONF_LABELS: labels,
            CONF_NON_ESSENTIAL_LABEL: ne_labels or [],
            CONF_ENTITIES: [],
            CONF_NON_ESSENTIAL_ENTITIES: [],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
        },
    )
    entry.add_to_hass(hass)
    return entry


async def _setup_label_options(hass: HomeAssistant, entry) -> dict:
    """Open the options flow init step for a label entry."""
    with patch(
        "custom_components.entity_availability.async_setup_entry",
        return_value=True,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return await hass.config_entries.options.async_init(entry.entry_id)


async def test_options_label_form_shows_label_fields(hass: HomeAssistant) -> None:
    """A label entry's options form offers LabelSelector fields, not entity lists."""
    lbl = _make_label(hass, "Opt")
    entry = _label_options_entry(hass, [lbl])
    result = await _setup_label_options(hass, entry)
    assert result["step_id"] == "init"
    _schema_marker(result["data_schema"], CONF_LABELS)
    _schema_marker(result["data_schema"], CONF_NON_ESSENTIAL_LABEL)


async def test_options_label_submit_reresolves(hass: HomeAssistant) -> None:
    """Submitting a label entry re-resolves membership and writes CONF_ENTITIES."""
    main = _make_label(hass, "OptMain")
    e_main = _label_entity(hass, "opt_main", {main})
    e_two = _label_entity(hass, "opt_two", {main})
    entry = _label_options_entry(hass, [main])

    result = await _setup_label_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_LABELS: [main],
            CONF_NON_ESSENTIAL_LABEL: [],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert set(entry.data[CONF_ENTITIES]) == {e_main, e_two}
    assert entry.data[CONF_NON_ESSENTIAL_ENTITIES] == []
    assert entry.data[CONF_LABELS] == [main]
    assert entry.data[CONF_NON_ESSENTIAL_LABEL] == []


async def test_options_label_submit_with_ne_subset(hass: HomeAssistant) -> None:
    """Options submit with a non-essential label that resolves to a SUBSET of members
    succeeds — the NE-is-subset-of-monitored overlap is by design for a label group
    and must NOT trip the static-flow duplicate_entities guard."""
    main = _make_label(hass, "NeMain")
    ne = _make_label(hass, "NeOpt")
    e_a = _label_entity(hass, "ne_a", {main})
    e_b = _label_entity(hass, "ne_b", {main, ne})  # member AND non-essential
    entry = _label_options_entry(hass, [main], ne_labels=[ne])

    result = await _setup_label_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_LABELS: [main],
            CONF_NON_ESSENTIAL_LABEL: [ne],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert set(entry.data[CONF_ENTITIES]) == {e_a, e_b}
    assert entry.data[CONF_NON_ESSENTIAL_ENTITIES] == [e_b]


async def test_options_label_empty_labels_errors(hass: HomeAssistant) -> None:
    """Submitting a label entry with no labels → no_labels error."""
    lbl = _make_label(hass, "OptEmpty")
    entry = _label_options_entry(hass, [lbl])

    result = await _setup_label_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_LABELS: [],
            CONF_NON_ESSENTIAL_LABEL: [],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] == {CONF_LABELS: "no_labels"}


async def test_options_flow_rejects_zero_entities(
    hass: HomeAssistant, mock_config_data
) -> None:
    """A31: emptying both entity selectors is rejected like at setup; the saved
    group is untouched.

    MUTATION: drop the `no_entities` branch -> the empty group is saved, red.
    """
    entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="Test Group",
        data={**mock_config_data, CONF_ENTITIES: ["binary_sensor.device_a"]},
        entry_id="test_zero_ent",
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTITIES: [],
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: DEFAULT_STALENESS_THRESHOLD,
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: ["today", "7d"],
            CONF_USE_DEVICE_NAMES: False,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITIES: "no_entities"}
    assert entry.data[CONF_ENTITIES] == ["binary_sensor.device_a"]


async def test_signal_mapping_default_percent_for_percent_unit(
    hass: HomeAssistant,
) -> None:
    """A25: the wizard pre-selects 'percent' for a detected %-unit signal sensor
    (was 'generic', whose dBm scale reads 10 % as good)."""
    from custom_components.entity_availability.const import CONF_SIGNAL_ENABLED

    hass.states.async_set("binary_sensor.plug", "on")
    hass.states.async_set("sensor.plug_rssi", "10", {"unit_of_measurement": "%"})
    result = await _init_flow(hass)
    result = await _step_group(hass, result["flow_id"], "Pct", ["binary_sensor.plug"])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BAD_STATES: DEFAULT_BAD_STATES,
            CONF_COOLDOWN: DEFAULT_COOLDOWN,
            CONF_STALENESS_THRESHOLD: 0,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BATTERY_THRESHOLD: 0,
            CONF_AVAILABILITY_WINDOWS: DEFAULT_AVAILABILITY_WINDOWS,
            CONF_SIGNAL_ENABLED: True,
        },
    )
    assert result["step_id"] == "signal_mapping"
    defaults = {
        str(k): k.default()
        for k in result["data_schema"].schema
        if "#network" in str(k)
    }
    assert defaults == {"binary_sensor.plug#network": "percent"}
