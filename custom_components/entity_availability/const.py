"""Constants for the Entity Availability integration."""

from typing import Literal

DOMAIN = "entity_availability"

# hass.data[DOMAIN] key prefix for a combined entry's shared device-map cache
# (one per combined entry; see combined_sensor._build_device_map).
DM_CACHE_PREFIX = "_dmcache_"

SignalQuality = Literal["good", "ok", "poor"]

# Config flow
CONF_GROUP_NAME = "group_name"
CONF_CONFIG_ENTRY_ID = "config_entry_id"
CONF_ENTITIES = "entities"
CONF_BAD_STATES = "bad_states"
CONF_COOLDOWN = "cooldown"
CONF_STALENESS_THRESHOLD = "staleness_threshold"
CONF_STALENESS_USE_LAST_UPDATED = "staleness_use_last_updated"
CONF_BATTERY_THRESHOLD = "battery_threshold"
CONF_BATTERY_ENTITY_MAP = "battery_entity_map"
CONF_SIGNAL_ENABLED = "signal_enabled"
CONF_SIGNAL_ENTITY_MAP = "signal_entity_map"
CONF_AVAILABILITY_WINDOWS = "availability_windows"
CONF_USE_DEVICE_NAMES = "use_device_names"
CONF_COLLAPSE_DEVICES = "collapse_devices"
CONF_NON_ESSENTIAL_ENTITIES = "non_essential_entities"
CONF_LABELS = "labels"
CONF_NON_ESSENTIAL_LABEL = "non_essential_label"

# Entry types
CONF_ENTRY_TYPE = "entry_type"
ENTRY_TYPE_GROUP = "group"
ENTRY_TYPE_COMBINED = "combined_group"
ENTRY_TYPE_LABEL = "label_group"
CONF_COMBINED_GROUPS = "combined_groups"
CONF_COMBINED_GROUPS_OVERRIDES = "combined_groups_overrides"

# Per-group NE override modes for combined groups
NE_OVERRIDE_KEEP = "keep"
NE_OVERRIDE_ALL_ESSENTIAL = "all_essential"
NE_OVERRIDE_ALL_NON_ESSENTIAL = "all_non_essential"
NE_OVERRIDE_EXCLUDED = "excluded"

# Defaults
DEFAULT_NAME = "Entity Availability"
DEFAULT_BAD_STATES = ["unavailable", "unknown"]
DEFAULT_COOLDOWN = 60  # seconds
DEFAULT_STALENESS_THRESHOLD = 0  # disabled
DEFAULT_STALENESS_USE_LAST_UPDATED = False  # last_changed preserves prior behavior
DEFAULT_BATTERY_THRESHOLD = 20  # percent
DEFAULT_SIGNAL_ENABLED = False
DEFAULT_AVAILABILITY_WINDOWS = ["today", "7d"]
DEFAULT_USE_DEVICE_NAMES = False
DEFAULT_COLLAPSE_DEVICES = False

# De-jitter dead-bands: a flag flips ON at its threshold but only flips back OFF
# once the reading clears the threshold by this margin. Stops a reading sitting on
# a boundary (battery at the %, staleness age at the minute, signal at the dBm)
# from oscillating the flag — and its recorded count attr — every poll.
BATTERY_HYSTERESIS = 3  # percent above threshold to clear a low-battery flag
STALENESS_HYSTERESIS = 1  # minutes below threshold to clear a stale flag
SIGNAL_HYSTERESIS = 3  # units toward "ok" to clear a poor-signal flag
SIGNAL_DEBOUNCE_SECONDS = 60  # wall-clock seconds a poor-boundary crossing must persist before signal_quality commits. Wall-clock (not poll count) so it is immune to sensor push rate: a chatty Zigbee/MQTT sensor pushing _linkquality every few seconds and a 30s-polled Z-Wave sensor both need the SAME real duration before an edge fires. Kills RSSI-flap event spam from push-driven sensors (a poll-count debounce clears in seconds for them).

# Signal strength thresholds per network type.
# Each entry: {"label": str, "unit": str, "good": int, "ok": int, "higher_is_better": bool}
# higher_is_better=False (dBm): level >= good → green; level >= ok → yellow; below ok → red
# higher_is_better=True  (LQI/%): level >= good → green; level >= ok → yellow; below ok → red
# To add a new type: append an entry here — the config flow, coordinator, and card pick it up automatically.
SIGNAL_NETWORK_TYPES: dict[str, dict[str, int | str | bool]] = {
    "5g": {
        "label": "5G",
        "unit": "dBm",
        "good": -80,
        "ok": -100,
        "higher_is_better": False,
    },
    "bluetooth": {
        "label": "Bluetooth",
        "unit": "dBm",
        "good": -70,
        "ok": -85,
        "higher_is_better": False,
    },
    "generic": {
        "label": "Generic/RSSI",
        "unit": "dBm",
        "good": -60,
        "ok": -80,
        "higher_is_better": False,
    },
    "lorawan": {
        "label": "LoRaWAN",
        "unit": "dBm",
        "good": -100,
        "ok": -115,
        "higher_is_better": False,
    },
    "lte": {
        "label": "LTE/4G",
        "unit": "dBm",
        "good": -80,
        "ok": -90,
        "higher_is_better": False,
    },
    "percent": {
        "label": "Percentage",
        "unit": "%",
        "good": 70,
        "ok": 40,
        "higher_is_better": True,
    },
    "thread": {
        "label": "Thread",
        "unit": "dBm",
        "good": -70,
        "ok": -85,
        "higher_is_better": False,
    },
    "wifi": {
        "label": "Wi-Fi",
        "unit": "dBm",
        "good": -67,
        "ok": -80,
        "higher_is_better": False,
    },
    "zigbee_lqi": {
        "label": "Zigbee (LQI)",
        "unit": "LQI",
        "good": 201,
        "ok": 51,
        "higher_is_better": True,
    },
    "zigbee_rssi": {
        "label": "Zigbee (RSSI/dBm)",
        "unit": "dBm",
        "good": -70,
        "ok": -85,
        "higher_is_better": False,
    },
    "zwave": {
        "label": "Z-Wave",
        "unit": "dBm",
        "good": -70,
        "ok": -85,
        "higher_is_better": False,
    },
}
AVAILABLE_WINDOWS = ["today", "24h", "3d", "5d", "7d"]

# Storage
STORAGE_VERSION = 1
STORAGE_KEY_PREFIX = "entity_availability"
BUCKET_INTERVAL = 300  # 5 minutes per bucket
BUCKETS_MAX = 2016  # 7 days * 24 hours * 12 buckets/hour

# Warn when a save's ON-LOOP CPU cost (prune + snapshot, time.thread_time)
# exceeds this. This is the integration's OWN algorithmic cost only — host GC
# pauses and OS descheduling are EXCLUDED (they inflate wall time, not CPU). At
# the bucket ceiling this step is a few ms, so the warn effectively fires only if
# the code itself regresses; its advice (shorter windows / fewer entities) is then
# genuinely actionable. Peak-gated (only a new worst re-warns) so it cannot spam.
# Diagnostics carries the live cpu AND wall numbers regardless of the threshold.
SAVE_SLOW_WARN_CPU_MS = 1000

# A save's WALL span can far exceed its CPU cost when the host freezes the event
# loop during the span (OS descheduling, swap, or a gen-2 GC pause triggered by
# ANOTHER integration). That is a host-health signal, not an integration bug, so
# it is logged at DEBUG (never WARNed in this integration's name) and surfaced in
# diagnostics via save_stall_count. Gate so a routine scheduling hiccup stays quiet.
SAVE_STALL_DEBUG_MS = 2000

# Update interval for coordinator
SCAN_INTERVAL = 30  # seconds

# Grace period after HA startup before new offline transitions are allowed
STARTUP_GRACE_PERIOD = 60  # seconds

# Recovery window for recently_recovered / recently_offline sensors
CONF_RECOVERY_WINDOW = "recovery_window"
DEFAULT_RECOVERY_WINDOW = 5  # minutes

# Services
SERVICE_RESET_STATISTICS = "reset_statistics"

# Bus events fired on entity availability transitions
EVENT_OFFLINE = "entity_availability_offline"
EVENT_RECOVERED = "entity_availability_recovered"
EVENT_LOW_BATTERY = "entity_availability_low_battery"
EVENT_BATTERY_OK = "entity_availability_battery_ok"
EVENT_STALE = "entity_availability_stale"
EVENT_STALE_RECOVERED = "entity_availability_stale_recovered"
EVENT_POOR_SIGNAL = "entity_availability_poor_signal"
EVENT_SIGNAL_OK = "entity_availability_signal_ok"

# Sentinel area name for entities with no HA area assigned.
# Parentheses signal "not a real area" and avoid colliding with user-created area names.
NO_AREA_SENTINEL = "(No Area)"

# Dispatcher signal: a member group coordinator was set up or unloaded.
SIGNAL_MEMBER_CHANGED = f"{DOMAIN}_member_changed"
