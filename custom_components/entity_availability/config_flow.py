"""Config flow for Entity Availability integration."""

from __future__ import annotations

import json
import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    AVAILABLE_WINDOWS,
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
    DOMAIN,
    ENTRY_TYPE_COMBINED,
    ENTRY_TYPE_GROUP,
    ENTRY_TYPE_LABEL,
    NE_OVERRIDE_ALL_ESSENTIAL,
    NE_OVERRIDE_ALL_NON_ESSENTIAL,
    NE_OVERRIDE_EXCLUDED,
    NE_OVERRIDE_KEEP,
    SIGNAL_NETWORK_TYPES,
)
from .helpers import (
    as_label_list,
    detect_battery_entity,
    infer_sensor_network_type,
    resolve_label_members,
)
from .helpers import (
    detect_signal_entity as _detect_signal_entity,
)

_LOGGER = logging.getLogger(__name__)


_SIGNAL_NETWORK_TYPE_OPTIONS = [
    selector.SelectOptionDict(value=k, label=v["label"])
    for k, v in sorted(SIGNAL_NETWORK_TYPES.items(), key=lambda x: x[1]["label"])
]


def _build_signal_map_from_input(
    entities: list[str], user_input: dict[str, Any]
) -> dict[str, dict[str, str]]:
    """Build signal entity map from wizard step user_input."""
    signal_map: dict[str, dict[str, str]] = {}
    for entity_id in entities:
        sensor = user_input.get(entity_id, "")
        if sensor:
            nt = user_input.get(f"{entity_id}#network", "") or "generic"
            signal_map[entity_id] = {
                "sensor": sensor,
                "network_type": nt,
            }
    return signal_map


class EntityAvailabilityConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Entity Availability."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._data: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Choose entry type — monitor entities or combine groups."""
        if user_input is not None:
            if user_input["entry_type"] == ENTRY_TYPE_COMBINED:
                return await self.async_step_combined()
            if user_input["entry_type"] == ENTRY_TYPE_LABEL:
                return await self.async_step_label_group()
            return await self.async_step_group()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "entry_type", default=ENTRY_TYPE_GROUP
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                ENTRY_TYPE_GROUP,
                                ENTRY_TYPE_LABEL,
                                ENTRY_TYPE_COMBINED,
                            ],
                            translation_key="entry_type",
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    ),
                }
            ),
        )

    async def async_step_group(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1b: Group name and entity selection."""
        errors: dict[str, str] = {}

        if user_input is not None:
            group_name = user_input[CONF_GROUP_NAME].strip()
            monitored = user_input.get(CONF_ENTITIES, [])
            non_essential = user_input.get(CONF_NON_ESSENTIAL_ENTITIES, [])

            if not group_name:
                errors[CONF_GROUP_NAME] = "empty_group_name"
            elif not monitored and not non_essential:
                errors[CONF_ENTITIES] = "no_entities"
            elif set(monitored) & set(non_essential):
                errors[CONF_ENTITIES] = "duplicate_entities"
            else:
                await self.async_set_unique_id(
                    f"{DOMAIN}_{group_name.lower().replace(' ', '_')}"
                )
                self._abort_if_unique_id_configured()

                non_essential = list(dict.fromkeys(non_essential))
                self._data[CONF_ENTRY_TYPE] = ENTRY_TYPE_GROUP
                self._data[CONF_GROUP_NAME] = group_name
                self._data[CONF_ENTITIES] = list(
                    dict.fromkeys(monitored + non_essential)
                )
                self._data[CONF_NON_ESSENTIAL_ENTITIES] = non_essential
                return await self.async_step_monitoring()

        data_schema = vol.Schema(
            {
                vol.Required(
                    CONF_GROUP_NAME,
                    default=(user_input or {}).get(CONF_GROUP_NAME, ""),
                ): str,
                vol.Optional(
                    CONF_ENTITIES,
                    default=(user_input or {}).get(CONF_ENTITIES, []),
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(multiple=True)
                ),
                vol.Optional(
                    CONF_NON_ESSENTIAL_ENTITIES,
                    default=(user_input or {}).get(CONF_NON_ESSENTIAL_ENTITIES, []),
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(multiple=True)
                ),
            }
        )

        return self.async_show_form(
            step_id="group",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_label_group(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1c: Label-driven group — name + label(s), membership resolved live."""
        errors: dict[str, str] = {}

        if user_input is not None:
            group_name = user_input[CONF_GROUP_NAME].strip()
            labels = user_input.get(CONF_LABELS, [])
            ne_labels = user_input.get(CONF_NON_ESSENTIAL_LABEL, [])

            if not group_name:
                errors[CONF_GROUP_NAME] = "empty_group_name"
            elif not labels:
                errors[CONF_LABELS] = "no_labels"
            else:
                await self.async_set_unique_id(
                    f"{DOMAIN}_{group_name.lower().replace(' ', '_')}"
                )
                self._abort_if_unique_id_configured()

                members = resolve_label_members(self.hass, labels)
                ne_members = (
                    resolve_label_members(self.hass, ne_labels) if ne_labels else []
                )
                ne = set(ne_members)
                # Non-essential labels ADD members (parity with the classic NE field):
                # union main + NE, then flag the NE ones.
                members = list(dict.fromkeys(members + ne_members))
                self._data[CONF_ENTRY_TYPE] = ENTRY_TYPE_LABEL
                self._data[CONF_GROUP_NAME] = group_name
                self._data[CONF_LABELS] = labels
                self._data[CONF_NON_ESSENTIAL_LABEL] = ne_labels
                # Materialize current membership so the shared wizard steps
                # (monitoring/advanced/battery/signal) and the coordinator read it
                # exactly like a static group. The coordinator re-resolves live.
                self._data[CONF_ENTITIES] = members
                self._data[CONF_NON_ESSENTIAL_ENTITIES] = [
                    e for e in members if e in ne
                ]
                return await self.async_step_monitoring()

        data_schema = vol.Schema(
            {
                vol.Required(
                    CONF_GROUP_NAME,
                    default=(user_input or {}).get(CONF_GROUP_NAME, ""),
                ): str,
                vol.Optional(
                    CONF_LABELS,
                    default=(user_input or {}).get(CONF_LABELS, []),
                ): selector.LabelSelector(selector.LabelSelectorConfig(multiple=True)),
                vol.Optional(
                    CONF_NON_ESSENTIAL_LABEL,
                    default=(user_input or {}).get(CONF_NON_ESSENTIAL_LABEL, []),
                ): selector.LabelSelector(selector.LabelSelectorConfig(multiple=True)),
            }
        )

        return self.async_show_form(
            step_id="label_group",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_combined(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Single step for creating a combined group: name + per-group inclusion/override."""
        errors: dict[str, str] = {}

        existing_groups = sorted(
            [
                e
                for e in self.hass.config_entries.async_entries(DOMAIN)
                if e.data.get(CONF_ENTRY_TYPE, ENTRY_TYPE_GROUP)
                in (ENTRY_TYPE_GROUP, ENTRY_TYPE_LABEL)
                and e.state == ConfigEntryState.LOADED
            ],
            key=lambda e: e.title,
        )

        if len(existing_groups) < 2:
            return self.async_abort(reason="not_enough_groups")

        # title_to_eid: field key = group title so HA frontend shows a readable label
        _COMBINED_NAME_KEY = "combined_name"
        title_to_eid: dict[str, str] = {}
        for e in existing_groups:
            title = e.title
            suffix = 2
            while title in title_to_eid or title == _COMBINED_NAME_KEY:
                title = f"{e.title} ({suffix})"
                suffix += 1
            title_to_eid[title] = e.entry_id

        if user_input is not None:
            group_name = user_input[_COMBINED_NAME_KEY].strip()
            combined_groups = [
                eid
                for title, eid in title_to_eid.items()
                if user_input.get(title, NE_OVERRIDE_EXCLUDED) != NE_OVERRIDE_EXCLUDED
            ]
            overrides = {
                eid: user_input.get(title, NE_OVERRIDE_EXCLUDED)
                for title, eid in title_to_eid.items()
                if user_input.get(title, NE_OVERRIDE_EXCLUDED) != NE_OVERRIDE_EXCLUDED
            }

            if not group_name:
                errors[_COMBINED_NAME_KEY] = "empty_group_name"
            elif len(combined_groups) < 2:
                errors["base"] = "not_enough_groups_selected"
            else:
                await self.async_set_unique_id(
                    f"{DOMAIN}_combined_{group_name.lower().replace(' ', '_')}"
                )
                self._abort_if_unique_id_configured()

                return self.async_create_entry(
                    title=group_name,
                    data={
                        CONF_ENTRY_TYPE: ENTRY_TYPE_COMBINED,
                        CONF_GROUP_NAME: group_name,
                        CONF_COMBINED_GROUPS: combined_groups,
                        CONF_COMBINED_GROUPS_OVERRIDES: overrides,
                    },
                )

        group_options = [
            NE_OVERRIDE_EXCLUDED,
            NE_OVERRIDE_KEEP,
            NE_OVERRIDE_ALL_ESSENTIAL,
            NE_OVERRIDE_ALL_NON_ESSENTIAL,
        ]
        fields: dict[vol.Marker, Any] = {
            vol.Required(
                _COMBINED_NAME_KEY,
                default=(user_input or {}).get(_COMBINED_NAME_KEY, ""),
            ): str
        }
        for title in title_to_eid:
            fields[
                vol.Optional(
                    title,
                    default=(user_input or {}).get(title, NE_OVERRIDE_EXCLUDED),
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=group_options,
                    translation_key="combined_group_override",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        return self.async_show_form(
            step_id="combined",
            data_schema=vol.Schema(fields),
            errors=errors,
            # eid_title_map is not consumed by translations; smoke.py reads it
            # directly from description_placeholders as a side-channel mapping.
            description_placeholders={
                "eid_title_map": json.dumps(
                    {eid: title for title, eid in title_to_eid.items()}
                )
            },
        )

    async def async_step_monitoring(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Monitoring settings."""
        if user_input is not None:
            self._data[CONF_BAD_STATES] = user_input[CONF_BAD_STATES]
            self._data[CONF_COOLDOWN] = user_input[CONF_COOLDOWN]
            self._data[CONF_STALENESS_THRESHOLD] = user_input[CONF_STALENESS_THRESHOLD]
            self._data[CONF_STALENESS_USE_LAST_UPDATED] = user_input.get(
                CONF_STALENESS_USE_LAST_UPDATED, DEFAULT_STALENESS_USE_LAST_UPDATED
            )
            return await self.async_step_advanced()

        data_schema = vol.Schema(
            {
                vol.Required(
                    CONF_BAD_STATES, default=DEFAULT_BAD_STATES
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["unavailable", "unknown"],
                        multiple=True,
                        custom_value=True,
                    )
                ),
                vol.Required(
                    CONF_COOLDOWN, default=DEFAULT_COOLDOWN
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=3600, step=1, unit_of_measurement="seconds"
                    )
                ),
                vol.Required(
                    CONF_STALENESS_THRESHOLD, default=DEFAULT_STALENESS_THRESHOLD
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=1440, step=1, unit_of_measurement="minutes"
                    )
                ),
                vol.Optional(
                    CONF_STALENESS_USE_LAST_UPDATED,
                    default=DEFAULT_STALENESS_USE_LAST_UPDATED,
                ): selector.BooleanSelector(),
            }
        )

        return self.async_show_form(
            step_id="monitoring",
            data_schema=data_schema,
        )

    async def async_step_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 3: Advanced settings."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CONF_COLLAPSE_DEVICES) and not user_input.get(
                CONF_USE_DEVICE_NAMES
            ):
                errors[CONF_COLLAPSE_DEVICES] = "collapse_requires_device_names"
            if not errors:
                self._data[CONF_BATTERY_THRESHOLD] = user_input[CONF_BATTERY_THRESHOLD]
                self._data[CONF_AVAILABILITY_WINDOWS] = user_input[
                    CONF_AVAILABILITY_WINDOWS
                ]
                self._data[CONF_RECOVERY_WINDOW] = user_input[CONF_RECOVERY_WINDOW]
                self._data[CONF_USE_DEVICE_NAMES] = user_input.get(
                    CONF_USE_DEVICE_NAMES, DEFAULT_USE_DEVICE_NAMES
                )
                self._data[CONF_COLLAPSE_DEVICES] = user_input.get(
                    CONF_COLLAPSE_DEVICES, DEFAULT_COLLAPSE_DEVICES
                )
                self._data[CONF_SIGNAL_ENABLED] = user_input.get(
                    CONF_SIGNAL_ENABLED, DEFAULT_SIGNAL_ENABLED
                )

                if self._data[CONF_BATTERY_THRESHOLD] > 0:
                    return await self.async_step_battery_mapping()

                if self._data[CONF_SIGNAL_ENABLED]:
                    return await self.async_step_signal_mapping()

                self._data[CONF_BATTERY_ENTITY_MAP] = {}
                self._data[CONF_SIGNAL_ENTITY_MAP] = {}
                return self.async_create_entry(
                    title=self._data[CONF_GROUP_NAME],
                    data=self._data,
                )

        data_schema = vol.Schema(
            {
                vol.Required(
                    CONF_BATTERY_THRESHOLD, default=DEFAULT_BATTERY_THRESHOLD
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=100, step=1, unit_of_measurement="%"
                    )
                ),
                vol.Optional(
                    CONF_SIGNAL_ENABLED, default=DEFAULT_SIGNAL_ENABLED
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_AVAILABILITY_WINDOWS, default=DEFAULT_AVAILABILITY_WINDOWS
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=AVAILABLE_WINDOWS,
                        multiple=True,
                    )
                ),
                vol.Required(
                    CONF_RECOVERY_WINDOW, default=DEFAULT_RECOVERY_WINDOW
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=60, step=1, unit_of_measurement="minutes"
                    )
                ),
                vol.Optional(
                    CONF_USE_DEVICE_NAMES, default=DEFAULT_USE_DEVICE_NAMES
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_COLLAPSE_DEVICES, default=DEFAULT_COLLAPSE_DEVICES
                ): selector.BooleanSelector(),
            }
        )

        return self.async_show_form(
            step_id="advanced",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_battery_mapping(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 4: Battery entity mapping."""
        if user_input is not None:
            # Build full map: entities in user_input have a battery, others don't
            battery_map = {}
            for entity_id in self._data[CONF_ENTITIES]:
                battery_map[entity_id] = user_input.get(entity_id, "")
            self._data[CONF_BATTERY_ENTITY_MAP] = battery_map

            if self._data.get(CONF_SIGNAL_ENABLED):
                return await self.async_step_signal_mapping()

            self._data[CONF_SIGNAL_ENTITY_MAP] = {}
            return self.async_create_entry(
                title=self._data[CONF_GROUP_NAME],
                data=self._data,
            )

        schema_dict: dict[Any, Any] = {}
        for entity_id in self._data[CONF_ENTITIES]:
            detected = self._detect_battery_entity(entity_id)
            schema_dict[
                vol.Optional(
                    entity_id,
                    description={"suggested_value": detected} if detected else None,
                )
            ] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["sensor", "binary_sensor"])
            )

        return self.async_show_form(
            step_id="battery_mapping",
            data_schema=vol.Schema(schema_dict),
        )

    def _detect_battery_entity(self, entity_id: str) -> str:
        """Auto-detect battery entity for a monitored entity."""
        return detect_battery_entity(self.hass, entity_id)

    async def async_step_signal_mapping(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 5: Signal entity mapping."""
        if user_input is not None:
            self._data[CONF_SIGNAL_ENTITY_MAP] = _build_signal_map_from_input(
                self._data[CONF_ENTITIES], user_input
            )
            return self.async_create_entry(
                title=self._data[CONF_GROUP_NAME],
                data=self._data,
            )

        schema_dict: dict[Any, Any] = {}
        for entity_id in self._data[CONF_ENTITIES]:
            detected = _detect_signal_entity(self.hass, entity_id)
            schema_dict[
                vol.Optional(
                    entity_id,
                    description={"suggested_value": detected} if detected else None,
                )
            ] = selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=["sensor", "input_number", "number"]
                )
            )
            schema_dict[
                vol.Optional(
                    f"{entity_id}#network",
                    default=infer_sensor_network_type(self.hass, detected)
                    if detected
                    else "generic",
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=_SIGNAL_NETWORK_TYPE_OPTIONS)
            )

        return self.async_show_form(
            step_id="signal_mapping",
            data_schema=vol.Schema(schema_dict),
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> EntityAvailabilityOptionsFlow | CombinedGroupOptionsFlow:
        """Get the options flow for this handler."""
        if config_entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_COMBINED:
            return CombinedGroupOptionsFlow()
        return EntityAvailabilityOptionsFlow()


class EntityAvailabilityOptionsFlow(OptionsFlow):
    """Handle options flow for Entity Availability."""

    def __init__(self) -> None:
        """Initialize the options flow."""
        self._data: dict[str, Any] = {}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}

        if user_input is not None:
            is_label = self.config_entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_LABEL
            if is_label:
                labels = user_input.pop(CONF_LABELS, [])
                ne_labels = user_input.pop(CONF_NON_ESSENTIAL_LABEL, [])
                members = resolve_label_members(self.hass, labels)
                ne_members = (
                    resolve_label_members(self.hass, ne_labels) if ne_labels else []
                )
                ne = set(ne_members)
                # NE labels ADD members (parity with the classic NE field).
                members = list(dict.fromkeys(members + ne_members))
                monitored_raw = members
                non_essential_raw = [e for e in members if e in ne]
            else:
                monitored_raw = user_input.get(CONF_ENTITIES, [])
                non_essential_raw = user_input.get(CONF_NON_ESSENTIAL_ENTITIES, [])

            # For a label group, non-essential members are a SUBSET of monitored
            # members by construction (both derive from labels), so they overlap by
            # design — the duplicate guard only applies to the static flow's two
            # independent entity lists.
            if not is_label and set(monitored_raw) & set(non_essential_raw):
                errors[CONF_ENTITIES] = "duplicate_entities"
            elif is_label and not labels:
                errors[CONF_LABELS] = "no_labels"
            elif not is_label and not monitored_raw and not non_essential_raw:
                errors[CONF_ENTITIES] = "no_entities"
            elif user_input.get(CONF_COLLAPSE_DEVICES) and not user_input.get(
                CONF_USE_DEVICE_NAMES
            ):
                errors[CONF_COLLAPSE_DEVICES] = "collapse_requires_device_names"
            else:
                self._data = {**self.config_entry.data, **user_input}
                non_essential = list(dict.fromkeys(non_essential_raw))
                self._data[CONF_ENTITIES] = list(
                    dict.fromkeys(monitored_raw + non_essential)
                )
                self._data[CONF_NON_ESSENTIAL_ENTITIES] = non_essential
                if is_label:
                    self._data[CONF_LABELS] = labels
                    self._data[CONF_NON_ESSENTIAL_LABEL] = ne_labels

                if self._data.get(CONF_BATTERY_THRESHOLD, 0) > 0:
                    return await self.async_step_battery_mapping()

                if self._data.get(CONF_SIGNAL_ENABLED):
                    return await self.async_step_signal_mapping()

                self._data[CONF_BATTERY_ENTITY_MAP] = {}
                # Preserve signal map even when disabled so re-enabling restores bindings.
                self._data.setdefault(
                    CONF_SIGNAL_ENTITY_MAP,
                    self.config_entry.data.get(CONF_SIGNAL_ENTITY_MAP, {}),
                )
                self.hass.config_entries.async_update_entry(
                    self.config_entry, data=self._data
                )
                return self.async_create_entry(title="", data={})

        current = self.config_entry.data

        current_non_essential = current.get(CONF_NON_ESSENTIAL_ENTITIES, [])
        current_monitored = [
            e for e in current.get(CONF_ENTITIES, []) if e not in current_non_essential
        ]

        # Membership fields differ by entry type: a static group edits explicit
        # entity lists; a label group edits label(s) and re-resolves on save.
        if current.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_LABEL:
            membership_fields: dict[Any, Any] = {
                vol.Optional(
                    CONF_LABELS, default=current.get(CONF_LABELS, [])
                ): selector.LabelSelector(selector.LabelSelectorConfig(multiple=True)),
                vol.Optional(
                    CONF_NON_ESSENTIAL_LABEL,
                    default=as_label_list(current.get(CONF_NON_ESSENTIAL_LABEL)),
                ): selector.LabelSelector(selector.LabelSelectorConfig(multiple=True)),
            }
        else:
            membership_fields = {
                vol.Optional(
                    CONF_ENTITIES, default=current_monitored
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(multiple=True)
                ),
                vol.Optional(
                    CONF_NON_ESSENTIAL_ENTITIES,
                    default=current_non_essential,
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(multiple=True)
                ),
            }

        data_schema = vol.Schema(
            {
                **membership_fields,
                vol.Required(
                    CONF_BAD_STATES,
                    default=current.get(CONF_BAD_STATES, DEFAULT_BAD_STATES),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["unavailable", "unknown"],
                        multiple=True,
                        custom_value=True,
                    )
                ),
                vol.Required(
                    CONF_COOLDOWN, default=current.get(CONF_COOLDOWN, DEFAULT_COOLDOWN)
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=3600, step=1, unit_of_measurement="seconds"
                    )
                ),
                vol.Required(
                    CONF_STALENESS_THRESHOLD,
                    default=current.get(
                        CONF_STALENESS_THRESHOLD, DEFAULT_STALENESS_THRESHOLD
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=1440, step=1, unit_of_measurement="minutes"
                    )
                ),
                vol.Optional(
                    CONF_STALENESS_USE_LAST_UPDATED,
                    default=current.get(
                        CONF_STALENESS_USE_LAST_UPDATED,
                        DEFAULT_STALENESS_USE_LAST_UPDATED,
                    ),
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_BATTERY_THRESHOLD,
                    default=current.get(
                        CONF_BATTERY_THRESHOLD, DEFAULT_BATTERY_THRESHOLD
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=100, step=1, unit_of_measurement="%"
                    )
                ),
                vol.Optional(
                    CONF_SIGNAL_ENABLED,
                    default=current.get(CONF_SIGNAL_ENABLED, DEFAULT_SIGNAL_ENABLED),
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_AVAILABILITY_WINDOWS,
                    default=current.get(
                        CONF_AVAILABILITY_WINDOWS, DEFAULT_AVAILABILITY_WINDOWS
                    ),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=AVAILABLE_WINDOWS,
                        multiple=True,
                    )
                ),
                vol.Required(
                    CONF_RECOVERY_WINDOW,
                    default=current.get(CONF_RECOVERY_WINDOW, DEFAULT_RECOVERY_WINDOW),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=60, step=1, unit_of_measurement="minutes"
                    )
                ),
                vol.Optional(
                    CONF_USE_DEVICE_NAMES,
                    default=current.get(
                        CONF_USE_DEVICE_NAMES, DEFAULT_USE_DEVICE_NAMES
                    ),
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_COLLAPSE_DEVICES,
                    default=current.get(
                        CONF_COLLAPSE_DEVICES, DEFAULT_COLLAPSE_DEVICES
                    ),
                ): selector.BooleanSelector(),
            }
        )

        return self.async_show_form(
            step_id="init",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_battery_mapping(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Battery entity mapping step in options flow."""
        if user_input is not None:
            entities = self._data.get(
                CONF_ENTITIES, self.config_entry.data.get(CONF_ENTITIES, [])
            )
            battery_map = {}
            for entity_id in entities:
                battery_map[entity_id] = user_input.get(entity_id, "")
            self._data[CONF_BATTERY_ENTITY_MAP] = battery_map

            if self._data.get(CONF_SIGNAL_ENABLED):
                return await self.async_step_signal_mapping()

            # Preserve signal map even when disabled so re-enabling restores bindings.
            self._data.setdefault(
                CONF_SIGNAL_ENTITY_MAP,
                self.config_entry.data.get(CONF_SIGNAL_ENTITY_MAP, {}),
            )
            self.hass.config_entries.async_update_entry(
                self.config_entry, data=self._data
            )
            return self.async_create_entry(title="", data={})

        existing_map = self.config_entry.data.get(CONF_BATTERY_ENTITY_MAP, {})
        entities = self._data.get(
            CONF_ENTITIES, self.config_entry.data.get(CONF_ENTITIES, [])
        )

        schema_dict: dict[Any, Any] = {}
        for entity_id in entities:
            if entity_id in existing_map:
                default = existing_map[entity_id]
            else:
                default = self._detect_battery_entity(entity_id)
            schema_dict[
                vol.Optional(
                    entity_id,
                    description={"suggested_value": default} if default else None,
                )
            ] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["sensor", "binary_sensor"])
            )

        # Entities with no saved mapping were added during this edit session.
        # ha-form can't highlight rows, so name them in the step description. The
        # lead-in sentence is localized (two description keys): when new entities
        # exist use battery_mapping (sentence + {new_entities} list), else
        # battery_mapping_no_new (no sentence, no placeholder). Each entity is
        # listed by full entity_id on its own markdown line.
        new_entities = [e for e in entities if e not in existing_map]
        if new_entities:
            names = "\n".join(f"- {e}" for e in new_entities)
            return self.async_show_form(
                step_id="battery_mapping",
                data_schema=vol.Schema(schema_dict),
                description_placeholders={"new_entities": names},
            )

        return self.async_show_form(
            step_id="battery_mapping_no_new",
            data_schema=vol.Schema(schema_dict),
        )

    async def async_step_battery_mapping_no_new(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Submit alias for the no-new-entities battery-mapping form.

        HA routes a form submit back to async_step_<step_id>, so the no-new
        variant needs a handler; it shares the single battery_mapping logic.
        """
        return await self.async_step_battery_mapping(user_input)

    async def async_step_signal_mapping(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Signal entity mapping step in options flow."""
        entities = self._data.get(
            CONF_ENTITIES, self.config_entry.data.get(CONF_ENTITIES, [])
        )
        existing_map = self.config_entry.data.get(CONF_SIGNAL_ENTITY_MAP, {})

        if user_input is not None:
            # Merge into existing map: submitted sensors update/add; empty selector
            # explicitly removes the mapping so stale entries are cleaned up.
            merged = dict(existing_map)
            for entity_id in entities:
                sensor = user_input.get(entity_id, "")
                if sensor:
                    nt = user_input.get(f"{entity_id}#network", "") or "generic"
                    merged[entity_id] = {"sensor": sensor, "network_type": nt}
                else:
                    merged.pop(entity_id, None)
            self._data[CONF_SIGNAL_ENTITY_MAP] = merged
            self.hass.config_entries.async_update_entry(
                self.config_entry, data=self._data
            )
            return self.async_create_entry(title="", data={})

        schema_dict: dict[Any, Any] = {}
        for entity_id in entities:
            existing = existing_map.get(entity_id, {})
            suggested = existing.get("sensor") or _detect_signal_entity(
                self.hass, entity_id
            )
            schema_dict[
                vol.Optional(
                    entity_id,
                    description={"suggested_value": suggested} if suggested else None,
                )
            ] = selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=["sensor", "input_number", "number"]
                )
            )
            schema_dict[
                vol.Optional(
                    f"{entity_id}#network",
                    default=existing.get("network_type")
                    if existing.get("network_type") is not None
                    else (
                        infer_sensor_network_type(self.hass, suggested)
                        if suggested
                        else "generic"
                    ),
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=_SIGNAL_NETWORK_TYPE_OPTIONS)
            )

        return self.async_show_form(
            step_id="signal_mapping",
            data_schema=vol.Schema(schema_dict),
        )

    def _detect_battery_entity(self, entity_id: str) -> str:
        """Auto-detect battery entity for a monitored entity."""
        return detect_battery_entity(self.hass, entity_id)


class CombinedGroupOptionsFlow(OptionsFlow):
    """Handle options flow for a combined group entry."""

    init_step = "combined_init"

    async def async_step_combined_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Single step: edit combined group name + per-group inclusion/override."""
        errors: dict[str, str] = {}

        existing_groups = sorted(
            [
                e
                for e in self.hass.config_entries.async_entries(DOMAIN)
                if e.data.get(CONF_ENTRY_TYPE, ENTRY_TYPE_GROUP)
                in (ENTRY_TYPE_GROUP, ENTRY_TYPE_LABEL)
                and e.state == ConfigEntryState.LOADED
            ],
            key=lambda e: e.title,
        )

        if len(existing_groups) < 2:
            return self.async_abort(reason="not_enough_groups")

        # title_to_eid: field key = group title so HA frontend shows a readable label
        _COMBINED_NAME_KEY = "combined_name"
        title_to_eid: dict[str, str] = {}
        for e in existing_groups:
            title = e.title
            suffix = 2
            while title in title_to_eid or title == _COMBINED_NAME_KEY:
                title = f"{e.title} ({suffix})"
                suffix += 1
            title_to_eid[title] = e.entry_id

        current = self.config_entry.data
        current_combined: list[str] = current.get(CONF_COMBINED_GROUPS, [])
        current_overrides: dict[str, str] = current.get(
            CONF_COMBINED_GROUPS_OVERRIDES, {}
        )

        if user_input is not None:
            group_name = user_input[_COMBINED_NAME_KEY].strip()
            loaded_eids = set(title_to_eid.values())
            combined_groups = [
                eid
                for title, eid in title_to_eid.items()
                if user_input.get(title, NE_OVERRIDE_EXCLUDED) != NE_OVERRIDE_EXCLUDED
            ]
            overrides = {
                eid: user_input.get(title, NE_OVERRIDE_EXCLUDED)
                for title, eid in title_to_eid.items()
                if user_input.get(title, NE_OVERRIDE_EXCLUDED) != NE_OVERRIDE_EXCLUDED
            }
            # Preserve groups that exist in current_combined but are not currently
            # LOADED (e.g. Zigbee coordinator restart, transient SETUP_ERROR).
            # Unloaded groups count toward the <2 minimum: if 2+ unloaded groups
            # exist they satisfy validation even when all loaded groups are excluded.
            # This is intentional — unloaded groups are a transient state, not a
            # user removal. BUT only preserve ids that are still a real config
            # entry; a deleted member group (e.g. replaced by a same-named label
            # group with a new entry_id) is NOT transient — re-appending it would
            # persist a dead id back into combined_groups forever. Drop those.
            for eid in current_combined:
                if eid not in loaded_eids and self.hass.config_entries.async_get_entry(
                    eid
                ):
                    combined_groups.append(eid)
                    if eid in current_overrides:
                        overrides[eid] = current_overrides[eid]

            if not group_name:
                errors[_COMBINED_NAME_KEY] = "empty_group_name"
            elif len(combined_groups) < 2:
                errors["base"] = "not_enough_groups_selected"
            else:
                new_uid = f"{DOMAIN}_combined_{group_name.lower().replace(' ', '_')}"
                existing = self.hass.config_entries.async_entry_for_domain_unique_id(
                    DOMAIN, new_uid
                )
                if existing not in (None, self.config_entry):
                    errors[_COMBINED_NAME_KEY] = "already_configured"
                else:
                    new_data = {
                        **self.config_entry.data,
                        CONF_GROUP_NAME: group_name,
                        CONF_COMBINED_GROUPS: combined_groups,
                        CONF_COMBINED_GROUPS_OVERRIDES: overrides,
                    }
                    self.hass.config_entries.async_update_entry(
                        self.config_entry,
                        title=group_name,
                        unique_id=new_uid,
                        data=new_data,
                    )
                    return self.async_create_entry(title="", data={})
        group_options = [
            NE_OVERRIDE_EXCLUDED,
            NE_OVERRIDE_KEEP,
            NE_OVERRIDE_ALL_ESSENTIAL,
            NE_OVERRIDE_ALL_NON_ESSENTIAL,
        ]
        fields: dict[vol.Marker, Any] = {
            vol.Required(
                _COMBINED_NAME_KEY,
                default=(user_input or {}).get(
                    _COMBINED_NAME_KEY, current.get(CONF_GROUP_NAME, "")
                ),
            ): str
        }
        for title, eid in title_to_eid.items():
            if user_input is not None:
                default_val = user_input.get(title, NE_OVERRIDE_EXCLUDED)
            elif eid in current_combined:
                default_val = current_overrides.get(eid, NE_OVERRIDE_KEEP)
            else:
                default_val = NE_OVERRIDE_EXCLUDED
            fields[vol.Optional(title, default=default_val)] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=group_options,
                    translation_key="combined_group_override",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        return self.async_show_form(
            step_id="combined_init",
            data_schema=vol.Schema(fields),
            errors=errors,
            # eid_title_map is not consumed by translations; smoke.py reads it
            # directly from description_placeholders as a side-channel mapping.
            description_placeholders={
                "eid_title_map": json.dumps(
                    {eid: title for title, eid in title_to_eid.items()}
                )
            },
        )
